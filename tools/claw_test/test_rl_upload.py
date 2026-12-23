"""mpx rl upload on the UNO Q (python/claw/rl_upload.py), with the repo's own 4Q policies and a fake MCU slot."""
import json
import os
import struct
import zlib

import pytest
from fastapi.testclient import TestClient

from claw.rl_upload import RlUpload, check, strip_policy, to_format1
from conftest import PY

POL = os.path.join(PY, "policies")


def walker():
    return open(os.path.join(POL, "default.mpxp"), "rb").read()


def remake(data, robot=None, name=None, version=None, flags_or=0):
    out = bytearray(data)
    if robot is not None:
        out[64:80] = robot.encode().ljust(16, b"\0")
    if name is not None:
        out[16:64] = name.encode().ljust(48, b"\0")
    if version is not None:
        struct.pack_into("<I", out, 4, version)
    if flags_or:
        struct.pack_into("<I", out, 124, struct.unpack_from("<I", out, 124)[0] | flags_or)
    struct.pack_into("<I", out, 12, zlib.crc32(bytes(out[16:])) & 0xFFFFFFFF)
    return bytes(out)


def skl(title="KAIST bound", mode=0, command=2, controls=1, max_s=0.0, inputs=(1, 2, 3, 6, 7, 8), params=None):
    """an SKL1 block (policy_core.h mpxp_skill_t, 85 words)"""
    b = bytearray(340)
    struct.pack_into("<III", b, 0, 0x314C4B53, 1, 85)
    b[12:44] = title.encode().ljust(32, b"\0")
    struct.pack_into("<4I", b, 140, mode, command, controls, 0)
    struct.pack_into("<5f", b, 156, 0.0, 0.0, 0.0, max_s, 0.0)
    struct.pack_into("<I", b, 176, len(inputs))
    for i, k in enumerate(inputs):
        struct.pack_into("<If", b, 180 + 8 * i, k, (params or {}).get(k, 0.0))
    return bytes(b)


def format2(data, block=None):
    """the format 1 file as `mpx rl export` (format 2) writes it: version 2, the SKL1 block last"""
    out = bytearray(data) + (block if block is not None else skl())
    struct.pack_into("<I", out, 4, 2)
    struct.pack_into("<I", out, 8, len(out))
    struct.pack_into("<I", out, 12, zlib.crc32(bytes(out[16:])) & 0xFFFFFFFF)
    return bytes(out)


class FakeMcu:
    """sketch.ino's mp_pol_* and the /v1/policy answers of the MCU, as far as the upload needs them"""

    def __init__(self, select_ok=True):
        self.slot = None
        self.buf = None
        self.selected = "walk"
        self.select_ok = select_ok
        self.active = False
        self.calls = []

    def call(self, name, *a):
        self.calls.append(name)
        if name == "mp_pol_crc":
            return "%08x" % (struct.unpack_from("<I", self.slot, 12)[0] if self.slot else 0)
        if name == "mp_pol_begin":
            self.buf = bytearray()
            self.want = a[0]
            return 640 <= a[0] <= 32768
        if name == "mp_pol_put":
            off, data = a
            assert len(data) <= 200
            if off != len(self.buf):
                return False
            self.buf += data
            return True
        if name == "mp_pol_end":
            if len(self.buf) != self.want:
                return "the copy did not arrive whole"
            assert struct.unpack_from("<I", self.buf, 124)[0] & 0x40000000
            if self.selected == "custom":
                self.selected = "walk"
            self.slot = bytes(self.buf)
            return "ok"
        if name == "mp_pol_clear":
            if self.selected == "custom":
                self.selected = "walk"
            self.slot = None
            return "ok"
        raise AssertionError(name)

    def http(self, method, uri, body):
        if method == "POST":
            j = json.loads(body)
            self.posted = j
            if j.get("action") == "policy" and j.get("name") == "custom":
                if not self.slot:
                    return 409, "application/json", json.dumps({"ok": False, "error": "no built-in policy 'custom'"})
                if not self.select_ok:
                    return 409, "application/json", json.dumps({"ok": False, "error": "self-test failed"})
                self.selected = "custom"
        name = struct.unpack_from("48s", self.slot, 16)[0].split(b"\0")[0].decode() if self.slot and \
            self.selected == "custom" else "sku4q_recovery_walker"
        return 200, "application/json", json.dumps({"ok": True, "active": self.active, "builtin": self.selected,
                                                    "builtins": ["walk", "sku1v2_recovery"] + (["custom"] if self.slot else []),
                                                    "name": name, "robot": "sku1", "this_robot": "sku1"})


