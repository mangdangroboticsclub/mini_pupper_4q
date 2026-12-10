"""Uno Q robot identity, key derivation, sealing, and direct cloud enrollment."""
import copy
import fcntl
import hashlib
import hmac
import json
import os
import secrets
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
ID_LEN = 16
KEY_LEN = 32
DERIVE_LABEL = b"mpx/v1/robot-key"
KEYFP_LABEL = b"mpx/v1/key-fp"
TOKEN_LABEL = b"mpx-ai-v1:"
ID_DERIVATION = "mpx/unoq/robot-id/v1"
HARDWARE_SOURCE = "stm32u585"
PLATFORM = "unoq"
DEFAULT_CLOUD_URL = "http://api.mangdang.org"
DEFAULT_SEAL_KEY = Path(__file__).resolve().parent / "certs" / "prov_seal_pub.pem"


class IdentityError(Exception):
    pass


class HardwareMismatch(IdentityError):
    pass


def luhn32_check(body):
    if len(body) != 11:
        raise IdentityError("robot ID body must have 11 symbols")
    factor = 2
    total = 0
    for char in reversed(body):
        if char not in ALPHABET:
            raise IdentityError("invalid robot ID symbol")
        value = factor * ALPHABET.index(char)
        factor = 1 if factor == 2 else 2
        total += value // 32 + value % 32
    return ALPHABET[(32 - total % 32) % 32]


def robot_id_valid(robot_id):
    if not isinstance(robot_id, str) or len(robot_id) != ID_LEN:
        return False
    if not (robot_id.startswith("MPX-") or robot_id.startswith("DEV-")):
        return False
    try:
        return luhn32_check(robot_id[4:15]) == robot_id[15]
    except IdentityError:
        return False


def robot_id_for_uid(uid):
    if len(uid) != 12 or not any(uid) or len(set(uid)) == 1:
        raise IdentityError("invalid STM32 UID")
    digest = hashlib.sha256(ID_DERIVATION.encode("ascii") + b"\x00" + uid).digest()
    body_value = int.from_bytes(digest, "big") >> 201
    body = "".join(ALPHABET[(body_value >> shift) & 31] for shift in range(50, -1, -5))
    return f"MPX-{body}{luhn32_check(body)}"


def hardware_fingerprint(uid):
    return hashlib.sha256(b"mpx/unoq/hardware-fp\x00" + uid).hexdigest()


def device_address(uid):
    raw = bytearray(hashlib.sha256(b"mpx/unoq/device-address\x00" + uid).digest()[:6])
    raw[0] = (raw[0] | 0x02) & 0xFE
    return bytes(raw)


