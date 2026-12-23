"""mcu_queue.py -- the order in which the web app's requests reach the sketch (mcu_link.McuLink.http).

Every request of the web app is one exchange with the sketch over the Bridge, and the sketch takes one at a time.
Three rules keep the app responsive:

  * commands first (PrioLock): a POST (a joystick move, a gait, Stop, a run's command) goes before any GET (a status
    poll) that is waiting; GETs keep their turn among themselves;
  * one poll for all (SingleFlight): a GET for a URI that is already on its way waits for that answer instead of
    asking the sketch again (several parts of the app poll /v1/policy, /v1/robot/status ... at the same time);
  * a short memory for status polls (PollCache): the app asks /v1/policy, /v1/robot/status ... every 1.5-3 s from
    a dozen places at different moments; an answer younger than a second is given again instead of asking the
    sketch, and any command (POST) forgets them all, so what a command changed shows at once. The list of moves
    (/v1/robot/moves, several KB: many Bridge messages) is kept until the sketch restarts and refreshed in the
    background; when the sketch is too busy to answer it, the last list is given;
  * Timing: how long each kind of request waited for its turn and took (GET /unoq/timing).
"""
import threading
import time

# GETs that are commands (the look stick at ~12 Hz, the body roll): a command's turn, never a kept answer
GET_COMMANDS = ("/v1/robot/look", "/v1/robot/attitude")


def is_command(method, uri):
    """a command (goes first, and makes PollCache forget) - every POST, and the GETs in GET_COMMANDS"""
    return method != "GET" or uri.split("?", 1)[0] in GET_COMMANDS


class PrioLock:
    """one holder at a time; a waiting high-priority caller goes before every waiting low-priority one"""

    def __init__(self):
        self._c = threading.Condition()
        self._busy = False
        self._high_waiting = 0

    def acquire(self, high=False):
        with self._c:
            if high:
                self._high_waiting += 1
            try:
                while self._busy or (not high and self._high_waiting > 0):
                    self._c.wait()
                self._busy = True
            finally:
                if high:
                    self._high_waiting -= 1

    def release(self):
        with self._c:
            self._busy = False
            self._c.notify_all()


class SingleFlight:
    """run(key, fn): the first caller for a key runs fn; callers that come while it runs get its result (or its
    exception) instead of running fn again"""

    def __init__(self):
        self._lock = threading.Lock()
        self._inflight = {}

    def run(self, key, fn, wait_s=30.0):
        with self._lock:
            ent = self._inflight.get(key)
            leader = ent is None
            if leader:
                ent = {"done": threading.Event(), "result": None, "error": None}
                self._inflight[key] = ent
        if not leader:
            if not ent["done"].wait(wait_s):
                raise TimeoutError("no answer for %s" % key)
            if ent["error"] is not None:
                raise ent["error"]
            return ent["result"]
        try:
            ent["result"] = fn()
            return ent["result"]
        except Exception as e:
            ent["error"] = e
            raise
        finally:
            with self._lock:
                self._inflight.pop(key, None)
            ent["done"].set()


class PollCache:
    """answers kept for a while, per URI. ttl: {path: seconds}; only those paths are kept. `keep`: paths that a
    command does not forget and that are given stale (with a refresh) rather than not at all."""

    def __init__(self, ttl, keep=(), clock=time.monotonic):
        self.ttl = dict(ttl)
        self.keep = set(keep)
        self.clock = clock
        self._lock = threading.Lock()
        self._ent = {}          # uri -> (time, value)
        self.gen = 0            # +1 at every command: an answer asked before it is not kept after it

    @staticmethod
    def path(uri):
        return uri.split("?", 1)[0]

    def wanted(self, uri):
        return self.path(uri) in self.ttl

    def get(self, uri):
        """-> (value, fresh) or None"""
        with self._lock:
            e = self._ent.get(uri)
        if e is None:
            return None
        return e[1], self.clock() - e[0] < self.ttl[self.path(uri)]

    def put(self, uri, value, gen):
        with self._lock:
            if gen == self.gen or self.path(uri) in self.keep:
                self._ent[uri] = (self.clock(), value)

    def commanded(self):
        with self._lock:
            self.gen += 1
            for uri in [u for u in self._ent if self.path(u) not in self.keep]:
                del self._ent[uri]

    def forget(self, path=None):
        with self._lock:
            for uri in [u for u in self._ent if path is None or self.path(u) == path]:
                del self._ent[uri]


class Timing:
    """per "METHOD /path": count, shared (answered from another caller's poll), cached (from PollCache), failed
    (no answer from the sketch), wait and exchange times in ms"""

    def __init__(self):
        self._lock = threading.Lock()
        self._rows = {}
        self.since = time.time()

    def add(self, key, wait_ms=0.0, take_ms=0.0, shared=False, cached=False, failed=False):
        with self._lock:
            r = self._rows.setdefault(key, {"n": 0, "shared": 0, "cached": 0, "failed": 0, "wait_ms": 0.0,
                                            "wait_max_ms": 0.0, "ms": 0.0, "max_ms": 0.0})
            if failed:
                r["failed"] += 1
                return
            r["n"] += 1
            if cached:
                r["cached"] += 1
                r["shared"] += 1
                return
            if shared:
                r["shared"] += 1
                return
            r["wait_ms"] += wait_ms
            r["wait_max_ms"] = max(r["wait_max_ms"], wait_ms)
            r["ms"] += take_ms
            r["max_ms"] = max(r["max_ms"], take_ms)

    def report(self):
        with self._lock:
            rows = []
            for k, r in self._rows.items():
                asked = r["n"] - r["shared"]
                rows.append({"request": k, "count": r["n"], "shared": r["shared"], "cached": r["cached"],
                             "failed": r["failed"],
                             "avg_ms": round(r["ms"] / asked, 1) if asked else 0.0, "max_ms": round(r["max_ms"], 1),
                             "avg_wait_ms": round(r["wait_ms"] / asked, 1) if asked else 0.0,
                             "max_wait_ms": round(r["wait_max_ms"], 1)})
        rows.sort(key=lambda r: -r["avg_ms"] * (r["count"] - r["shared"]))
        return {"since_s": round(time.time() - self.since), "requests": rows}
