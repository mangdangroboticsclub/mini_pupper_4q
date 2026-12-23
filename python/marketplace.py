"""Fixed-host marketplace gateway proxy compatible with the ESP32 routes."""
import json
import threading
import time
import urllib.error
import urllib.request

MAX_REQUEST_BYTES = 4095
MAX_RESPONSE_BYTES = 256 * 1024
MAX_ARTIFACT_BYTES = 2 * 1024 * 1024
CACHE_TTL_SECONDS = 15


class MarketplaceError(Exception):
    pass


class MarketplaceProxy:
    def __init__(self, identity, opener=None, clock=time.monotonic):
        self.identity = identity
        self.opener = opener or urllib.request.urlopen
        self.clock = clock
        self._cache = {}
        self._cache_lock = threading.Lock()
        self._inflight = threading.BoundedSemaphore(3)

    def _robot_id(self):
        identity = self.identity.ensure()
        if identity is None:
            raise MarketplaceError("no usable robot identity")
        return identity.robot_id

    def _not_enrolled(self, rest):
        """why the cloud refuses this robot's own routes (robot/...: checkout, deploy, its skills), when the robot
        has not enrolled its key with that cloud; None when it has, or the route is not the robot's"""
        if not rest.startswith("robot/"):
            return None
        activated = getattr(self.identity, "is_activated", None)
        if activated is None:
            return None
        try:
            if activated():
                return None
        except Exception:
            return None
        state = getattr(self.identity, "enrollment_state", "") or "unknown"
        if state == "disabled":
            why = 'enrollment is turned off in settings.json ("cloud": {"enroll": true} turns it on)'
        elif state == "identity_conflict":
            why = "the cloud already has a different key for this robot ID (identity conflict)"
        else:
            why = "its enrollment has not succeeded yet (%s)" % (getattr(self.identity, "error", "") or state)
        return "This robot is not registered with the MangDang cloud yet: " + why

    def _refused(self, rest, content_type, body):
        """the gateway's error, with the reason when it is that the robot is not enrolled"""
        hint = self._not_enrolled(rest)
        if hint is None:
            return 502, content_type, body
        detail = body.decode("utf-8", "replace")[:300] if isinstance(body, bytes) else str(body)[:300]
        return 502, "application/json", json.dumps({"error": hint, "gateway": detail}).encode("utf-8")

    def _target(self, rest, query, method):
        if not rest or "\\" in rest or any(ord(c) < 32 for c in rest + query):
            raise MarketplaceError("unknown marketplace path")
        segments = rest.split("/")
        if any(segment in ("", ".", "..") for segment in segments):
            raise MarketplaceError("unknown marketplace path")
        if rest == "skills" or rest.startswith("skills/"):
            target = "/v1/" + rest
        elif rest == "orders" or rest.startswith("orders/"):
            target = "/v1/" + rest
        elif rest == "storefront" or rest.startswith("storefront/"):
            target = "/v1/" + rest
        elif rest.startswith("robot/") and len(rest) > 6:
            target = "/v1/robots/" + self._robot_id() + "/" + rest[6:]
        else:
            raise MarketplaceError("unknown marketplace path")
        if len(query) > 2048 or "#" in query:
            raise MarketplaceError("invalid marketplace query")
        if query:
            target += "?" + query
        artifact = segments[-1] == "artifact"
        if artifact and method == "GET" and "robot_uuid=" not in query:
            target += ("&" if query else "?") + "robot_uuid=" + self._robot_id()
        return target, artifact

    def _cached(self, target):
        with self._cache_lock:
            entry = self._cache.get(target)
            if entry is None:
                return None
            expires, body, content_type = entry
            if expires <= self.clock():
                self._cache.pop(target, None)
                return None
            return body, content_type

    def _cache_put(self, target, body, content_type):
        with self._cache_lock:
            self._cache.pop(target, None)
            while len(self._cache) >= 4:
                self._cache.pop(next(iter(self._cache)))
            self._cache[target] = (self.clock() + CACHE_TTL_SECONDS, body, content_type)

    def _cache_clear(self):
        with self._cache_lock:
            self._cache.clear()

    def request(self, method, rest, query="", body=b""):
        try:
            target, artifact = self._target(rest, query, method)
        except MarketplaceError as exc:
            return 404, "text/plain", str(exc).encode("utf-8")
        if len(body) > MAX_REQUEST_BYTES:
            return 413, "text/plain", b"marketplace request too large"
        cacheable = method == "GET" and not artifact and not target.startswith("/v1/orders")
        if cacheable:
            cached = self._cached(target)
            if cached is not None:
                return 200, cached[1], cached[0]
        elif method != "GET":
            self._cache_clear()
        if not self._inflight.acquire(timeout=8):
            return 503, "text/plain", b"marketplace proxy busy"
        try:
            accept = "application/octet-stream, application/json" if artifact else "application/json"
            request = urllib.request.Request(
                self.identity.cloud_url + target,
                data=body if method in ("POST", "PATCH", "PUT") else None,
                headers={"Accept": accept, "Content-Type": "application/json"},
                method=method,
            )
            timeout = 180 if "/deploy" in target else 30
            try:
                with self.opener(request, timeout=timeout) as response:
                    status = response.status
                    content_type = response.headers.get("Content-Type", "application/json")
                    limit = MAX_ARTIFACT_BYTES if artifact else MAX_RESPONSE_BYTES
                    response_body = response.read(limit + 1)
                    if len(response_body) > limit:
                        return 502, "text/plain", b"gateway response too large"
            except urllib.error.HTTPError as exc:
                error_body = exc.read(4096)
                return self._refused(rest, "application/json", error_body or b'{"error":"gateway refused request"}')
            except (OSError, TimeoutError, urllib.error.URLError):
                return 502, "text/plain", b"gateway unreachable"
            if not 200 <= status < 300:
                return self._refused(rest, content_type, response_body)
            if cacheable and response_body and "json" in content_type.lower():
                self._cache_put(target, response_body, content_type)
            return status, content_type, response_body
        finally:
            self._inflight.release()
