"""claw/perms.py -- asking the owner before a skill, a script or the agent changes a file.

The ESP's network::request_permission(): an "openclaw_action" with status
"pending" and an action_id goes to every open chat page (the app's PermissionCard),
repeated every 5 s, and the call waits for {"type":"permission_response",
"action_id":..., "approved":true|false} or its timeout. Settings > "Allow
writes" (allow_writes, kept in settings.json) approves everything; POST
/v1/agent/permissions/grant approves up to 8 named files for a few minutes
(the Store's Download button, so installing a bought skill needs no prompt).

request() blocks: it is called from a skill's, a script's or the agent's own
thread. post(payload, session_id) is how a message reaches the pages: the hub
(claw/hub.py) hands it to the event loop.
"""
import secrets
import threading
import time

GRANT_MAX = 8


class Permissions:
    def __init__(self, settings, log=None):
        self.settings = settings
        self.log = log or (lambda m: None)
        self.post = lambda payload, session_id="": None      # set by the hub
        self.clients = lambda: 1                              # how many pages are open (the hub)
        self._lock = threading.Lock()
        self._pending = {}             # action_id -> [Event, approved]
        self._grants = []
        self._grant_until = 0.0

    # ── settings ──────────────────────────────────────────────────────
    def allow_writes(self):
        try:
            return bool(self.settings.get("allow_writes", False))
        except Exception:
            return False

    def set_allow_writes(self, on):
        self.settings["allow_writes"] = bool(on)
        try:
            self.settings.save()
        except Exception:
            return False
        return True

    # ── grants (the Store's Download) ─────────────────────────────────
    @staticmethod
    def _norm(path):
        p = str(path or "")
        if not p or ".." in p:
            return None
        p = p if p.startswith("/") else "/" + p
        return p if len(p) < 96 else None

    def grant(self, paths, ttl_s=120):
        """-1 on a bad request, else how many paths are approved"""
        if not isinstance(paths, list) or len(paths) > GRANT_MAX:
            return -1
        if paths and not (1 <= ttl_s <= 300):
            return -1
        norm = [self._norm(p) if isinstance(p, str) else None for p in paths]
        if any(p is None for p in norm):
            return -1
        with self._lock:
            self._grants = norm
            self._grant_until = time.monotonic() + ttl_s if norm else 0.0
        return len(norm)

    def write_granted(self, path):
        p = self._norm(path)
        with self._lock:
            return bool(p and time.monotonic() < self._grant_until and p in self._grants)

    # ── the prompt ────────────────────────────────────────────────────
    def action(self, kind, description, status, action_id="", session_id=""):
        payload = {"type": "openclaw_action", "action_type": kind, "description": description,
                   "status": status, "session_id": session_id or ""}
        if action_id:
            payload["action_id"] = action_id
        self.post(payload, session_id or "")

    def request(self, kind, description, timeout_ms=60000, session_id=""):
        """True when the owner approved (or Allow writes is on)"""
        action_id = "perm_%d_%s" % (int(time.time() * 1000), secrets.token_hex(3))
        if self.allow_writes():
            self.action(kind, description, "approved", action_id, session_id)
            return True
        ev = threading.Event()
        with self._lock:
            self._pending[action_id] = [ev, False]
        deadline = time.monotonic() + timeout_ms / 1000.0 if timeout_ms else None
        next_ad = 0.0
        try:
            while True:
                now = time.monotonic()
                if deadline is not None and now >= deadline:
                    break
                if now >= next_ad:
                    self.action(kind, description, "pending", action_id, session_id)
                    next_ad = now + 5.0
                if ev.wait(0.25):
                    break
        finally:
            with self._lock:
                ev_, approved = self._pending.pop(action_id, [ev, False])
        signalled = ev.is_set()
        self.action(kind, description, "approved" if approved else ("denied" if signalled else "timeout"),
                    action_id, session_id)
        self.log("permission %s (%s): %s" % (kind, description,
                                             "approved" if approved else "denied" if signalled else "timed out"))
        return approved

    def respond(self, action_id, approved):
        """a permission_response from a page; False if nothing was waiting for it"""
        with self._lock:
            slot = self._pending.get(str(action_id or ""))
            if not slot:
                return False
            slot[1] = bool(approved)
            slot[0].set()
            return True