def normalize_cloud_url(url):
    parts = urlsplit((url or "").strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise IdentityError("cloud URL must be an http(s) origin")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise IdentityError("cloud URL must not contain credentials, query, or fragment")
    try:
        parts.port
    except ValueError as exc:
        raise IdentityError("invalid cloud port") from exc
    path = parts.path.rstrip("/")
    if path:
        raise IdentityError("cloud URL must be an origin without a path")
    return f"{parts.scheme}://{parts.netloc}"


def _validate_record(record):
    if record.get("format") != 1 or record.get("platform") != PLATFORM:
        raise IdentityError("unsupported identity record")
    if not robot_id_valid(record.get("robot_id")):
        raise IdentityError("invalid robot ID in identity record")
    if record.get("id_derivation") != ID_DERIVATION or record.get("hardware_source") != HARDWARE_SOURCE:
        raise IdentityError("unsupported identity source")
    fp = record.get("hardware_fp", "")
    if len(fp) != 64 or any(c not in "0123456789abcdef" for c in fp):
        raise IdentityError("invalid hardware fingerprint")
    try:
        secret = bytes.fromhex(record.get("secret_hex", ""))
        address = bytes.fromhex(record.get("device_address", ""))
    except ValueError as exc:
        raise IdentityError("invalid identity encoding") from exc
    if len(secret) != KEY_LEN or len(set(secret)) == 1:
        raise IdentityError("invalid root secret")
    if len(address) != 6:
        raise IdentityError("invalid device address")
    kv = record.get("kv", record.get("kv_base"))
    if not isinstance(kv, int) or not 1 <= kv <= 0xFFFFFFFF:
        raise IdentityError("invalid key version")
    if not isinstance(record.get("kv_base"), int) or record["kv_base"] < 1:
        raise IdentityError("invalid base key version")
    if not isinstance(record.get("activations", {}), dict):
        raise IdentityError("invalid activation state")
    if not isinstance(record.get("seal_key_id", 0), int):
        raise IdentityError("invalid seal key ID")
    blob_hex = record.get("seal_blob", "")
    if blob_hex:
        try:
            if len(bytes.fromhex(blob_hex)) != 392:
                raise IdentityError("invalid sealed blob")
        except ValueError as exc:
            raise IdentityError("invalid sealed blob") from exc
    version = record.get("app_version", "mpx-unoq/1")
    if not isinstance(version, str) or not version or len(version.encode("ascii")) > 32 or "\x00" in version:
        raise IdentityError("invalid application version")
    return secret


class Identity:
    def __init__(self, record):
        self.record = copy.deepcopy(record)
        secret = _validate_record(self.record)
        self._key = hmac.new(
            secret,
            DERIVE_LABEL + b"\x00" + self.robot_id.encode("ascii") + self.key_version.to_bytes(4, "big"),
            hashlib.sha256,
        ).digest()

    @property
    def robot_id(self):
        return self.record["robot_id"]

    @property
    def key_version(self):
        return self.record.get("kv", self.record["kv_base"])

    @property
    def key_fp(self):
        return hmac.new(self._key, KEYFP_LABEL, hashlib.sha256).hexdigest()[:16]

    def frame_id(self):
        return self.robot_id.encode("ascii")

    def robot_key(self):
        return self._key

    def robot_token(self):
        signature = hmac.new(self._key, TOKEN_LABEL + self.robot_id.encode("ascii"), hashlib.sha256).hexdigest()
        return f"{self.robot_id}.{signature[:32]}"

    def seal(self, public_pem):
        public_key = serialization.load_pem_public_key(public_pem)
        if not isinstance(public_key, rsa.RSAPublicKey) or public_key.key_size != 3072:
            raise IdentityError("enrollment requires an RSA-3072 public key")
        plain = bytearray(149)
        plain[0:4] = b"MPXK"
        plain[4] = 1
        plain[5:9] = self.key_version.to_bytes(4, "big")
        plain[9:25] = self.frame_id()
        plain[25:41] = secrets.token_bytes(16)
        plain[41:73] = self._key
        plain[73:79] = bytes.fromhex(self.record["device_address"])
        plain[79:81] = (0).to_bytes(2, "big")
        plain[81:85] = (0).to_bytes(4, "big")
        app_version = self.record.get("app_version", "mpx-unoq/1").encode("ascii")
        plain[85:117] = app_version + b"\x00" * (32 - len(app_version))
        ciphertext = public_key.encrypt(
            bytes(plain),
            padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None),
        )
        return b"MPXS" + bytes((1, self.record.get("seal_key_id", 0), 0, 0)) + ciphertext