class FakePolicies:
    def __init__(self):
        from policy_net import Net
        self.nets = {1: Net(os.path.join(POL, "default.mpxp"))}
        self.added = []

    def add(self, path):
        from policy_net import Net
        n = Net(path)
        self.added.append(n.name)
        return n.name


def make(tmp_path, **kw):
    from claw.fs import RobotFS
    mcu = FakeMcu(**kw)
    rl = RlUpload(RobotFS(str(tmp_path)), FakePolicies(), mcu.call, mcu.http, print)
    return rl, mcu


def test_strip_matches_the_flashed_builtin():
    """the copy Linux hands over is the same bytes port_from_esp.py puts in policy_files.c"""
    s = strip_policy(walker())
    assert len(s) == 12148 and struct.unpack_from("<I", s, 8)[0] == len(s)
    assert zlib.crc32(s[16:]) & 0xFFFFFFFF == struct.unpack_from("<I", s, 12)[0]


def test_checks():
    w = walker()
    with pytest.raises(ValueError) as e:
        check(remake(w, version=2))
    assert e.value.args[0][0] == 422 and "--format 1" in e.value.args[0][1]
    with pytest.raises(ValueError) as e:
        check(remake(w, robot="sku2"))
    assert "SKU2".lower() in e.value.args[0][1].lower()
    with pytest.raises(ValueError) as e:
        check(open(os.path.join(POL, "getup_sku1.mpxp"), "rb").read())
    assert "get-up" in e.value.args[0][1]
    with pytest.raises(ValueError) as e:
        check(w[:-5])
    assert e.value.args[0][0] == 400
    with pytest.raises(ValueError):
        check(b"nope" * 100)
    out, notes = check(remake(w, robot="sku4q", name="my_walk"))
    assert out[64:69] == b"sku1\0" and notes == ["robot sku4q runs here as sku1"]
    assert zlib.crc32(out[16:]) & 0xFFFFFFFF == struct.unpack_from("<I", out, 12)[0]
    out, notes = check(w, builtin_names={"sku4q_recovery_walker"})
    assert out[16:64].split(b"\0")[0] == b"sku4q_recovery_walker~up" and "renamed" in notes[0]


def test_upload_select_remove(tmp_path):
    rl, mcu = make(tmp_path)
    st, j = rl.upload(remake(walker(), robot="sku4q", name="my_walk"))
    assert st == 200 and j["builtin"] == "custom" and j["name"] == "my_walk", j
    assert rl.policies.added == ["my_walk"] and rl.fs.exists("/rl/custom.mpxp")
    assert len(mcu.slot) == 12148
    # the sketch restarted with the same copy: nothing is sent again
    mcu.calls = []
    rl.at_sketch_start()
    assert mcu.calls == ["mp_pol_crc"]
    # a reset lost it: handed over again, not selected
    mcu.slot, mcu.selected = None, "walk"
    rl.at_sketch_start()
    assert mcu.slot and mcu.selected == "walk"
    st, j = rl.remove()
    assert st == 200 and j["builtin"] == "walk" and "custom" not in j["builtins"]
    assert not rl.fs.exists("/rl/custom.mpxp") and mcu.slot is None


def test_refused_by_the_robot_keeps_the_previous(tmp_path):
    rl, mcu = make(tmp_path)
    assert rl.upload(remake(walker(), name="first"))[0] == 200
    first = mcu.slot
    mcu.select_ok = False
    st, j = rl.upload(remake(walker(), name="second"))
    assert st == 422 and j["error"] == "self-test failed"
    assert mcu.slot == first, "the previous custom must be back"
    assert check(rl.fs.read("/rl/custom.mpxp"))[0][16:21] == b"first"


def test_busy_and_bad_files(tmp_path):
    rl, mcu = make(tmp_path)
    mcu.active = True
    assert rl.upload(walker())[0] == 409
    mcu.active = False
    st, j = rl.upload(remake(walker(), version=2))
    assert st == 422 and not rl.fs.exists("/rl/custom.mpxp") and mcu.slot is None


