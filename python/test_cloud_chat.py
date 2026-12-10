import asyncio
import json
import unittest
from unittest.mock import patch

import websockets

from cloud_chat import (
    MAX_MESSAGE_BYTES,
    CloudChatError,
    CloudChatService,
    chunk_text,
    decrypt_frame,
    encrypt_frame,
)
from test_identity import test_identity


FIXED_IV = bytes(range(12))
FIXED_PLAINTEXT = '{"type":"user_chat_input","text":"hello 🐕","session_id":"s"}'
FIXED_FRAME = bytes.fromhex(
    "4d50582d414a5a374a38593059544453000102030405060708090a0b"
    "47e6606a9860f8960b5b9c67605efcccf97b2ae8cebf0673d39bd7f756"
    "e626b4f49037bccbe8307e89642763d596a17a6822064e5af6d30ba782"
    "e7769768388266070e4cef0dca543091466b655c21"
)


DEFAULT_IDENTITY = object()


class FakeManager:
    def __init__(self, identity=DEFAULT_IDENTITY, activated=True):
        self._identity = test_identity() if identity is DEFAULT_IDENTITY else identity
        self.activated = activated
        self.cloud_url = "http://127.0.0.1:1"
        self.state = "ready" if self._identity is not None else "unprovisioned"
        self.enrollment_state = "activated" if activated else "disabled"
        self.error = ""

    def ensure(self):
        return self._identity

    def is_activated(self):
        return self.activated


class FakeUpstream:
    def __init__(self):
        self.sent = []

    async def send(self, frame):
        self.sent.append(frame)

    async def close(self):
        pass


class FakeBrowser:
    def __init__(self, events=()):
        self.events = list(events)
        self.sent = []
        self.accepted = False

    async def accept(self):
        self.accepted = True

    async def receive(self):
        return self.events.pop(0)

    async def send_text(self, text):
        self.sent.append(json.loads(text))


def attach(service, browser, session_id="", brain="cloud"):
    service._clients[browser] = {
        "session_id": session_id,
        "brain": brain,
        "lock": asyncio.Lock(),
    }


async def wait_until(predicate, timeout=3):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)


class CryptoTest(unittest.TestCase):
    def setUp(self):
        self.identity = test_identity()

    def test_node_known_answer_vector(self):
        frame = encrypt_frame(self.identity, FIXED_PLAINTEXT, FIXED_IV)
        self.assertEqual(frame, FIXED_FRAME)
        self.assertEqual(decrypt_frame(self.identity, frame).decode("utf-8"), FIXED_PLAINTEXT)

    def test_roundtrip_empty_ascii_unicode_and_maximum(self):
        for text in ("", "hello", "Mini Pupper 🐕 — 你好", "x" * MAX_MESSAGE_BYTES):
            with self.subTest(length=len(text.encode("utf-8"))):
                frame = encrypt_frame(self.identity, text)
                self.assertEqual(decrypt_frame(self.identity, frame), text.encode("utf-8"))

    def test_wrong_key_and_id_fail_closed(self):
        frame = encrypt_frame(self.identity, "secret", FIXED_IV)
        wrong_key = test_identity()
        wrong_key._key = bytes(reversed(wrong_key.robot_key()))
        with self.assertRaises(CloudChatError):
            decrypt_frame(wrong_key, frame)
        wrong_id = bytearray(frame)
        wrong_id[4] ^= 1
        with self.assertRaisesRegex(CloudChatError, "different robot ID"):
            decrypt_frame(self.identity, bytes(wrong_id))

    def test_tampering_truncation_and_trailing_data_fail(self):
        frame = encrypt_frame(self.identity, "authenticated", FIXED_IV)
        for offset in (4, 16, 28, len(frame) - 1):
            with self.subTest(offset=offset):
                changed = bytearray(frame)
                changed[offset] ^= 1
                with self.assertRaises(CloudChatError):
                    decrypt_frame(self.identity, bytes(changed))
        for short in (b"", bytes(43), frame[:-1]):
            with self.subTest(length=len(short)):
                with self.assertRaises(CloudChatError):
                    decrypt_frame(self.identity, short)
        with self.assertRaises(CloudChatError):
            decrypt_frame(self.identity, frame + b"trailing")

    def test_every_encryption_gets_a_fresh_iv(self):
        first = encrypt_frame(self.identity, "same")
        second = encrypt_frame(self.identity, "same")
        self.assertNotEqual(first[16:28], second[16:28])
        self.assertNotEqual(first, second)
        with self.assertRaisesRegex(CloudChatError, "IV must be 12 bytes"):
            encrypt_frame(self.identity, "bad IV", bytes(11))

    def test_message_size_is_bounded(self):
        with self.assertRaisesRegex(CloudChatError, "too large"):
            encrypt_frame(self.identity, b"x" * (MAX_MESSAGE_BYTES + 1))

    def test_chunks_preserve_utf8_and_reassembly_metadata(self):
        text = "A🐕éZ" * 100
        chunks = chunk_text(text, max_bytes=11)
        self.assertGreater(len(chunks), 1)
        self.assertEqual("".join(chunks), text)
        self.assertTrue(all(len(chunk.encode("utf-8")) <= 11 for chunk in chunks))
        self.assertEqual(chunk_text(""), [""])
        with self.assertRaises(ValueError):
            chunk_text(text, max_bytes=0)


class ChatServiceTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.manager = FakeManager()
        self.service = CloudChatService(self.manager, enabled=True)
        self.upstream = FakeUpstream()
        self.service._sock = self.upstream
        self.service._generation = 1

    async def asyncTearDown(self):
        await self.service.stop()

    async def test_client_sessions_and_brains_are_independent(self):
        cloud = FakeBrowser()
        local = FakeBrowser()
        attach(self.service, cloud)
        attach(self.service, local)
        await self.service._handle_client_message(cloud, {
            "type": "session_reset", "session_id": "cloud-session", "brain": "cloud",
        })
        await self.service._handle_client_message(local, {
            "type": "session_reset", "session_id": "local-session", "brain": "local",
        })
        self.assertEqual(len(self.upstream.sent), 1)
        self.assertEqual(cloud.sent[-1]["status"], "session_reset")
        self.assertEqual(local.sent[-1]["status"], "session_reset")

        await self.service._handle_client_message(cloud, {
            "type": "user_chat_input", "text": "cloud text", "session_id": "cloud-session",
        })
        await self.service._handle_client_message(local, {
            "type": "user_chat_input", "text": "local text", "session_id": "local-session",
        })
        self.assertEqual(len(self.upstream.sent), 2)
        self.assertEqual(cloud.sent[-1]["status"], "sent")
        self.assertIn("Pupper is not available", local.sent[-1]["text"])
        sent = json.loads(decrypt_frame(self.manager.ensure(), self.upstream.sent[-1]))
        self.assertEqual(sent["brain"], "cloud")
        self.assertEqual(sent["session_id"], "cloud-session")

    async def test_malformed_oversized_and_binary_browser_messages(self):
        browser = FakeBrowser([
            {"type": "websocket.receive", "text": "{broken"},
            {"type": "websocket.receive", "text": "[]"},
            {"type": "websocket.receive", "text": "x" * (MAX_MESSAGE_BYTES + 1)},
            {"type": "websocket.receive", "bytes": b"\x00\x01"},
            {"type": "websocket.receive", "text": '{"type":"unknown"}'},
            {"type": "websocket.disconnect"},
        ])
        await self.service.handle_client(browser)
        self.assertTrue(browser.accepted)
        self.assertNotIn(browser, self.service._clients)
        self.assertEqual([event["text"] for event in browser.sent], [
            "Malformed JSON", "Expected a JSON object", "The message is too large", "Unsupported message type",
        ])

    async def test_step_reply_and_legacy_lua_rejection_are_session_scoped(self):
        selected = FakeBrowser()
        other = FakeBrowser()
        attach(self.service, selected, "wanted")
        attach(self.service, other, "other")
        step = encrypt_frame(self.manager.ensure(), json.dumps({
            "type": "step", "text": "working", "seq": 1, "total": 1, "session_id": "wanted",
        }))
        await self.service._handle_downstream(step, 1)
        reply = encrypt_frame(self.manager.ensure(), json.dumps({
            "type": "chat_reply", "text": "done", "session_id": "wanted",
            "commands": [{"type": "lua", "script": "os.execute('never')"}],
        }))
        await self.service._handle_downstream(reply, 1)
        self.assertEqual(other.sent, [])
        self.assertEqual([event["type"] for event in selected.sent], ["step", "error", "chat_reply"])
        self.assertIn("Legacy Lua commands are not supported", selected.sent[1]["text"])
        self.assertEqual(selected.sent[-1]["text"], "done")

    async def test_long_reply_chunks_reassemble_exactly(self):
        browser = FakeBrowser()
        attach(self.service, browser, "long")
        text = "🐕" * 1000
        frame = encrypt_frame(self.manager.ensure(), json.dumps({
            "type": "chat_reply", "text": text, "session_id": "long",
        }, ensure_ascii=False))
        await self.service._handle_downstream(frame, 1)
        self.assertTrue(all(event["type"] == "chat_reply_chunk" for event in browser.sent))
        self.assertEqual([event["seq"] for event in browser.sent], list(range(len(browser.sent))))
        self.assertEqual({event["total"] for event in browser.sent}, {len(browser.sent)})
        self.assertEqual("".join(event["text"] for event in browser.sent), text)

    async def test_rest_replies_are_correlated_by_session(self):
        first = asyncio.create_task(self.service.send_rest("first", "one"))
        second = asyncio.create_task(self.service.send_rest("second", "two"))
        await wait_until(lambda: len(self.upstream.sent) == 2)
        for session_id, text in (("two", "reply two"), ("one", "reply one")):
            frame = encrypt_frame(self.manager.ensure(), json.dumps({
                "type": "chat_reply", "text": text, "session_id": session_id,
            }))
            await self.service._handle_downstream(frame, 1)
        replies = await asyncio.wait_for(asyncio.gather(first, second), timeout=1)
        self.assertEqual([reply["text"] for reply in replies], ["reply one", "reply two"])
        self.assertEqual(self.service._reply_waiters, {})

    async def test_late_generation_cannot_complete_rest_request(self):
        request = asyncio.create_task(self.service.send_rest("hello", "current"))
        await wait_until(lambda: len(self.upstream.sent) == 1)
        self.service._generation = 2
        reply = encrypt_frame(self.manager.ensure(), json.dumps({
            "type": "chat_reply", "text": "stale", "session_id": "current",
        }))
        await self.service._handle_downstream(reply, 1)
        self.assertFalse(request.done())
        await self.service._handle_downstream(reply, 2)
        self.assertEqual((await asyncio.wait_for(request, timeout=1))["text"], "stale")

    async def test_invalid_downstream_messages_are_ignored(self):
        browser = FakeBrowser()
        attach(self.service, browser, "safe")
        frames = [
            b"not encrypted",
            encrypt_frame(self.manager.ensure(), b"\xff"),
            encrypt_frame(self.manager.ensure(), "[]"),
            encrypt_frame(self.manager.ensure(), '{"type":"chat_reply","text":1,"session_id":"safe"}'),
            encrypt_frame(self.manager.ensure(), '{"type":"chat_reply","text":"bad","session_id":1}'),
        ]
        for frame in frames:
            await self.service._handle_downstream(frame, 1)
        self.assertEqual(browser.sent, [])

    async def test_disconnected_and_no_identity_sends_fail_without_frames(self):
        self.service._sock = None
        with self.assertRaisesRegex(CloudChatError, "Upstream not available"):
            await self.service.send_json({"type": "user_chat_input"})
        self.service._sock = self.upstream
        self.manager._identity = None
        with self.assertRaisesRegex(CloudChatError, "No robot identity"):
            await self.service.send_json({"type": "user_chat_input"})
        self.assertEqual(self.upstream.sent, [])

    async def test_disabled_no_identity_and_unactivated_never_connect(self):
        disabled = CloudChatService(self.manager, enabled=False)
        disabled.start()
        self.assertIsNone(disabled._task)
        with self.assertRaisesRegex(CloudChatError, "disabled"):
            await disabled.send_json({})

        with patch("cloud_chat.websockets.connect") as connect:
            for manager in (FakeManager(identity=None), FakeManager(activated=False)):
                service = CloudChatService(manager, enabled=True)
                service.start()
                await asyncio.sleep(0.05)
                self.assertIsNotNone(service._task)
                await service.stop()
            connect.assert_not_called()


