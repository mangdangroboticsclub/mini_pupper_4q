"""the Qwiic connector and its Modulinos (LED Matrix, Buzzer, Distance): python/qwiic.py against the real sketch/qwiic.cpp and a simulated module"""
import ctypes
import json
import os
import subprocess
import sys
import time

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(HERE, "..", "..", "python")
SK = os.path.join(HERE, "..", "..", "sketch")
BUILD = os.path.join(HERE, "build")
sys.path.insert(0, PY)
sys.path.insert(0, os.path.join(BUILD, "stub"))

import qwiic as Q  # noqa: E402


@pytest.fixture(scope="module")
def lib():
    os.makedirs(BUILD, exist_ok=True)
    so = os.path.join(BUILD, "libqwiic.so")
    subprocess.check_call(["g++", "-std=gnu++17", "-Wall", "-Wextra", "-Werror", "-O1", "-fPIC", "-shared",
                           "-I" + os.path.join(HERE, "qwiic_host"), "-I" + SK, "-o", so,
                           os.path.join(HERE, "qwiic_host", "host.cpp"), os.path.join(SK, "qwiic.cpp"), "-lpthread"])
    L = ctypes.CDLL(so)
    for f in (L.mpx_qwiic_put, L.mpx_qwiic_show, L.mpx_qwiic_tune, L.mpx_qwiic_guard):
        f.restype = ctypes.c_bool
    L.mpx_wall_vx.restype = ctypes.c_float
    L.mpx_wall_vx.argtypes = [ctypes.c_float]
    return L


class Settings(dict):
    saves = 0

    def save(self):
        self.saves += 1


class Bridge:
    """sketch.ino's functions; refuses what the real Bridge could not carry"""
    calls, old = [], False
    lib = None

    @classmethod
    def call(cls, name, *a, timeout=0):
        cls.calls.append(name)
        if cls.old:
            raise RuntimeError("method %s not available" % name)
        if name == "mp_qw_put":
            assert len(a[1]) <= 180, "over a Bridge message"
            return cls.lib.mpx_qwiic_put(a[0], bytes(a[1]), len(a[1]))
        if name == "mp_qw_show":
            return cls.lib.mpx_qwiic_show(a[0], a[1], a[2], ctypes.c_bool(a[3]), ctypes.c_bool(a[4]))
        if name == "mp_qw_state":
            b = ctypes.create_string_buffer(212)
            cls.lib.mpx_qwiic_state(ctypes.c_bool(a[0]), b, 212)
            assert len(b.value) < 211
            return b.value.decode()
        if name == "mp_qw_tune":
            assert len(a[0]) <= 180, "over a Bridge message"
            return cls.lib.mpx_qwiic_tune(bytes(a[0]), len(a[0]))
        if name == "mp_qw_guard":
            return cls.lib.mpx_qwiic_guard(ctypes.c_bool(a[0]), a[1], ctypes.c_bool(a[2]))
        raise AssertionError(name)


@pytest.fixture
def q(lib, monkeypatch):
    Bridge.lib, Bridge.calls, Bridge.old = lib, [], False
    monkeypatch.setattr(Q, "Bridge", Bridge)
    return Q.Qwiic(Settings(), print)


def leds(lib):
    b = (ctypes.c_uint8 * 12)()
    lib.sim_leds(b)
    return ["".join("#" if b[x] >> y & 1 else "." for x in range(12)) for y in range(8)]


def until(fn, t=6.0):
    end = time.time() + t
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.005)
    return False


def test_font_and_icons_are_whole():
    assert len(Q.FONT) == 95 * 5
    for k, (name, ms, pics) in Q.ICONS.items():
        assert all(len(p) == 8 and all(len(r) == 12 for r in p) for p in pics), k
        assert len(pics) * 12 <= Q.MAX_COLS, k
    assert max(len(Q.make_strip({"text": c * Q.MAX_TEXT})[0]) for c in "WMm@#") <= Q.MAX_COLS


def test_untouched_until_used(lib, q):
    q.at_sketch_start()                                   # nothing saved: the MCU task is not even started
    assert Bridge.calls == [] and lib.sim_get(2) == 0