def test_routes(tmp_path, emu):
    """POST /v1/policy/upload (binary) and the custom_remove action reach rl_upload, not the sketch"""
    import esp_api
    from test_claw import make_app
    app, ctx = make_app(tmp_path, emu)
    from claw.fs import RobotFS
    mcu = FakeMcu()
    ctx.rl = RlUpload(RobotFS(str(tmp_path)), FakePolicies(), mcu.call, mcu.http, print)
    esp_api.POLICY_UPLOAD[:] = [ctx.rl.upload]
    esp_api.POLICY_ACTIONS.clear()
    esp_api.POLICY_ACTIONS["custom_remove"] = lambda b: ctx.rl.remove()
    c = TestClient(app)
    r = c.post("/v1/policy/upload", content=remake(walker(), name="sdk_walk"),
               headers={"Content-Type": "application/octet-stream"})
    assert r.status_code == 200 and r.json()["name"] == "sdk_walk"
    r = c.post("/v1/policy", json={"action": "custom_remove"})
    assert r.status_code == 200 and r.json()["builtin"] == "walk"
    r = c.post("/v1/policy/upload", content=b"MPXP" + b"\0" * 10)
    assert r.status_code == 400


def test_format2_walk_is_its_format1_file():
    """a format 2 walk with the format 1 inputs: the SKL1 block dropped is byte for byte the format 1 export"""
    w = walker()
    one, meta = to_format1(format2(w))
    assert one == w
    assert meta == {"title": "KAIST bound", "forward_only": True, "start_stop": False, "max_s": 0.0, "format": 1}
    m = {}
    out, notes = check(format2(remake(w, name="bound_sku1_fwd")), meta=m)
    assert out == remake(w, name="bound_sku1_fwd") and m["forward_only"]
    assert "format 2 -> 1 (KAIST bound)" in notes[0] and "forward only" in notes[0]
    # an omni stick walk (controls 0): nothing to keep
    m = {}
    out, notes = check(format2(remake(w, name="x"), skl(controls=0, command=1)), meta=m)
    assert out == remake(w, name="x") and not m["forward_only"] and "kept here" not in notes[0]


def test_format2_refusals():
    w = walker()
    for block, word in ((skl(mode=1), "one-shot"), (skl(mode=2), "get-up"),
                        (skl(inputs=(1, 2, 4, 6, 7, 8)), "phase")):
        with pytest.raises(ValueError) as e:
            check(format2(w, block))
        assert e.value.args[0][0] == 422 and word in e.value.args[0][1], e.value.args
    bad = bytearray(format2(w))
    struct.pack_into("<I", bad, len(bad) - 340, 0x12345678)          # not SKL1
    struct.pack_into("<I", bad, 12, zlib.crc32(bytes(bad[16:])) & 0xFFFFFFFF)
    with pytest.raises(ValueError) as e:
        check(bytes(bad))
    assert "--format 1" in e.value.args[0][1]


def test_forward_only_stick(tmp_path):
    rl, mcu = make(tmp_path)
    st, j = rl.upload(format2(remake(walker(), name="bound_sku1_fwd")))
    assert st == 200 and j["builtin"] == "custom" and "forward only" in j["upload_notes"][0], j
    f = rl.policy_filter
    assert f({"action": "cmd", "vx": -0.3, "vy": 0.1, "wz": 0.2}) == {"action": "cmd", "vx": 0.0, "vy": 0.0, "wz": 0.0}
    assert f({"action": "run", "vx": 0.4, "seconds": 5})["vx"] == 0.4
    assert f({"action": "stop"}) == {"action": "stop"}
    rl.on_selected("walk")                     # a built-in drives: untouched
    assert f({"action": "cmd", "vx": -0.3})["vx"] == -0.3
    rl.on_selected("custom")
    # kept across an app restart
    from claw.fs import RobotFS
    rl2 = RlUpload(RobotFS(str(tmp_path)), FakePolicies(), mcu.call, mcu.http, print)
    assert rl2.meta["forward_only"] and not rl2.selected
    # a format 1 upload replaces it: no limits
    assert rl.upload(remake(walker(), name="plain"))[0] == 200
    assert rl.policy_filter({"action": "cmd", "vx": -0.1})["vx"] == -0.1 and not rl.fs.exists("/rl/custom.json")
    assert rl.upload(format2(remake(walker(), name="b2"), skl(max_s=8.0, controls=0)))[0] == 200
    assert rl.policy_filter({"action": "run", "seconds": 0})["seconds"] == 8.0
    rl.remove()
    assert not rl.fs.exists("/rl/custom.json") and not rl.selected


