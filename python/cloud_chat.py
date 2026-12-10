"""AES-256-GCM gateway transport and the Uno Q PWA chat bridge."""
import asyncio
import json
import secrets

import websockets
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import WebSocket, WebSocketDisconnect

MAX_MESSAGE_BYTES = 8192
MAX_FRAME_BYTES = 65536
REPLY_CHUNK_BYTES = 1500


class CloudChatError(Exception):
    pass


def encrypt_frame(identity, plaintext, iv=None):
    robot_id = identity.frame_id()
    if len(robot_id) != 16:
        raise CloudChatError("robot ID must be 16 bytes")
    if isinstance(plaintext, str):
        plaintext = plaintext.encode("utf-8")
    if len(plaintext) > MAX_MESSAGE_BYTES:
        raise CloudChatError("message is too large")
    iv = secrets.token_bytes(12) if iv is None else iv
    if len(iv) != 12:
        raise CloudChatError("IV must be 12 bytes")
    encrypted = AESGCM(identity.robot_key()).encrypt(iv, plaintext, robot_id)
    return robot_id + iv + encrypted


def decrypt_frame(identity, frame):
    if not isinstance(frame, bytes) or len(frame) < 44 or len(frame) > MAX_FRAME_BYTES:
        raise CloudChatError("invalid encrypted frame size")
    robot_id = identity.frame_id()
    if frame[:16] != robot_id:
        raise CloudChatError("encrypted frame has a different robot ID")
    iv = frame[16:28]
    try:
        plaintext = AESGCM(identity.robot_key()).decrypt(iv, frame[28:], robot_id)
    except (InvalidTag, ValueError) as exc:
        raise CloudChatError("encrypted frame authentication failed") from exc
    if len(plaintext) > MAX_MESSAGE_BYTES:
        raise CloudChatError("decrypted message is too large")
    return plaintext


def chunk_text(text, max_bytes=REPLY_CHUNK_BYTES):
    if max_bytes < 1:
        raise ValueError("max_bytes must be positive")
    chunks = []
    current = ""
    current_bytes = 0
    for char in text:
        size = len(char.encode("utf-8"))
        if current and current_bytes + size > max_bytes:
            chunks.append(current)
            current = ""
            current_bytes = 0
        current += char
        current_bytes += size
    if current or not chunks:
        chunks.append(current)
    return chunks