def test_nothing_plugged_in(lib, q):
    s = q.state()
    assert s["ok"] and not s["matrix"] and s["devices"] == [] and "nothing found" in s["message"]
    assert lib.sim_get(2) == 1 and lib.sim_get(3) == 100000


def test_plugged_in_while_running_then_shown(lib, q):
    st, j = q.show({"icon": "heart"})                     # chosen before the module is there
    assert st == 200 and q.settings["qwiic"]["show"] == {"icon": "heart"} and q.settings.saves == 1
    lib.sim_grey(1)                                       # a module left in grey mode by another sketch
    lib.sim_plug(0x39, 1)
    lib.sim_plug(0x6A, 1)
    small, big = Q.ICONS["heart"][2]
    assert until(lambda: leds(lib) == small) and until(lambda: leds(lib) == big) and until(lambda: leds(lib) == small)
    s = q.state(scan=True)
    assert s["matrix"] and [d["name"] for d in s["devices"]] == ["Modulino LED Matrix", "Modulino Movement"]
    assert lib.sim_get(1) == 0                            # every write was a whole frame, after the mode


def test_text_scrolls_through_and_comes_round(lib, q):
    assert q.show({"text": "HI 4Q!", "speed": "fast"})[0] == 200
    cols = Q.make_strip({"text": "HI 4Q!"})[0]
    n = len(cols)
    want = [[("".join("#" if cols[(p + x) % n] >> y & 1 else "." for x in range(12))) for y in range(8)] for p in range(n)]
    seen = []
    end = time.time() + n * 0.045 * 1.6
    while time.time() < end:
        f = leds(lib)
        if not seen or f != seen[-1]:
            seen.append(f)
        time.sleep(0.004)
    pos = [want.index(f) for f in seen if f in want]
    assert len(pos) == len(seen) or all(f in want for f in seen[1:])   # the first may still be the old picture
    assert n - 1 in pos and pos.count(20) >= 1 and 0 in pos
    assert all(0 < (b - a) % n <= 2 or want[a] == want[b] for a, b in zip(pos, pos[1:])), pos


def test_short_text_stands_still_and_flip(lib, q):
    assert q.show({"text": "Hi"})[0] == 200
    still = [r for r in leds(lib)]
    cols = Q.make_strip({"text": "Hi"})[0]
    want = ["".join("#" if c >> y & 1 else "." for c in cols) for y in range(8)]
    assert until(lambda: leds(lib) == want), still
    assert q.show({"flip": True})[0] == 200               # alone: the same text, turned round
    assert until(lambda: leds(lib) == [r[::-1] for r in want[::-1]])
    assert q.settings["qwiic"] == {"show": {"text": "Hi"}, "flip": True}
    q.show({"flip": False})


def test_drawing_and_off(lib, q):
    px = ["#..........#"] + ["............"] * 6 + [".#........##"]
    assert q.show({"pixels": px})[0] == 200
    assert until(lambda: leds(lib) == px)
    assert q.show({"off": True})[0] == 200
    assert until(lambda: leds(lib) == ["............"] * 8)


def test_unplugged_and_back(lib, q):
    px = ["############"] + ["............"] * 7
    q.show({"pixels": px})
    assert until(lambda: leds(lib) == px)
    lib.sim_plug(0x39, 0)
    assert until(lambda: not q._ask()["matrix"], 4)
    assert q.state()["matrix"] is False
    lib.sim_plug(0x39, 1)
    assert until(lambda: leds(lib) == px, 4)              # the picture comes back by itself
    assert lib.sim_get(1) == 0


def test_bus_held_down_does_not_block_linux(lib, q):
    lib.sim_stuck(1)
    t0 = time.time()
    s = q.state(scan=True)
    assert s["bus"] == "stuck" and "held down" in s["message"] and time.time() - t0 < 3.5
    t0 = time.time()
    q._ask()
    assert time.time() - t0 < 0.05                        # the Bridge's thread never waits for the bus
    lib.sim_stuck(0)
    assert until(lambda: q.state(scan=True)["bus"] == "ok", 5)