class LocalGatewayTest(unittest.IsolatedAsyncioTestCase):
    async def test_encrypted_bidirectional_frames_and_reconnect(self):
        identity = test_identity()
        manager = FakeManager(identity)
        connections = []
        received = []
        paths = []

        async def gateway(sock):
            connections.append(sock)
            paths.append(sock.request.path)
            async for frame in sock:
                self.assertIsInstance(frame, bytes)
                message = json.loads(decrypt_frame(identity, frame))
                received.append(message)
                await sock.send(encrypt_frame(identity, json.dumps({
                    "type": "chat_reply",
                    "text": "local gateway: " + message["text"],
                    "session_id": message["session_id"],
                })))
                if len(connections) == 1:
                    await sock.close()
                    return

        async with websockets.serve(gateway, "127.0.0.1", 0, ping_interval=None) as server:
            port = server.sockets[0].getsockname()[1]
            manager.cloud_url = f"http://127.0.0.1:{port}"
            service = CloudChatService(manager, enabled=True)
            service.start()
            try:
                await wait_until(lambda: len(connections) == 1 and manager.chat_state == "connected")
                reply = await service.send_rest("first", "integration")
                self.assertEqual(reply["text"], "local gateway: first")
                await wait_until(lambda: (
                    len(connections) == 2 and service._generation >= 2 and manager.chat_state == "connected"
                ))
                second_reply = await service.send_rest("second", "integration")
                self.assertEqual(second_reply["text"], "local gateway: second")
                self.assertEqual([message["text"] for message in received], ["first", "second"])
                self.assertEqual(paths, ["/v1/chat/ingress", "/v1/chat/ingress"])
                self.assertGreaterEqual(service._generation, 2)
            finally:
                await service.stop()


if __name__ == "__main__":
    unittest.main()