def test_refused_format2_keeps_previous_limits(tmp_path):
    rl, mcu = make(tmp_path)
    assert rl.upload(format2(remake(walker(), name="first")))[0] == 200
    mcu.select_ok = False
    assert rl.upload(remake(walker(), name="second"))[0] == 422
    assert rl.meta.get("forward_only") and json.loads(rl.fs.read("/rl/custom.json"))["forward_only"]


def test_filter_route(tmp_path, emu):
    """POST /v1/policy cmd reaches the sketch clamped while the forward-only upload drives; a select is seen"""
    import esp_api
    from test_claw import make_app
    app, ctx = make_app(tmp_path, emu)
    from claw.fs import RobotFS
    mcu = FakeMcu()
    rl = RlUpload(RobotFS(str(tmp_path)), FakePolicies(), mcu.call, mcu.http, print)
    esp_api.POLICY_UPLOAD[:] = [rl.upload]
    esp_api.POLICY_FILTERS[:] = [rl.policy_filter]
    esp_api.POLICY_SELECTED[:] = [rl.on_selected]
    import test_claw
    c = TestClient(app)
    r = c.post("/v1/policy/upload", content=format2(remake(walker(), name="bound")))
    assert r.status_code == 200 and rl.selected
    c.post("/v1/policy", json={"action": "cmd", "vx": -0.5, "vy": 0.2, "wz": 0.1})
    m, uri, body = test_claw.FORWARDED[-1]
    assert uri == "/v1/policy" and json.loads(body) == {"action": "cmd", "vx": 0.0, "vy": 0.0, "wz": 0.0}
    c.post("/v1/policy", json={"action": "run", "vx": 0.45, "seconds": 5})
    assert json.loads(test_claw.FORWARDED[-1][2])["vx"] == 0.45
    r = c.post("/v1/policy", json={"action": "policy", "name": "walk"})
    assert r.status_code == 200 and not rl.selected
    c.post("/v1/policy", json={"action": "cmd", "vx": -0.5})
    assert json.loads(test_claw.FORWARDED[-1][2])["vx"] == -0.5
    esp_api.POLICY_FILTERS[:] = []
    esp_api.POLICY_SELECTED[:] = []


def gallop():
    return open(os.path.join(POL, "gallop_k3da.mpxp"), "rb").read()


def test_format2_clock_walk_stays_format2(tmp_path):
    """a walk with a stride clock (the gallops): kept as format 2, its input blocks read by the runner"""
    g = gallop()
    out, notes = check(g)
    assert out == g and struct.unpack_from("<I", out, 4)[0] == 2
    assert "run as it is (inputs: gyro, gravity, command, joint pos, joint vel, previous action, clock)" in notes[0]
    rl, mcu = make(tmp_path)
    renamed = bytearray(g)
    renamed[16:64] = b"my_gallop".ljust(48, b"\0")
    struct.pack_into("<I", renamed, 12, zlib.crc32(bytes(renamed[16:])) & 0xFFFFFFFF)
    st, j = rl.upload(bytes(renamed))
    assert st == 200 and j["builtin"] == "custom" and j["name"] == "my_gallop", j
    assert struct.unpack_from("<I", mcu.slot, 4)[0] == 2                     # the MCU's copy is format 2 too
    assert mcu.slot[-340:-336] == b"SKL1" and len(mcu.slot) == 12968
    assert rl.policies.added == ["my_gallop"]
    assert rl.policy_filter({"action": "cmd", "vx": -0.2, "vy": 0, "wz": 0.3})["vx"] == -0.2   # a stick skill: no clamp
    # a clock declared on a network of the wrong size is refused
    with pytest.raises(ValueError) as e:
        check(format2(walker(), skl(inputs=(1, 2, 3, 6, 7, 8, 5), params={5: 3.5})))
    assert "450 inputs for a 10-step history of 47" in e.value.args[0][1]