def test_after_a_restart_the_picture_is_sent_again(lib, q):
    q.show({"icon": "check"})
    q2 = Q.Qwiic(q.settings, print)
    q.show({"off": True})
    q2.settings["qwiic"] = {"show": {"icon": "check"}, "flip": False}
    q2.at_sketch_start()
    assert until(lambda: leds(lib) == Q.ICONS["check"][2][0])


def test_refusals(q):
    for body, say in (({"text": "\u4f60\u597d"}, "letters"), ({"text": " "}, "type"), ({"text": "x" * 81}, "80"),
                      ({"icon": "dog"}, "heart"), ({"pixels": ["#"]}, "8 rows"), ({"text": "a", "speed": "x"}, "slow"),
                      ({}, "say what"), ([], "object")):
        st, j = q.show(body)
        assert st == 400 and say in j["error"], (body, j)
    assert Q.plain("Caf\u00e9 \u2014 \u201cok\u201d") == 'Cafe - "ok"'
    assert "mp_qw_put" not in Bridge.calls and "qwiic" not in q.settings


def test_an_rl_run_keeps_the_bridge(lib, q):
    q.busy = lambda: True
    assert q.show({"icon": "heart"})[0] == 409
    assert "RL" in q.state()["message"] and Bridge.calls == []


def test_older_sketch_says_so(q):
    Bridge.old = True
    s = q.state()
    assert not s["ok"] and "compile and upload" in s["message"]
    st, j = q.show({"icon": "heart"})
    assert st == 503 and "compile and upload" in j["error"] and "qwiic" not in q.settings