class CloudChatService:
    def __init__(self, identity, enabled=False, log=None, path="/v1/chat/ingress"):
        self.identity = identity
        self.enabled = enabled
        self.log = log or (lambda message: None)
        self.path = path
        self._sock = None
        self._task = None
        self._generation = 0
        self._write_lock = asyncio.Lock()
        self._clients = {}
        self._reply_waiters = {}
        self._stopping = False
        self._set_state("disabled" if not enabled else "waiting_for_identity")

    def _set_state(self, state):
        self.identity.chat_state = state

    def start(self):
        if not self.enabled or self._task is not None:
            return
        self._stopping = False
        self._task = asyncio.create_task(self._upstream_worker(), name="mpx-cloud-chat")

    async def stop(self):
        self._stopping = True
        sock = self._sock
        if sock is not None:
            await sock.close()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        self._sock = None
        self._set_state("disabled")

    async def _identity_ready(self):
        identity = await asyncio.to_thread(self.identity.ensure)
        if identity is None:
            self._set_state(self.identity.state)
            return False
        activated = await asyncio.to_thread(self.identity.is_activated)
        if not activated:
            self._set_state("waiting_for_enrollment")
            return False
        return True

    async def _upstream_worker(self):
        retry_delay = 1
        while self.enabled and not self._stopping:
            if not await self._identity_ready():
                await asyncio.sleep(2)
                continue
            url = self.identity.cloud_url.replace("http://", "ws://", 1).replace("https://", "wss://", 1) + self.path
            self._set_state("connecting")
            try:
                async with websockets.connect(
                    url,
                    ping_interval=15,
                    ping_timeout=20,
                    open_timeout=10,
                    close_timeout=5,
                    max_size=MAX_FRAME_BYTES,
                ) as sock:
                    self._sock = sock
                    self._generation += 1
                    generation = self._generation
                    retry_delay = 1
                    self.identity.error = ""
                    self._set_state("connected")
                    async for frame in sock:
                        if isinstance(frame, bytes):
                            await self._handle_downstream(frame, generation)
            except asyncio.CancelledError:
                raise
            except Exception:
                if self._stopping:
                    break
                self._set_state("reconnecting")
            finally:
                self._sock = None
            if self._stopping:
                break
            self._set_state("reconnecting")
            await asyncio.sleep(retry_delay)
            retry_delay = min(30, retry_delay * 2)

    async def send_json(self, payload):
        if not self.enabled:
            raise CloudChatError("Cloud chat is disabled")
        sock = self._sock
        if sock is None:
            raise CloudChatError("Upstream not available")
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        identity = await asyncio.to_thread(self.identity.ensure)
        if identity is None:
            raise CloudChatError("No robot identity")
        frame = encrypt_frame(identity, text)
        generation = self._generation
        async with self._write_lock:
            if sock is not self._sock or generation != self._generation:
                raise CloudChatError("Upstream changed before the message could be sent")
            await asyncio.wait_for(sock.send(frame), timeout=5)

    async def _send_client(self, ws, payload):
        client = self._clients.get(ws)
        if client is None:
            return
        try:
            async with client["lock"]:
                await asyncio.wait_for(
                    ws.send_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":"))),
                    timeout=2,
                )
        except Exception:
            self._clients.pop(ws, None)

    async def _broadcast(self, payload, session_id=""):
        clients = list(self._clients)
        for ws in clients:
            if session_id and self._clients.get(ws, {}).get("session_id") != session_id:
                continue
            await self._send_client(ws, payload)

    async def _handle_downstream(self, frame, generation):
        if generation != self._generation:
            return
        try:
            plaintext = decrypt_frame(self.identity.ensure(), frame)
            message = json.loads(plaintext.decode("utf-8"))
        except (CloudChatError, UnicodeDecodeError, ValueError):
            return
        if not isinstance(message, dict) or not isinstance(message.get("type"), str):
            return
        kind = message["type"]
        session_id = message.get("session_id", "")
        if not isinstance(session_id, str) or len(session_id) > 64:
            return
        if kind == "chat_reply":
            text = message.get("text", "")
            if not isinstance(text, str):
                return
            commands = message.get("commands", [])
            if isinstance(commands, list) and commands:
                await self._broadcast({
                    "type": "error",
                    "text": "Legacy Lua commands are not supported on Uno Q",
                    "session_id": session_id,
                }, session_id)
            if text:
                for waiter in list(self._reply_waiters.get(session_id, [])):
                    waiter.put_nowait(text)
                chunks = chunk_text(text)
                total = len(chunks)
                for seq, chunk in enumerate(chunks):
                    payload_type = "chat_reply" if total == 1 else "chat_reply_chunk"
                    payload = {"type": payload_type, "text": chunk, "session_id": session_id}
                    if total > 1:
                        payload.update(seq=seq, total=total)
                    await self._broadcast(payload, session_id)
            return
        if kind in ("step", "openclaw_action", "voice_turn", "voice_step", "voice_state", "voice_tool", "error"):
            await self._broadcast(message, session_id)

    async def _handle_client_message(self, ws, message):
        kind = message.get("type")
        if not isinstance(kind, str):
            await self._send_client(ws, {"type": "error", "text": "The message has no type"})
            return
        client = self._clients[ws]
        if kind == "session_reset":
            session_id = message.get("session_id", "")
            if not isinstance(session_id, str) or not session_id or len(session_id) > 64:
                await self._send_client(ws, {"type": "error", "text": "The message has no valid session_id"})
                return
            client["session_id"] = session_id
            client["brain"] = "local" if message.get("brain") == "local" else "cloud"
            if client["brain"] == "cloud" and self._sock is not None:
                try:
                    await self.send_json(message)
                except CloudChatError:
                    pass
            await self._send_client(ws, {"type": "ack", "status": "session_reset", "session_id": session_id})
            return
        if kind == "permission_response":
            await self._send_client(ws, {"type": "ack", "status": "permission_received"})
            return
        if kind == "phone_audio":
            await self._send_client(ws, {"type": "phone_audio", "ok": False, "error": "phone audio disabled at build time"})
            return
        if kind != "user_chat_input":
            await self._send_client(ws, {"type": "error", "text": "Unsupported message type"})
            return
        text = message.get("text")
        session_id = message.get("session_id") or client["session_id"]
        if not isinstance(text, str) or not text.strip() or not session_id:
            await self._send_client(ws, {"type": "error", "text": "The message needs text and session_id"})
            return
        if len(text.encode("utf-8")) > 4096:
            await self._send_client(ws, {"type": "error", "text": "The message is too large"})
            return
        brain = "local" if message.get("brain") == "local" else client.get("brain", "cloud")
        if brain == "local":
            await self._send_client(ws, {
                "type": "error",
                "text": "Pupper is not available in this Uno Q build yet",
                "session_id": session_id,
            })
            return
        message["session_id"] = session_id
        message["brain"] = "cloud"
        try:
            await self.send_json(message)
            await self._send_client(ws, {"type": "ack", "status": "sent", "session_id": session_id})
        except CloudChatError as exc:
            await self._send_client(ws, {"type": "error", "text": str(exc), "session_id": session_id})

    async def handle_client(self, ws: WebSocket):
        await ws.accept()
        self._clients[ws] = {"session_id": "", "brain": "local", "lock": asyncio.Lock()}
        try:
            while True:
                event = await ws.receive()
                if event["type"] == "websocket.disconnect":
                    break
                if event.get("bytes") is not None:
                    continue
                text = event.get("text")
                if text is None or len(text.encode("utf-8")) > MAX_MESSAGE_BYTES:
                    await self._send_client(ws, {"type": "error", "text": "The message is too large"})
                    continue
                try:
                    message = json.loads(text)
                except ValueError:
                    await self._send_client(ws, {"type": "error", "text": "Malformed JSON"})
                    continue
                if not isinstance(message, dict):
                    await self._send_client(ws, {"type": "error", "text": "Expected a JSON object"})
                    continue
                await self._handle_client_message(ws, message)
        except WebSocketDisconnect:
            pass
        finally:
            self._clients.pop(ws, None)

    async def send_rest(self, text, session_id):
        if not isinstance(text, str) or not text.strip():
            raise CloudChatError("missing text")
        session_id = session_id or secrets.token_hex(16)
        queue = asyncio.Queue()
        self._reply_waiters.setdefault(session_id, []).append(queue)
        try:
            await self.send_json({
                "type": "user_chat_input",
                "text": text,
                "session_id": session_id,
                "brain": "cloud",
            })
            try:
                reply = await asyncio.wait_for(queue.get(), timeout=30)
                return {
                    "type": "chat_reply",
                    "text": reply,
                    "commands": [],
                    "session_id": session_id,
                }
            except TimeoutError:
                return {"type": "ack", "status": "sent", "session_id": session_id}
        finally:
            waiters = self._reply_waiters.get(session_id, [])
            if queue in waiters:
                waiters.remove(queue)
            if not waiters:
                self._reply_waiters.pop(session_id, None)
