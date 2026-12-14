import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from identity import (
    EnrollmentService,
    Identity,
    IdentityManager,
    IdentityStore,
    device_address,
    hardware_fingerprint,
    robot_id_for_uid,
    robot_id_valid,
)

TEST_UID = bytes(range(12))
TEST_SECRET = bytes(range(32))


def test_identity():
    record = {
        "format": 1,
        "platform": "unoq",
        "robot_id": "MPX-AJZ7J8Y0YTDS",
        "id_derivation": "mpx/unoq/robot-id/v1",
        "hardware_source": "stm32u585",
        "hardware_fp": hardware_fingerprint(TEST_UID),
        "device_address": device_address(TEST_UID).hex(),
        "secret_hex": TEST_SECRET.hex(),
        "kv_base": 1,
        "kv": 1,
        "created_at": 0,
        "app_version": "mpx-unoq/test",
        "seal_key_id": 0,
        "seal_blob": "",
        "activations": {},
    }
    return Identity(record)


class FakeLink:
    def __init__(self, uid=TEST_UID):
        self.uid = uid

    def hardware_uid(self):
        return self.uid


class IdentityTest(unittest.TestCase):
    def test_uid_derivation_and_validation(self):
        robot_id = robot_id_for_uid(TEST_UID)
        self.assertEqual(robot_id, "MPX-J5AQA6K3QHCF")
        self.assertEqual(len(robot_id), 16)
        self.assertTrue(robot_id_valid(robot_id))
        self.assertFalse(robot_id_valid("MPX-J5AQA6K3QHCG"))

    def test_published_key_fingerprint_and_token_vector(self):
        identity = test_identity()
        self.assertEqual(identity.robot_key().hex(), "27c6f7d89725761ebff5ad8f0a29ce353ed5b2ea282e6ce0abb2d04af5daf5ae")
        self.assertEqual(identity.key_fp, "6d5f50ad94184e23")
        self.assertEqual(identity.robot_token(), "MPX-AJZ7J8Y0YTDS.460a4a84a2e2e36cefade46a38a89c93")

    def test_store_persists_identity_and_checks_hardware(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = IdentityManager(FakeLink(), directory)
            first = manager.ensure()
            self.assertIsNotNone(first)
            second = IdentityManager(FakeLink(), directory).ensure()
            self.assertEqual(second.robot_id, first.robot_id)
            self.assertEqual(second.robot_key(), first.robot_key())
            self.assertEqual(os.stat(Path(directory) / ".identity" / "identity.json").st_mode & 0o777, 0o600)

            original = Path(directory) / ".identity" / "identity.json"
            before = original.read_bytes()
            mismatch = IdentityManager(FakeLink(bytes(reversed(TEST_UID))), directory)
            self.assertIsNone(mismatch.ensure())
            self.assertEqual(mismatch.state, "hardware_mismatch")
            self.assertEqual(original.read_bytes(), before)

    def test_corrupt_record_is_not_replaced(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertIsNotNone(IdentityManager(FakeLink(), directory).ensure())
            path = Path(directory) / ".identity" / "identity.json"
            path.write_text("{broken", encoding="utf-8")
            manager = IdentityManager(FakeLink(), directory)
            self.assertIsNone(manager.ensure())
            self.assertEqual(manager.state, "invalid")
            self.assertEqual(path.read_text(encoding="utf-8"), "{broken")

    def test_concurrent_provisioning_uses_one_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            store = IdentityStore(directory)
            with ThreadPoolExecutor(max_workers=2) as pool:
                identities = list(pool.map(lambda _: store.get_or_create(TEST_UID, "mpx-unoq/test"), range(2)))
            self.assertEqual(identities[0].robot_key(), identities[1].robot_key())
            self.assertEqual(identities[0].robot_id, identities[1].robot_id)

    def test_seal_roundtrip_and_layout(self):
        private_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        public_pem = private_key.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        identity = test_identity()
        blob = identity.seal(public_pem)
        self.assertEqual(len(blob), 392)
        self.assertEqual(blob[:8], b"MPXS\x01\x00\x00\x00")
        plain = private_key.decrypt(
            blob[8:],
            padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None),
        )
        self.assertEqual(len(plain), 149)
        self.assertEqual(plain[:5], b"MPXK\x01")
        self.assertEqual(plain[5:9], b"\x00\x00\x00\x01")
        self.assertEqual(plain[9:25], b"MPX-AJZ7J8Y0YTDS")
        self.assertEqual(plain[41:73], identity.robot_key())
        self.assertEqual(plain[73:79], device_address(TEST_UID))
        self.assertEqual(plain[79:117], b"\x00" * 6 + b"mpx-unoq/test" + b"\x00" * 19)
        self.assertEqual(plain[117:], b"\x00" * 32)

    def test_enrollment_is_direct_and_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = IdentityManager(FakeLink(), directory)
            calls = []

            def created(url, payload, timeout):
                calls.append((url, payload, timeout))
                return 201, b"{}"

            service = EnrollmentService(manager, enabled=True, post=created)
            self.assertTrue(service.enroll_once())
            self.assertTrue(manager.is_activated())
            self.assertEqual(manager.enrollment_state, "activated")
            self.assertTrue(service.enroll_once())
            self.assertEqual(len(calls), 1)
            url, payload, timeout = calls[0]
            self.assertEqual(url, "http://api.mangdang.org/v1/provisioning/enroll")
            self.assertEqual(payload["robot_uuid"], manager.identity().robot_id)
            self.assertEqual(payload["kv"], 1)
            self.assertEqual(len(payload["blob"]), 784)
            self.assertEqual(timeout, 10)

    def test_activation_and_sealed_blob_survive_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = IdentityManager(FakeLink(), directory)
            service = EnrollmentService(manager, enabled=True, post=lambda *args: (201, b"{}"))
            self.assertTrue(service.enroll_once())
            sealed = manager.seal()

            restarted = IdentityManager(FakeLink(), directory)
            self.assertIsNotNone(restarted.ensure())
            self.assertTrue(restarted.is_activated())
            self.assertEqual(restarted.seal(), sealed)

            def unexpected_post(*args):
                raise AssertionError("activated identity must not POST again")

            self.assertTrue(EnrollmentService(restarted, enabled=True, post=unexpected_post).enroll_once())

    def test_disabled_enrollment_sends_nothing(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = IdentityManager(FakeLink(), directory)

            def unexpected_post(*args):
                raise AssertionError("disabled enrollment must not POST")

            service = EnrollmentService(manager, enabled=False, post=unexpected_post)
            self.assertFalse(service.enroll_once())
            self.assertEqual(manager.enrollment_state, "disabled")
            self.assertIsNone(manager.identity())

    def test_enrollment_conflict_never_activates(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = IdentityManager(FakeLink(), directory)
            service = EnrollmentService(manager, enabled=True, post=lambda *args: (409, b"conflict"))
            self.assertFalse(service.enroll_once())
            self.assertFalse(manager.is_activated())
            self.assertEqual(manager.enrollment_state, "identity_conflict")
            self.assertEqual(manager.error, "identity_conflict")

    def test_public_status_contains_no_secret_material(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = IdentityManager(FakeLink(), directory)
            identity = manager.ensure()
            public = json.dumps(manager.status())
            self.assertNotIn(identity.record["secret_hex"], public)
            self.assertNotIn(identity.robot_key().hex(), public)
            self.assertNotIn(identity.robot_token(), public)
            self.assertNotIn(TEST_UID.hex(), public)


if __name__ == "__main__":
    unittest.main()