class IdentityStore:
    def __init__(self, base_dir):
        self.directory = Path(base_dir) / ".identity"
        self.path = self.directory / "identity.json"
        self.lock_path = self.directory / "identity.lock"
        self._thread_lock = threading.Lock()

    def _lock(self):
        return self

    def __enter__(self):
        self._thread_lock.__enter__()
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.directory, 0o700)
        self._lock_file = open(self.lock_path, "a")
        os.chmod(self.lock_path, 0o600)
        fcntl.flock(self._lock_file.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, exc_type, exc, tb):
        fcntl.flock(self._lock_file.fileno(), fcntl.LOCK_UN)
        self._lock_file.close()
        self._thread_lock.__exit__(exc_type, exc, tb)

    def _load_unlocked(self):
        if not self.path.exists():
            return None
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                record = json.load(handle)
        except (OSError, ValueError) as exc:
            raise IdentityError("identity record is unreadable or corrupt") from exc
        if not isinstance(record, dict):
            raise IdentityError("identity record is not an object")
        _validate_record(record)
        return record

    def load(self):
        with self._lock():
            return self._load_unlocked()

    def _save_unlocked(self, record):
        _validate_record(record)
        fd, temp_name = tempfile.mkstemp(prefix="identity.", suffix=".tmp", dir=self.directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                os.chmod(temp_name, 0o600)
                json.dump(record, handle, sort_keys=True, separators=(",", ":"))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, self.path)
            os.chmod(self.path, 0o600)
            dir_fd = os.open(self.directory, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except Exception:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise

    def save(self, record):
        with self._lock():
            self._save_unlocked(record)

    def get_or_create(self, uid, app_version):
        expected_id = robot_id_for_uid(uid)
        expected_fp = hardware_fingerprint(uid)
        with self._lock():
            record = self._load_unlocked()
            if record is not None:
                if (record.get("robot_id") != expected_id or
                        record.get("hardware_fp") != expected_fp or
                        record.get("id_derivation") != ID_DERIVATION or
                        record.get("hardware_source") != HARDWARE_SOURCE or
                        record.get("device_address") != device_address(uid).hex()):
                    raise HardwareMismatch("identity record belongs to different hardware")
                return Identity(record)
            record = {
                "format": 1,
                "platform": PLATFORM,
                "robot_id": expected_id,
                "id_derivation": ID_DERIVATION,
                "hardware_source": HARDWARE_SOURCE,
                "hardware_fp": expected_fp,
                "device_address": device_address(uid).hex(),
                "secret_hex": secrets.token_bytes(KEY_LEN).hex(),
                "kv_base": 1,
                "kv": 1,
                "created_at": time.time(),
                "app_version": app_version,
                "seal_key_id": 0,
                "seal_blob": "",
                "activations": {},
            }
            identity = Identity(record)
            self._save_unlocked(identity.record)
            return identity


class IdentityManager:
    def __init__(self, link, base_dir, cloud_url=DEFAULT_CLOUD_URL, app_version="mpx-unoq/1", log=None):
        self.link = link
        self.store = IdentityStore(base_dir)
        self.cloud_url = normalize_cloud_url(cloud_url)
        self.app_version = app_version
        self.log = log or (lambda message: None)
        self._identity = None
        self._ensure_lock = threading.Lock()
        self.state = "unprovisioned"
        self.enrollment_state = "disabled"
        self.error = ""

    def ensure(self):
        with self._ensure_lock:
            if self._identity is not None:
                return self._identity
            try:
                uid = self.link.hardware_uid()
                self._identity = self.store.get_or_create(uid, self.app_version)
                self.state = "ready"
                self.error = ""
                self.log(f"identity ready: {self._identity.robot_id} key_fp={self._identity.key_fp}")
            except HardwareMismatch as exc:
                self.state = "hardware_mismatch"
                self.error = "hardware_mismatch"
                self.log(str(exc))
            except IdentityError as exc:
                self.state = "invalid"
                self.error = "invalid_identity"
                self.log(str(exc))
            except Exception:
                self.state = "unprovisioned"
                self.error = "uid_unavailable"
            return self._identity

    def identity(self):
        return self._identity

    def seal(self):
        identity = self.ensure()
        if identity is None:
            raise IdentityError("no usable identity")
        if identity.record.get("seal_blob"):
            return bytes.fromhex(identity.record["seal_blob"])
        blob = identity.seal(DEFAULT_SEAL_KEY.read_bytes())
        identity.record["seal_blob"] = blob.hex()
        self.store.save(identity.record)
        return blob

    def is_activated(self, cloud_url=None):
        if self._identity is None:
            return False
        return normalize_cloud_url(cloud_url or self.cloud_url) in self._identity.record.get("activations", {})

    def mark_activated(self, cloud_url=None):
        identity = self.ensure()
        if identity is None:
            raise IdentityError("cannot activate without an identity")
        cloud = normalize_cloud_url(cloud_url or self.cloud_url)
        identity.record.setdefault("activations", {})[cloud] = {"activated_at": time.time()}
        self.store.save(identity.record)

    def report_auth_failure(self, cloud_url=None):
        cloud = normalize_cloud_url(cloud_url or self.cloud_url)
        if self._identity is not None and cloud in self._identity.record.get("activations", {}):
            del self._identity.record["activations"][cloud]
            self.store.save(self._identity.record)
        self.enrollment_state = "auth_failed"
        self.error = "authentication_failed"

    def status(self):
        parts = urlsplit(self.cloud_url)
        identity = self._identity
        return {
            "host": parts.hostname or "",
            "port": parts.port or (443 if parts.scheme == "https" else 80),
            "robot_uuid": identity.robot_id if identity else "",
            "identity_state": "software" if identity else self.state,
            "key_fp": identity.key_fp if identity else "",
            "platform": PLATFORM,
            "cloud": self.cloud_url,
            "enrollment_state": self.enrollment_state,
            "chat_state": getattr(self, "chat_state", "disabled"),
            "error": self.error,
        }


class EnrollmentService:
    def __init__(self, identity, enabled=False, log=None, post=None):
        self.identity = identity
        self.enabled = enabled
        self.log = log or (lambda message: None)
        self.post = post or self._http_post
        self._stop = threading.Event()
        self._terminal = False
        self._thread = None
        if not enabled:
            self.identity.enrollment_state = "disabled"

    @staticmethod
    def _http_post(url, payload, timeout):
        request = urllib.request.Request(
            url,
            data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, response.read(4096)
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(4096)

    def start(self):
        if not self.enabled or self._thread is not None:
            return
        self.identity.enrollment_state = "ready"
        self._thread = threading.Thread(target=self._worker, name="mpx-enroll", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def enroll_once(self):
        if not self.enabled:
            return False
        current = self.identity.ensure()
        if current is None:
            self.identity.enrollment_state = self.identity.state
            self._terminal = self.identity.state in ("invalid", "hardware_mismatch")
            return False
        if self.identity.is_activated():
            self.identity.enrollment_state = "activated"
            return True
        self.identity.enrollment_state = "enrolling"
        self.identity.error = ""
        try:
            blob = self.identity.seal()
            payload = {
                "robot_uuid": current.robot_id,
                "kv": current.key_version,
                "seal_key_id": current.record.get("seal_key_id", 0),
                "blob": blob.hex(),
            }
            status, _ = self.post(
                self.identity.cloud_url + "/v1/provisioning/enroll",
                payload,
                10,
            )
            if status in (200, 201, 204):
                self.identity.mark_activated()
                self.identity.enrollment_state = "activated"
                self.identity.error = ""
                self.log(f"enrolled {current.robot_id} key_fp={current.key_fp}")
                return True
            if status == 409:
                self.identity.enrollment_state = "identity_conflict"
                self.identity.error = "identity_conflict"
                self._terminal = True
            elif status == 422:
                self.identity.enrollment_state = "invalid"
                self.identity.error = "enrollment_refused"
                self._terminal = True
            else:
                self.identity.enrollment_state = "error"
                self.identity.error = f"http_{status}" if status else "network_error"
        except Exception:
            self.identity.enrollment_state = "error"
            self.identity.error = "enrollment_error"
        return False

    def _worker(self):
        attempts = 0
        while not self._stop.is_set():
            if self.enroll_once():
                return
            if self._terminal:
                return
            delay = 5 if attempts < 12 else 30
            attempts += 1
            self._stop.wait(delay)
