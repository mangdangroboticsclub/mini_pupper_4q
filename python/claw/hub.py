"""claw/hub.py -- the chat page's WebSocket (/v1/chat/ui), shared by both brains.

cloud_chat.CloudChatService (the encrypted link to the OpenClaw cloud) owns the
page sockets. This subclass adds what firmware-dev's chat_ws.cc also does on
that socket:
  * a message with "brain":"local" goes to the Local brain (claw/agent.py)
  * {"type":"permission_response","action_id":..,"approved":..} answers a
    permission prompt (claw/perms.py)
  * post(payload, session_id) lets the agent, a skill or a script reach the pages
    from their own threads (step / chat_reply / openclaw_action ...)
Everything else is the cloud service's, unchanged.
"""
import asyncio

from cloud_chat import CloudChatService


class ChatHub(CloudChatService):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.agent = None
        self.perms = None
        self.loop = None

    def _remember_loop(self):
        if self.loop is None:
            try:
                self.loop = asyncio.get_running_loop()
            except RuntimeError:
                pass

    def start(self):
        self._remember_loop()
        super().start()

    async def handle_client(self, ws):
        self._remember_loop()
        await super().handle_client(ws)

    def post(self, payload, session_id=""):
        """thread-safe: hand a frame to the open pages (those on session_id, or all)"""
        loop = self.loop
        if loop is None or loop.is_closed():
            return
        try:
            asyncio.run_coroutine_threadsafe(self._broadcast(payload, session_id or ""), loop)
        except RuntimeError:
            pass

    def clients(self):
        return len(self._clients)

    async def _handle_client_message(self, ws, message):
        client = self._clients.get(ws)
        kind = message.get("type")
        sid = message.get("session_id")
        if client is not None and isinstance(sid, str) and sid and len(sid) <= 64 and kind != "permission_response":
            client["session_id"] = sid                  # replies to this page's conversation reach it
        if kind == "permission_response" and self.perms is not None:
            self.perms.respond(message.get("action_id"), message.get("approved") is True)
            await self._send_client(ws, {"type": "ack", "status": "permission_received"})
            return
        if kind == "session_reset" and message.get("brain") == "local" and client is not None:
            if isinstance(sid, str) and sid and len(sid) <= 64:
                client["brain"] = "local"
                await self._send_client(ws, {"type": "ack", "status": "session_reset", "session_id": sid})
                return
        local = message.get("brain") == "local" or (message.get("brain") is None and client is not None
                                                     and client.get("brain") == "local")
        if kind == "user_chat_input" and local and self.agent is not None:
            text = message.get("text")
            session_id = sid if isinstance(sid, str) and sid else (client or {}).get("session_id", "")
            if isinstance(text, str) and len(text.encode("utf-8")) > 4096:
                await self._send_client(ws, {"type": "error", "text": "The message is too large"})
                return
            why = await asyncio.to_thread(self.agent.submit, session_id, text if isinstance(text, str) else "")
            await self._send_client(ws, {"type": "error", "text": why, "session_id": session_id} if why
                                    else {"type": "ack", "status": "sent", "session_id": session_id})
            return
        await super()._handle_client_message(ws, message)