def test_routes(lib, q, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    class Link:
        on_ready = []
    app = FastAPI()
    Q.register(app, Link, Settings(), print)
    c = TestClient(app)
    j = c.get("/v1/qwiic?scan=1").json()
    assert j["ok"] and j["matrix"] and len(j["icons"]) == 8 and len(j["icons"][0]["pixels"]) == 8
    assert c.post("/v1/qwiic/matrix", json={"icon": "bolt"}).json()["show"] == {"icon": "bolt"}
    assert c.post("/v1/qwiic/matrix", content=b"nonsense").status_code == 400
    assert "icons" not in c.get("/v1/qwiic?live=1").json() and [t["id"] for t in j["tunes"]][:2] == ["beep", "hello"]
    assert c.post("/v1/qwiic/buzzer", json={"tune": "beep"}).status_code == 200
    assert c.post("/v1/qwiic/settings", json={"stop_cm": 50}).json()["stop_cm"] == 50
    assert c.get("/v1/ui/qwiic.js").status_code == 404 and len(Link.on_ready) == 1   # UI is in the bundled web app
    assert json.dumps(j)


# ── the Buzzer ──────────────────────────────────────────────────────────
def notes(lib):
    b = (ctypes.c_int * 300)()
    n = lib.sim_notes(b, 100)
    return [tuple(b[3 * i:3 * i + 3]) for i in range(n)]


def test_buzzer_plays_in_time(lib, q):
    lib.sim_plug(0x1E, 1)
    assert until(lambda: q._ask()["buzz"], 4) and q.state()["buzzer"]
    notes(lib)
    assert q.buzz({"tune": "happy"})[0] == 200
    time.sleep(0.7)
    got = [n for n in notes(lib) if n[1]]
    assert [(hz, ms) for _, hz, ms in got] == Q.TUNES["happy"][1]
    for (t0, _, ms), (t1, _, _) in zip(got, got[1:]):
        assert ms <= t1 - t0 <= ms + 45                    # the next note when this one ends
    assert q.buzz({"notes": [[440, 100], [0, 200], [880, 50]]})[0] == 200
    time.sleep(0.5)
    got = [n for n in notes(lib) if n[1]]
    assert [n[1] for n in got] == [440, 880] and 290 <= got[1][0] - got[0][0] <= 350     # the rest is silent


def test_buzzer_stop_and_refusals(lib, q):
    q.buzz({"tune": "alarm"})
    time.sleep(0.2)
    assert q.buzz({"stop": True})[0] == 200
    time.sleep(0.1)
    notes(lib)
    time.sleep(0.4)
    assert notes(lib) == []
    for body in ({}, {"tune": "x"}, {"notes": []}, {"notes": [[440, 100]] * 41}, {"notes": [[20, 100]]}, {"notes": [[440]]},
                 {"notes": [[440, 9999]]}, {"notes": "abc"}, None):
        assert q.buzz(body)[0] == 400, body
    assert all(len(t) <= Q.MAX_NOTES for _, t in Q.TUNES.values())
    assert lib.sim_get(1) == 0


def test_robot_sounds_only_when_wanted(lib, q):
    q._ask()
    notes(lib)
    q.sound("happy")
    time.sleep(0.15)
    assert len(notes(lib)) >= 1
    q.buzz({"stop": True})
    q.configure({"sounds": False})
    time.sleep(0.05)
    notes(lib)
    q.sound("happy")
    time.sleep(0.15)
    assert notes(lib) == []
    q.configure({"sounds": True})


# ── the Distance and "Stop before walls" ────────────────────────────────
def near(lib, mm, status=9):
    lib.sim_tof(mm, status)
    time.sleep(0.4)


def wall(lib, vx):
    return lib.mpx_wall_vx(vx)


def test_distance_reads(lib, q):
    lib.sim_tof(456, 9)
    lib.sim_plug(0x29, 1)
    assert until(lambda: q._ask()["tof"], 5)
    assert until(lambda: (q.state()["distance"] or {}).get("mm") == 456, 3)
    # what ST's SetRangeTiming(33, 0) writes for this oscillator, by its own arithmetic
    osc, us = 0xC000, (33 * 1000 - 2500) << 12
    macro = ((2304 * (0x40000000 // osc)) & 0xFFFFFFFF) >> 6
    for reg, mul in ((0x5E, 16), (0x61, 12)):
        d = (macro * mul) >> 6
        ls, ms = (us + (d >> 1)) // d - 1, 0
        while ls & 0xFFFFFF00:
            ls, ms = ls >> 1, ms + 1
        assert (lib.sim_tof_reg(reg), lib.sim_tof_reg(reg + 1)) == (ms, ls & 0xFF)
    assert lib.sim_tof_reg(0x2D) == 0x12 and lib.sim_tof_reg(0x81) == 0x9B
    near(lib, 700, 5)                                      # out of range / too weak: nothing there
    time.sleep(0.5)
    s = q.state()
    assert s["distance"] == {"mm": None} and [d["name"] for d in s["devices"]].count("Modulino Distance") == 1
    assert lib.sim_get(1) == 0


def test_wall_off_changes_nothing(lib, q):
    near(lib, 50)
    for v in (0.0, 123.456, 600.00006, -80.0):
        assert wall(lib, v) == ctypes.c_float(v).value


def test_wall_holds_forward_only(lib, q):
    near(lib, 900)
    assert q.configure({"guard": True, "stop_cm": 30})[0] == 200
    assert wall(lib, 200.0) == 200.0
    near(lib, 250)
    assert wall(lib, 200.0) == 0.0 and wall(lib, 20.0) == 0.0
    assert wall(lib, -150.0) == -150.0 and wall(lib, 0.0) == 0.0          # backing out works
    near(lib, 900)
    assert wall(lib, 200.0) == 200.0


def test_wall_stops_earlier_when_fast(lib, q):
    near(lib, 450)
    assert wall(lib, 100.0) == 100.0                       # 30 cm + 3.5 cm
    assert wall(lib, 700.0) == 0.0                         # 30 cm + 24.5 cm
    near(lib, 900)
    wall(lib, 100.0)


def test_wall_ignores_one_odd_measurement_and_does_not_flutter(lib, q):
    near(lib, 900)
    held = 0
    for _ in range(12):                                    # single wrong ones, far apart
        lib.sim_tof(100, 9)
        time.sleep(0.03)
        lib.sim_tof(900, 9)
        for _ in range(12):
            time.sleep(0.01)
            held += wall(lib, 100.0) == 0.0
    assert held <= 24, held                                # (two reads can fall in one 30 ms window here)
    near(lib, 320)
    assert wall(lib, 100.0) == 0.0
    near(lib, 350)                                         # past 335, inside the margin: still held
    assert wall(lib, 100.0) == 0.0
    near(lib, 400)
    assert wall(lib, 100.0) == 100.0


def test_wall_reacts_quickly(lib, q):
    near(lib, 900)
    t0 = time.time()
    lib.sim_tof(150, 9)
    assert until(lambda: wall(lib, 100.0) == 0.0, 1) and time.time() - t0 < 0.2


def test_wall_shows_and_beeps(lib, q):
    q.show({"icon": "check"})
    near(lib, 900)
    time.sleep(1.6)
    notes(lib)
    lib.sim_tof(150, 9)
    end = time.time() + 1.0
    pic = []
    while time.time() < end:                               # someone keeps pushing the stick
        wall(lib, 100.0)
        time.sleep(0.02)
        pic.append(leds(lib))
    bang = [".....##....."] * 5 + ["............"] + [".....##....."] * 2
    assert bang in pic and q._ask()["wall"]
    assert [n[1] for n in notes(lib) if n[1]] == [2160, 2160]
    assert until(lambda: leds(lib) == Q.ICONS["check"][2][0], 3)           # let go: the picture is back
    assert not q._ask()["wall"]


def test_wall_sensor_lost(lib, q):
    q.configure({"guard": True, "stop_cm": 30})
    near(lib, 150)
    assert wall(lib, 100.0) == 0.0
    lib.sim_plug(0x29, 0)
    assert until(lambda: wall(lib, 100.0) == 100.0, 2)     # no sensor: it walks, and the app says so
    s = q.state()
    assert s["distance"] is None and "does not stop" in s["message"] and s["guard"]
    lib.sim_plug(0x29, 1)
    assert until(lambda: wall(lib, 100.0) == 0.0, 5)       # back by itself
    lib.sim_tof_freeze(1)                                  # answers but measures no more
    assert until(lambda: wall(lib, 100.0) == 100.0, 0.8)   # an old distance is not believed
    lib.sim_tof_freeze(0)
    assert until(lambda: wall(lib, 100.0) == 0.0, 6)


def test_newer_distance_chip(lib, q):
    lib.sim_plug(0x29, 0)
    assert until(lambda: not q._ask()["tof"], 3)
    lib.sim_tof_id(0xECAA)
    lib.sim_plug(0x29, 1)
    assert until(lambda: q._ask()["tof"], 5)
    lib.sim_plug(0x29, 0)
    assert until(lambda: not q._ask()["tof"], 3)
    lib.sim_tof_id(0x1234)                                 # something else at the same address: left alone
    lib.sim_plug(0x29, 1)
    time.sleep(2.5)
    assert not q._ask()["tof"]
    lib.sim_plug(0x29, 0)
    lib.sim_tof_id(0xEBAA)
    lib.sim_plug(0x29, 1)
    assert until(lambda: q._ask()["tof"], 5)


def test_wall_setting_is_kept(lib, q):
    q.configure({"guard": True, "stop_cm": 20})
    q.show({"icon": "bolt"})
    assert q.settings["qwiic"] == {"guard": True, "stop_cm": 20, "sounds": True, "show": {"icon": "bolt"}, "flip": False}
    lib.mpx_qwiic_guard(ctypes.c_bool(False), 300, ctypes.c_bool(True))    # the sketch restarted
    assert not q._ask()["guard"]
    q.at_sketch_start()
    assert q._ask()["guard"]
    for bad in ({}, {"stop_cm": 5}, {"stop_cm": 200}, {"stop_cm": "30"}, {"stop_cm": True}, None):
        assert q.configure(bad)[0] == 400, bad
    q.busy = lambda: True
    assert q.configure({"guard": False})[0] == 409
    assert q.state()["distance"] == {"mm": None}           # during an RL run the app does not ask
    q.busy = lambda: False
    q.configure({"guard": False})


def test_backflip_sounds():
    import backflip_test as bt
    heard = []
    bt.RESULT_LISTENERS[:] = [heard.append, lambda ok: 1 / 0]
    t = bt.BackflipTest(None, print)
    t._tell(True)
    t._tell(False)
    bt.RESULT_LISTENERS[:] = []
    assert heard == [True, False]
