"""the web app's speed (python/mcu_queue.py, web_speed.py) and the Skills tab's backflip test (backflip_test.py)"""
import gzip
import json
import os
import threading
import time

import pytest

from conftest import PY


# ── mcu_queue ───────────────────────────────────────────────────────────
def test_commands_go_before_polls():
    from mcu_queue import PrioLock
    lk, order = PrioLock(), []
    lk.acquire()                                   # a request is with the sketch
    ts = [threading.Thread(target=lambda n=n, hi=hi: (lk.acquire(hi), order.append(n), time.sleep(0.01),
                                                      lk.release()))
          for n, hi in (("poll1", False), ("poll2", False), ("joy", True))]
    for t in ts:
        t.start()
        time.sleep(0.03)                           # the polls were waiting first
    lk.release()
    for t in ts:
        t.join(2)
    assert order[0] == "joy" and sorted(order[1:]) == ["poll1", "poll2"], order


def test_one_poll_for_all():
    from mcu_queue import SingleFlight
    sf, calls, out = SingleFlight(), [], []

    def ask():
        calls.append(1)
        time.sleep(0.1)
        return "status"
    ts = [threading.Thread(target=lambda: out.append(sf.run("GET /v1/policy", ask))) for _ in range(5)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(2)
    assert len(calls) == 1 and out == ["status"] * 5
    with pytest.raises(RuntimeError):              # a failure reaches every caller
        sf.run("k", lambda: (_ for _ in ()).throw(RuntimeError("sketch not answering")))
    assert sf.run("k", lambda: "again") == "again"


def test_timing_report():
    from mcu_queue import Timing
    t = Timing()
    t.add("GET /v1/policy", 5, 40)
    t.add("GET /v1/policy", shared=True)
    t.add("POST /v1/robot/joy", 1, 8)
    r = t.report()["requests"]
    assert r[0]["request"] == "GET /v1/policy" and r[0]["count"] == 2 and r[0]["shared"] == 1 and r[0]["avg_ms"] == 40


# ── web_speed ───────────────────────────────────────────────────────────
def test_files_compressed_and_revalidated(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from web_speed import install
    (tmp_path / "m.js").write_text("console.log('hi');" * 2000)
    (tmp_path / "sw.js").write_text("self.x=1")
    (tmp_path / "index.html").write_text("<h1>svelte</h1>")
    app = FastAPI()

    @app.get("/v1/ping")
    def ping():
        return {"ok": True}

    @app.get("/sw.js")
    def sw():
        return {"from": "app"}
    install(app, str(tmp_path))
    c = TestClient(app)
    r = c.get("/m.js", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200 and r.headers["content-encoding"] == "gzip" and r.headers["etag"]
    assert int(r.headers["content-length"]) < 2000 and r.text.startswith("console.log")   # (the client unzips)
    r2 = c.get("/m.js", headers={"If-None-Match": r.headers["etag"]})
    assert r2.status_code == 304 and r2.content == b""
    raw = c.get("/m.js", headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in raw.headers and len(raw.content) == 36000
    assert c.get("/v1/ping").json() == {"ok": True}                       # the API: untouched
    assert c.get("/sw.js").json() == {"from": "app"}                      # the service worker: the app's
    idx = c.get("/", headers={"Accept-Encoding": "gzip"})
    assert idx.status_code == 200 and idx.text == "<h1>svelte</h1>" and idx.headers["etag"]
    assert c.get("/index.html", headers={"If-None-Match": idx.headers["etag"]}).status_code == 304
    assert c.get("/../etc/passwd").status_code == 404
    (tmp_path / "m.js").write_text("changed")
    time.sleep(0.01)
    os.utime(tmp_path / "m.js", None)
    r3 = c.get("/m.js", headers={"If-None-Match": r.headers["etag"]})
    assert r3.status_code == 200 and r3.text == "changed"                 # a new file: no stale 304


# ── backflip_test ───────────────────────────────────────────────────────
class FakeRobot:
    """the sketch's gait / status / battery and the IMU; the flips in `fall_on` do not land, and the robot lies
    there until `stood_up()`"""

    def __init__(self, fall_on=(), refuse_on=None):
        self.flips = 0
        self.until = 0.0
        self.fall_on = fall_on
        self.refuse_on = refuse_on
        self.down = False

    def http(self, method, uri, body=""):
        if method == "POST" and uri == "/v1/robot/gait":
            assert body == '{"mode":"backflip"}', body          # as the sketch's json_get_str() reads it
            if self.refuse_on and self.flips + 1 == self.refuse_on:
                return 409, "application/json", json.dumps({"ok": False, "error": "battery too low"})
            self.flips += 1
            self.until = time.time() + 0.4
            if self.flips in self.fall_on:
                self.down = True
                self.fell_at = time.time()
            return 200, "application/json", '{"ok":true}'
        if uri == "/v1/robot/status":
            return 200, "application/json", json.dumps({"mode": "backflip2" if time.time() < self.until else "stand"})
        if uri == "/v1/robot/battery":
            return 200, "application/json", '{"valid":true,"volts":12.04}'
        raise AssertionError(uri)

    def imu(self):
        return {"acc": [0.0, -0.98, -0.2] if self.down else [0.02, -0.03, -0.99]}


def run_test(robot, monkeypatch, stop_after=None, stand_after=0.3):
    import backflip_test as bt
    monkeypatch.setattr(bt, "SETTLE_S", 0.05)
    monkeypatch.setattr(bt, "MIN_PAUSE_S", 0.05)
    monkeypatch.setattr(bt, "UPRIGHT_HOLD_S", 0.3)
    monkeypatch.setattr(bt, "AFTER_STANDUP_S", 0.05)
    seen = set()
    t = bt.BackflipTest(robot, print)
    st, j = t.start(0.05)
    assert st == 200 and j["running"], j
    t0 = time.time()
    while t.status()["running"] and time.time() - t0 < 20:
        s = t.status()
        seen.add(s["phase"])
        if stop_after and s["attempts"] >= stop_after and s["phase"] in ("pause", "resume"):
            t.stop()
        if s["phase"] == "fallen" and robot.down and time.time() - robot.fell_at > stand_after:
            robot.down = False                                            # someone stands it up
        time.sleep(0.05)
    s = t.status()
    s["seen"] = seen
    return s


def test_backflip_counts_falls_and_goes_on(monkeypatch):
    robot = FakeRobot(fall_on=(4, 5, 9))
    s = run_test(robot, monkeypatch, stop_after=11)
    assert not s["running"] and s["phase"] == "done", s
    assert s["attempts"] == 11 and s["results"] == "LLLFFLLLFLL", s["results"]
    assert s["landed"] == 8 and s["fell"] == 3 and s["best_streak"] == 3 and s["streak"] == 2
    assert {"fallen", "resume", "pause"} <= s["seen"]
    assert s["message"] == "stopped: 8 landed, 3 fell, best 3 in a row"
    assert s["volts"] == 12.04


def test_backflip_waits_while_it_lies(monkeypatch):
    """no flip while the robot lies there, however long; Stop ends the wait"""
    import backflip_test as bt
    robot = FakeRobot(fall_on=(2,))
    monkeypatch.setattr(bt, "SETTLE_S", 0.05)
    monkeypatch.setattr(bt, "MIN_PAUSE_S", 0.05)
    t = bt.BackflipTest(robot, print)
    t.start(0.05)
    t0 = time.time()
    while t.status()["phase"] != "fallen" and time.time() - t0 < 10:
        time.sleep(0.05)
    time.sleep(1.0)
    s = t.status()
    assert s["running"] and s["phase"] == "fallen" and robot.flips == 2 and s["fell"] == 1
    assert s["message"].startswith("fell on flip 2 (")
    t.stop()
    t.thread.join(3)
    s = t.status()
    assert not s["running"] and s["phase"] == "done" and robot.flips == 2


def test_backflip_stop_and_refusal(monkeypatch):
    s = run_test(FakeRobot(), monkeypatch, stop_after=2)
    assert s["phase"] == "done" and s["landed"] == 2 and s["message"].startswith("stopped: 2 landed")
    s = run_test(FakeRobot(refuse_on=2), monkeypatch)
    assert s["landed"] == 1 and "refused flip 2: battery too low" in s["message"]
    import backflip_test as bt
    down = FakeRobot()
    down.down = True
    st, j = bt.BackflipTest(down, print).start(5)                         # lying: it does not start
    assert st == 409 and "stand the robot up first" in j["error"]


def test_routes(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import backflip_test as bt
    monkeypatch.setattr(bt, "SETTLE_S", 0.05)
    app = FastAPI()
    test = bt.register(app, FakeRobot(), print)
    c = TestClient(app)
    assert c.get("/v1/test/backflip").json()["phase"] == "idle"
    r = c.post("/v1/test/backflip", json={"action": "start", "pause": 2})
    assert r.status_code == 200 and r.json()["running"]
    assert c.post("/v1/test/backflip", json={"action": "start"}).status_code == 409
    assert c.post("/v1/test/backflip", json={"action": "stop"}).status_code == 200
    test.thread.join(10)
    assert c.get("/v1/test/backflip").json()["running"] is False
    assert c.post("/v1/test/backflip", json={"action": "x"}).status_code == 400
    assert c.get("/v1/ui/skills.js").status_code == 404   # UI lives in the bundled Svelte app, not a Python route


# ── PollCache, the command lane, mcu_link.http (stable presses) ─────────
def test_poll_cache_rules():
    from mcu_queue import PollCache, is_command
    now = [100.0]
    c = PollCache({"/v1/policy": 0.8, "/v1/robot/moves": 30.0}, keep=("/v1/robot/moves",), clock=lambda: now[0])
    assert not c.wanted("/v1/robot/look?yaw=3") and c.wanted("/v1/policy")
    c.put("/v1/policy", "P1", c.gen)
    c.put("/v1/robot/moves", "M1", c.gen)
    assert c.get("/v1/policy") == ("P1", True)
    now[0] += 1.0
    assert c.get("/v1/policy") == ("P1", False)                       # old: asked again
    gen = c.gen
    c.commanded()                                                     # a command: the polls are forgotten ...
    assert c.get("/v1/policy") is None and c.get("/v1/robot/moves") == ("M1", True)   # ... the moves are not
    c.put("/v1/policy", "asked before the command", gen)
    assert c.get("/v1/policy") is None                                # an answer older than the command: not kept
    assert is_command("POST", "/v1/robot/gait") and is_command("GET", "/v1/robot/look?yaw=1&pitch=0")
    assert is_command("GET", "/v1/robot/attitude?roll=15") and not is_command("GET", "/v1/robot/status")


class FakeSketch:
    """mp_http / mp_http_more of the sketch: a reply over 200 characters comes in parts, as on the board"""

    def __init__(self):
        self.asked = []
        self.fail = set()          # paths that time out
        self.slow = {}             # path -> seconds
        self.gate = None           # GETs wait on this event when set

    def call(self, name, *a, timeout=0):
        if name == "mp_http":
            method, uri = a[0], a[1]
            path = uri.split("?")[0]
            self.asked.append((method, path))
            if path in self.fail:
                raise TimeoutError("Request 'mp_http' timed out")
            if method == "GET" and self.gate is not None:
                self.gate.wait(10)
            time.sleep(self.slow.get(path, 0.002))
            body = json.dumps({"path": path, "n": len(self.asked), "pad": "x" * (600 if "moves" in path else 10)})
            self.body = body
            if len(body) > 200:
                return "200|application/json|%d|" % len(body)
            return "200|application/json|%d|%s" % (len(body), body)
        if name == "mp_http_more":
            return self.body.encode()[a[0]:a[0] + 200]
        raise AssertionError(name)


def make_link(monkeypatch, sketch):
    import mcu_link
    from mcu_queue import PollCache, PrioLock, SingleFlight, Timing

    class B:
        call = staticmethod(sketch.call)
    monkeypatch.setattr(mcu_link, "Bridge", B)
    L = mcu_link.McuLink.__new__(mcu_link.McuLink)
    L.http_lock, L.http_flight, L.http_timing = PrioLock(), SingleFlight(), Timing()
    L.http_cache = PollCache(mcu_link.POLL_TTL, mcu_link.POLL_KEEP)
    L._refreshing = set()
    L.log = print
    return L


def test_status_polls_answered_from_memory_until_a_command(monkeypatch):
    sk = FakeSketch()
    L = make_link(monkeypatch, sk)
    for _ in range(5):                                                # five parts of the app ask within 0.8 s
        assert L.http("GET", "/v1/policy")[0] == 200
    assert sk.asked.count(("GET", "/v1/policy")) == 1
    L.http("POST", "/v1/robot/gait", '{"mode":"cower"}')             # a command: the next poll is fresh
    L.http("GET", "/v1/policy")
    assert sk.asked.count(("GET", "/v1/policy")) == 2
    L.http("GET", "/v1/robot/look?yaw=10&pitch=0")                    # the look stick counts as a command
    L.http("GET", "/v1/policy")
    assert sk.asked.count(("GET", "/v1/policy")) == 3
    rows = {r["request"]: r for r in L.timing()["requests"]}
    assert rows["GET /v1/policy"]["cached"] == 4


def test_moves_list_kept_and_given_when_the_sketch_is_busy(monkeypatch):
    sk = FakeSketch()
    L = make_link(monkeypatch, sk)
    L.warm()                                                          # after the sketch started
    first = L.http("GET", "/v1/robot/moves")
    assert json.loads(first[2])["path"] == "/v1/robot/moves" and len(first[2]) > 600   # reassembled from parts
    for _ in range(3):
        L.http("POST", "/v1/robot/joy", "{}")                         # commands do not forget the moves
        assert L.http("GET", "/v1/robot/moves") == first
    assert sk.asked.count(("GET", "/v1/robot/moves")) == 1
    L.http_cache.forget("/v1/robot/moves")
    sk.fail.add("/v1/robot/moves")                                    # busy sketch and nothing kept: an error
    with pytest.raises(TimeoutError):
        L.http("GET", "/v1/robot/moves")
    sk.fail.clear()
    good = L.http("GET", "/v1/robot/moves")
    import mcu_link
    monkeypatch.setitem(mcu_link.POLL_TTL, "/v1/robot/moves", 0.0)    # now stale: given at once, refreshed behind
    L.http_cache.ttl["/v1/robot/moves"] = 0.0
    sk.fail.add("/v1/robot/moves")
    assert L.http("GET", "/v1/robot/moves") == good                   # the sketch fails: the last list
    time.sleep(0.2)
    rows = {r["request"]: r for r in L.timing()["requests"]}
    assert rows["GET /v1/robot/moves"]["failed"] >= 1


def test_a_command_gets_through_while_polls_wait(monkeypatch, tmp_path):
    """twenty polls stuck on a busy sketch; a trick pressed now still goes out before them (lanes + PrioLock).
    One event loop for all, as on the board (a TestClient call has a loop, and so a thread pool, of its own)."""
    from fastapi import FastAPI
    import esp_api
    from conftest import IdentMgr, Settings
    from claw.hub import ChatHub
    sk = FakeSketch()
    L = make_link(monkeypatch, sk)
    L.log_path = lambda p: "/nonexistent"
    app = FastAPI()
    idm = IdentMgr(None)
    esp_api.register(app, L, Settings(), print, identity=idm, cloud_chat=ChatHub(idm, enabled=False, log=print))
    sk.gate = threading.Event()                                       # every GET hangs in the sketch for now
    import asyncio
    import httpx
    done = {}

    async def scenario():
        tr = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=tr, base_url="http://robot") as c:
            polls = [asyncio.create_task(c.get("/v1/robot/battery?x=%d" % i)) for i in range(20)]
            await asyncio.sleep(0.5)
            t0 = time.time()
            press = asyncio.create_task(c.post("/v1/robot/gait", json={"mode": "cower"}))
            await asyncio.sleep(0.3)
            sk.gate.set()                                             # the hung GET comes back
            r = await press
            done["ms"] = (time.time() - t0) * 1000
            done["status"] = r.status_code
            await asyncio.gather(*polls)
    asyncio.run(scenario())
    assert done.get("status") == 200, done
    gaits = [i for i, a in enumerate(sk.asked) if a == ("POST", "/v1/robot/gait")]
    gets = [i for i, a in enumerate(sk.asked) if a[0] == "GET"]
    assert len(gaits) == 1 and gaits[0] <= 1, sk.asked[:4]            # right after the one GET that was on its way
    assert len(gets) == 20


# ── localname publisher and port 80 helper (mpx-localname.service / mpx-port80.service) ──
def _load_localname_mod():
    import importlib.util
    path = os.path.join(os.path.dirname(__file__), "..", "..", "tools", "mpx_localname.py")
    spec = importlib.util.spec_from_file_location("mpx_localname", path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_localname_publisher_spawns_once_and_only_on_change():
    m = _load_localname_mod()
    assert m.board_ip("172.18.0.1 192.168.1.50 127.0.0.1") == "192.168.1.50"
    assert m.board_ip("172.31.0.2 fe80::1 192.168.2.10") == "192.168.2.10"
    assert m.board_ip("") == ""

    class FakeChild:
        def __init__(self):
            self.alive = True
            self.terminated = 0
        def poll(self):
            return None if self.alive else 0
        def terminate(self):
            self.terminated += 1
            self.alive = False
        def wait(self, timeout=None):
            return 0
        def kill(self):
            self.alive = False

    children = []
    def spawn(stem, ip):
        c = FakeChild()
        c.stem, c.ip = stem, ip
        children.append(c)
        return c

    pub = m.Publisher(spawn=spawn)
    assert pub.ensure("mp4-f566e7", "192.168.1.112") is True
    for _ in range(20):
        assert pub.ensure("mp4-f566e7", "192.168.1.112") is False   # loop ticks: never respawns
    assert len(children) == 1 and children[0].terminated == 0

    assert pub.ensure("mp4-f566e7", "192.168.1.120") is True        # IP changed: exactly one new child
    assert len(children) == 2 and children[0].terminated == 1
    assert children[1].ip == "192.168.1.120"
    pub.close()
    assert children[1].terminated == 1 and pub.proc is None


def test_mpx_port80_tcp_forwarder_relays_bytes(tmp_path):
    import socket
    import subprocess
    import sys
    import threading
    import time

    def free_port():
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        return port

    target_port = free_port()
    listen_port = free_port()
    backend = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    backend.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    backend.bind(("127.0.0.1", target_port))
    backend.listen(8)
    stop = threading.Event()

    def serve_backend():
        backend.settimeout(0.5)
        while not stop.is_set():
            try:
                conn, _ = backend.accept()
            except socket.timeout:
                continue
            try:
                data = conn.recv(4096)
                conn.sendall(b"REPLY:" + data)
            finally:
                conn.close()

    th = threading.Thread(target=serve_backend, daemon=True)
    th.start()

    script = os.path.join(os.path.dirname(__file__), "..", "..", "tools", "mpx_port80.py")
    proc = subprocess.Popen([sys.executable, script, "--listen-port", str(listen_port), "--target-port", str(target_port)])
    try:
        deadline = time.time() + 10
        for i in range(3):
            while True:
                try:
                    c = socket.create_connection(("127.0.0.1", listen_port), timeout=2)
                    break
                except OSError:
                    if time.time() > deadline:
                        raise
                    time.sleep(0.05)
            payload = ("ping-%d" % i).encode() * 200
            c.sendall(payload)
            got = b""
            while len(got) < len(payload) + 6:
                chunk = c.recv(4096)
                if not chunk:
                    break
                got += chunk
            c.close()
            assert got == b"REPLY:" + payload
    finally:
        proc.terminate()
        proc.wait(timeout=5)
        stop.set()
        backend.close()
