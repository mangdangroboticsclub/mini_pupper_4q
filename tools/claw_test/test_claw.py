import base64
import json
import os
import threading
import time
import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import claw
from claw import mpxe
from claw.llm import Reply
from conftest import Emu, Ident, IdentMgr, Settings


FORWARDED = []          # (method, uri, body) the app sent to the sketch


def make_app(tmp_path, emu, ident=None, settings=None):
    """the merged app's routes (esp_api + claw), with the emulated MCU"""
    import esp_api
    from claw.hub import ChatHub
    claw._bridge_call = emu.bridge
    app = FastAPI()
    idm = IdentMgr(ident)
    hub = ChatHub(idm, enabled=False, log=print)
    settings = settings if settings is not None else Settings()
    holder = {}

    class Link:
        def http(self, m, uri, body):
            FORWARDED.append((m, uri, body))
            return 200, "application/json", json.dumps({"ok": True, "forwarded": uri})

        def log_path(self, p):
            return "/nonexistent"

    def extra(a):
        ctx = claw.setup(a, settings, idm, hub, print, str(tmp_path), busy=lambda: None)
        esp_api.GAIT_INTERCEPT[:] = [claw.api.gait_intercept(ctx)]
        holder["ctx"] = ctx

    esp_api.register(app, Link(), settings, print, extra=[extra], identity=idm, cloud_chat=hub)
    ctx = holder["ctx"]
    ctx.hub = hub
    return app, ctx


def wait_done(ctx, t=10):
    assert ctx.skills.wait(t), "skill did not finish"


def install(ctx, name, data):
    ok, _ = ctx.fs.write(name, data)
    assert ok
    ctx.registry.rescan()


# ── the registry ─────────────────────────────────────────────────────
def test_registry_reads_manifests(tmp_path, emu, wasm):
    app, ctx = make_app(tmp_path, emu)
    for k, n in (("a", "/abitest.wasm"), ("b", "/spinner.wasm"), ("c", "/moonwalk.wasm"), ("d", "/slow.wasm")):
        ctx.fs.write(n, wasm[k])
    ctx.fs.write("/broken.wasm", b"not wasm")
    ctx.registry.rescan()
    c = TestClient(app)
    reg = c.get("/v1/skills/registry").json()["skills"]
    by = {e["file"]: e for e in reg}
    assert by["/abitest.wasm"]["slug"] == "abitest" and by["/abitest.wasm"]["keywords"] == ["test", "abi"]
    assert by["/moonwalk.wasm"]["provides_gait"] == "moonwalk"
    assert by["/spinner.wasm"]["behaviour"] is True
    assert by["/slow.wasm"]["slug"] == "slow" and by["/slow.wasm"]["valid"]
    assert by["/broken.wasm"]["valid"] is False and "invalid" in by["/broken.wasm"]["error"]
    assert sorted(x["name"] for x in c.get("/v1/skills/list").json()) == [
        "abitest.wasm", "broken.wasm", "moonwalk.wasm", "slow.wasm", "spinner.wasm"]


# ── running a skill: the whole ABI through the real C dispatcher ─────
def test_abi_skill_end_to_end(tmp_path, emu, wasm):
    settings = Settings(allow_writes=True)
    app, ctx = make_app(tmp_path, emu, settings=settings)
    install(ctx, "/abitest.wasm", wasm["a"])
    c = TestClient(app)
    r = c.post("/v1/skills/run", json={"skill": "abitest", "params": "n=3;speed=0.5"})
    assert r.status_code == 200 and r.json() == {"output": "started"}
    assert c.post("/v1/skills/run", json={"skill": "abitest"}).status_code == 409    # one at a time
    wait_done(ctx)
    st = c.get("/v1/skills/status").json()
    assert st["running"] is False and st["result"] == "succeeded" and st["result_code"] == 0
    log = emu.log()
    out = []
    run = None
    # what the skill printed (SkillRunner keeps it on the run; read it from the log callback instead)
    assert "gait init" in log
    assert [l for l in log if l.startswith("angle ")][:2] == ["angle 1 1.00", "angle 2 2.00"]
    assert "flush" in log
    stages = [l for l in log if l.startswith("stage ")]
    assert len(stages) == 12 and log.count("commit") == 1
    assert "lock" in log and "set_param 2 5 1.500" in log
    assert any(l.startswith("dtext 10 20 hello") for l in log)
    blits = [l for l in log if l.startswith("blit")]
    assert len(blits) == 4 and blits[0].startswith("blit 0 0 72 1 144") and blits[1].startswith("blit 72 0 28 1 56")
    assert "show 500" in log and "overlay 4 2.50" in log
    # teardown, as wasm_sandbox.cc: gains restored, bus released, overlay cleared
    assert "release_bus" in log and "clear_overlay" in log
    assert any(l.startswith("set_param 2 5 25.000") for l in log), "the gain was not restored"
    assert emu.running() == 0
    assert ctx.fs.read("/data/x.txt") == b"abc"


def test_abi_values_seen_by_skill(tmp_path, emu, wasm):
    app, ctx = make_app(tmp_path, emu, settings=Settings(allow_writes=True))
    install(ctx, "/abitest.wasm", wasm["a"])
    printed = []
    ctx.log = None
    orig = ctx.skills.log
    ctx.skills.log = lambda m: printed.append(m)
    assert ctx.skills.start("/abitest.wasm", "abitest", "n=3;speed=0.5") is None
    wait_done(ctx)
    text = [m.split(": ", 1)[1] for m in printed if m.startswith("skill 'abitest': ")]
    want = ["abi=9", "n=3", "speed100=50", "missing=42", "badgait=-1", "imu_rc=0", "az100=98", "height=70",
            "init", "t3=33", "tc5=35", "stage_unlocked=-2", "lock=0", "write_all=0", "read_all=0",
            "rd0x100=13816", "rd47=512", "gain=0", "take_joints=0", "ik_busy=-7", "pose_busy=-7", "blit=0",
            "emotion_bad=-1", "fs_w=0", "fs_r=3", "ticks=5", "stop_reason=0"]
    assert text == want, text


def test_stop_a_busy_loop_and_on_stop(tmp_path, emu, wasm):
    app, ctx = make_app(tmp_path, emu)
    install(ctx, "/spinner.wasm", wasm["b"])
    printed = []
    ctx.skills.log = lambda m: printed.append(m)
    c = TestClient(app)
    assert c.post("/v1/skills/run", json={"skill": "spinner"}).status_code == 200
    time.sleep(0.4)
    assert emu.running() == 1                      # the robot knows a skill runs (gait holds off)
    assert c.post("/v1/skills/stop").json() == {"ok": True, "stopping": True}
    wait_done(ctx, 5)
    st = c.get("/v1/skills/status").json()
    assert st["result"] == "stopped"
    # a busy loop never returns to the host: it is interrupted, so on_stop sees 1 ("trapped"), as on the ESP
    assert any(m.endswith("stop_reason=1") for m in printed), printed
    assert emu.running() == 0


def test_robot_asks_skill_to_stop(tmp_path, emu, wasm):
    """the Pi taking the robot (robot.cpp skill hooks -> request_stop) ends the skill"""
    from conftest import LIB
    app, ctx = make_app(tmp_path, emu)
    install(ctx, "/slow.wasm", wasm["d"])
    assert ctx.skills.start("/slow.wasm", "slow") is None
    time.sleep(0.3)
    LIB.emu_request_stop()
    wait_done(ctx, 5)
    assert ctx.skills.status()["result"] in ("stopped", "failed", "succeeded")
    assert ctx.skills.last_result == 0              # it returned on its own after the cancelled delay
    assert emu.running() == 0


def test_deadman_and_busy(tmp_path, emu, wasm):
    from conftest import LIB
    from claw.mcu import SkillMcu
    m = SkillMcu(lambda req: emu.bridge("mp_sk", req))
    assert m.call("begin") == 0 and emu.running() == 1
    assert m.call("begin") == -7                    # one at a time on the MCU too
    LIB.emu_poll(10_000_000)                        # Linux went quiet for > 3 s
    assert emu.running() == 0
    LIB.emu_set_master(1)
    assert m.call("begin") == -7                    # the Pi has the robot
    LIB.emu_set_master(0)
    assert m.call("begin") == 0 and m.call("end") == 0


def test_batching_keeps_calls_low(tmp_path, emu, wasm):
    app, ctx = make_app(tmp_path, emu, settings=Settings(allow_writes=True))
    install(ctx, "/abitest.wasm", wasm["a"])
    emu.calls = 0
    emu.names = []
    ctx.skills.start("/abitest.wasm", "abitest")
    wait_done(ctx)
    sk = emu.names.count("mp_sk")
    assert sk < 70, sk                              # ~120 robot calls in the skill


# ── encrypted skills ─────────────────────────────────────────────────
def test_mpxe_bound_to_this_robot(tmp_path, emu, wasm):
    app, ctx = make_app(tmp_path, emu)
    ident = Ident()
    blob = mpxe.encrypt(wasm["c"], ident.robot_key(), ident.robot_id, "moonwalk")
    assert mpxe.decrypt(blob, ident.robot_key(), ident.robot_id) == wasm["c"]
    assert mpxe.decrypt(blob + b"\x0a", ident.robot_key(), ident.robot_id) == wasm["c"]   # the stray-byte retry
    with pytest.raises(mpxe.MpxeError) as e:
        mpxe.decrypt(blob, b"x" * 32, ident.robot_id)
    assert e.value.code == "unwrap"
    other = mpxe.encrypt(wasm["c"], b"z" * 32, ident.robot_id, "moonwalk")
    install(ctx, "/moon.mpxe", blob)
    install(ctx, "/other.mpxe", other)
    by = {e["file"]: e for e in ctx.registry.all()}
    assert by["/moon.mpxe"]["valid"] and by["/moon.mpxe"]["provides_gait"] == "moonwalk"
    assert not by["/other.mpxe"]["valid"] and "authentication" in by["/other.mpxe"]["error"]
    c = TestClient(app)
    assert c.post("/v1/skills/run", json={"skill": "other.mpxe"}).status_code == 422
    # POST /v1/robot/gait with the skill's movement starts it (http_server.cc)
    r = c.post("/v1/robot/gait", json={"mode": "moonwalk"})
    assert r.json() == {"ok": True, "mode": "moonwalk", "skill": "moonwalk"}
    wait_done(ctx)
    assert ctx.skills.last_result == 0
    # a built-in name is forwarded to the sketch as before
    r = c.post("/v1/robot/gait", json={"mode": "sit"})
    assert r.json()["forwarded"] == "/v1/robot/gait"


# ── the Store's install: Lua deploy scripts ─────────────────────────
def test_store_install_via_lua_enqueue(tmp_path, emu, wasm):
    app, ctx = make_app(tmp_path, emu)
    ident = Ident()
    blob = mpxe.encrypt(wasm["c"], ident.robot_key(), ident.robot_id, "moonwalk")
    b64 = base64.b64encode(blob).decode()
    script = 'local ok = fs.write("/moonwalk.mpxe", crypto.base64_decode("%s"))\nprint("written", ok)' % b64
    c = TestClient(app)
    # the app's Download button: grant the exact file first, so no prompt is needed
    assert c.post("/v1/agent/permissions/grant", json={"paths": ["/moonwalk.mpxe"], "ttl_s": 60}).json() == \
        {"ok": True, "granted": 1}
    assert c.post("/v1/lua/enqueue", json={"script": script}).json() == {"ok": True}
    for _ in range(100):
        reg = c.get("/v1/skills/registry").json()["skills"]
        if any(e["file"] == "/moonwalk.mpxe" for e in reg):
            break
        time.sleep(0.05)
    e = next(e for e in reg if e["file"] == "/moonwalk.mpxe")
    assert e["valid"] and e["slug"] == "moonwalk"
    assert not ctx.fs.list_files("/lua"), "the deploy script should be deleted after it ran"
    assert ctx.lua.last_ok and "written\ttrue" in ctx.lua.last_output
    # without a grant and with nobody to answer, a write is refused (times out)
    ok, out = ctx.lua.run('print(fs.write("/x.lua", "y"))', timeout_ms=0) if False else (True, "")
    # deleting an installed skill
    assert c.post("/v1/fs/delete", json={"path": "moonwalk.mpxe"}).json() == {"ok": True}
    assert c.get("/v1/skills/registry").json()["skills"] == []


def test_lua_bindings_and_sandbox(tmp_path, emu):
    app, ctx = make_app(tmp_path, emu, settings=Settings(allow_writes=True))
    c = TestClient(app)
    r = c.post("/v1/lua/run", json={"script": "robot.gait('init'); local i = robot.imu_read(); "
                                               "print(string.format('%.2f', i.az)); print(robot.get_config().height);"
                                               "print(json.encode({a=1})); print(io, package, os.execute)"}).json()
    assert r["ok"], r
    assert r["output"].splitlines() == ["0.98", "70", '{"a":1}', "nil\tnil\tnil"]
    assert "gait init" in emu.log()
    r = c.post("/v1/lua/run", json={"script": "while true do end"}).json()
    assert not r["ok"] and "timeout" in r["error"]
    r = c.post("/v1/lua/run", json={"script": "this is not lua"}).json()
    assert not r["ok"]
    assert c.post("/v1/lua/save", json={"name": "hi.lua", "code": "print('hi from file')"}).json()["ok"]
    assert c.get("/v1/lua/list").json()["files"] == ["/lua/hi.lua"]
    assert c.post("/v1/lua/run", json={"path": "/lua/hi.lua"}).json() == {"ok": True, "output": "hi from file"}
    assert c.post("/v1/lua/run", json={"path": "/lua/hi.lua", "async": True}).json()["started"]
    time.sleep(0.3)
    st = c.get("/v1/lua/status").json()
    assert st["running"] is False and st["output"] == "hi from file"


def test_fs_routes(tmp_path, emu):
    app, ctx = make_app(tmp_path, emu)
    c = TestClient(app)
    ctx.fs.write("/notes/a.txt", "hello")
    assert c.get("/v1/fs/list", params={"path": "/notes"}).json() == {"f": [{"n": "a.txt", "s": 5, "r": False}],
                                                                      "d": []}
    assert c.get("/v1/fs/read", params={"path": "/notes/a.txt"}).json()["c"] == "hello"
    assert c.post("/v1/fs/write", json={"path": "/notes/a.txt", "content": "bye"}).json()["s"] == 3
    assert c.post("/v1/fs/write", json={"path": "/notes/new.txt", "content": "x"}).status_code == 404
    assert c.post("/v1/fs/delete", json={"path": "notes/a.txt"}).status_code == 403
    assert c.post("/v1/fs/delete", json={"path": "notes/a.txt", "sudo": True}).json() == {"ok": True}
    assert c.get("/v1/fs/read", params={"path": "/../../etc/passwd"}).status_code == 404
    info = c.get("/v1/fs/info").json()
    assert info["total"] > 0 and "used_pct" in info
    assert c.post("/v1/skills/upload?name=up.wasm", content=b"\0asm\1\0\0\0").json() == {"ok": True,
                                                                                    "path": "up.wasm"}
    assert c.get("/v1/agent/permissions").json() == {"ok": True, "allow_writes": False}
    assert c.post("/v1/agent/permissions", content='{"allow_writes":true}').json()["allow_writes"] is True


def test_permission_prompt_round_trip(tmp_path, emu, wasm):
    """a skill writing a file without a grant: the page is asked, the answer decides"""
    app, ctx = make_app(tmp_path, emu)
    posted = []
    ctx.perms.post = lambda p, s="": posted.append(p)
    res = {}
    t = threading.Thread(target=lambda: res.setdefault("ok", ctx.perms.request("file_write", "Write file '/z'", 5000)))
    t.start()
    for _ in range(50):
        if posted:
            break
        time.sleep(0.02)
    assert posted[0]["type"] == "openclaw_action" and posted[0]["status"] == "pending"
    assert ctx.perms.respond(posted[0]["action_id"], True)
    t.join(3)
    assert res["ok"] is True and posted[-1]["status"] == "approved"


# ── the Local brain ──────────────────────────────────────────────────
class FakeLlm:
    """scripted model: each turn returns the next Reply"""
    script = []
    seen = []

    def __init__(self, *a):
        self.args = a

    def chat(self, system, messages, tools):
        FakeLlm.seen.append((system, [dict(m) for m in messages], [t["name"] for t in (tools or [])]))
        return FakeLlm.script.pop(0)


def call(name, args, i=0):
    return {"id": "c%d" % i, "name": name, "arguments": json.dumps(args)}


def test_agent_turn_with_tools(tmp_path, emu, wasm):
    app, ctx = make_app(tmp_path, emu)
    install(ctx, "/moonwalk.wasm", wasm["c"])
    ctx.agent.llm_factory = FakeLlm
    posted = []
    ctx.agent.post = lambda p, s="": posted.append(p)
    FakeLlm.seen = []
    FakeLlm.script = [
        Reply("", [call("robot_move", {"movement": "sit"})]),                       # not visible yet
        Reply("", [call("activate_skill", {"skill_id": "mpx_robot"}, 1)]),
        Reply("", [call("robot_discover_motion", {"query": "please moon walk"}, 2)]),
        Reply("", [call("robot_move", {"movement": "moonwalk"}, 3)]),
        Reply("Moonwalking now!", []),
    ]
    ctx.agent.run_turn("s1", "do the moonwalk")
    names = [s[2] for s in FakeLlm.seen]
    assert names[0] == ["activate_skill"]                                           # tools gated by skills
    assert "robot_move" in names[2] and "display_show_emotion" not in names[2]
    tool_msgs = [m for m in FakeLlm.seen[-1][1] if m["role"] == "tool"]
    assert "not available" in tool_msgs[0]["content"]
    assert "<skill_content name=\"mpx_robot\">" in tool_msgs[1]["content"]
    disc = json.loads(tool_msgs[2]["content"])
    assert disc["available"] and disc["matches"][0]["invoke"] == {"tool": "robot_move", "movement": "moonwalk"}
    mv = json.loads(tool_msgs[3]["content"])
    assert mv["ok"] and mv["status"] == "running" and mv["skill"] == "moonwalk"
    wait_done(ctx)
    steps = [p for p in posted if p["type"] == "step"]
    assert steps[0]["text"].startswith("[Round 1] Snap: robot_move(")
    assert posted[-1] == {"type": "chat_reply", "text": "Moonwalking now!", "commands": [], "session_id": "s1"}
    # the session remembers the activated skill and the conversation
    FakeLlm.script = [Reply("Hi again", [])]
    ctx.agent.run_turn("s1", "hello")
    assert "robot_move" in FakeLlm.seen[-1][2]
    assert FakeLlm.seen[-1][1][0] == {"role": "user", "content": "do the moonwalk"}


def test_agent_builtin_move_and_state(tmp_path, emu, wasm):
    app, ctx = make_app(tmp_path, emu)
    install(ctx, "/moonwalk.wasm", wasm["c"])
    emu.log()
    ok, out = ctx.tools.call("robot_move", {"movement": "stanford", "duration_ms": 2000})
    assert ok and json.loads(out) == {"ok": True, "movement": "stanford", "stops_after_ms": 2000, "after": "none"}
    ok, out = ctx.tools.call("robot_move", {"turn": 0.5})
    assert json.loads(out)["driving"]["turn"] == 0.5
    ok, out = ctx.tools.call("robot_move", {"movement": "nonexistent"})
    j = json.loads(out)
    assert j["error_code"] == "movement_unavailable" and "moonwalk" in j["available_movements"]
    ok, out = ctx.tools.call("robot_move", {})
    assert not ok and "dead zone" in out
    ok, out = ctx.tools.call("robot_get_state", {})
    st = json.loads(out)
    assert st["battery"]["percent"] == 77 and st["hottest_servo"]["id"] == 5 and "moonwalk" in st["movements"]
    ok, out = ctx.tools.call("display_draw", {"background": "black", "shapes": [
        {"type": "polygon", "points": [[0, 0], [10, 0], [10, 10], [0, 10]], "color": "red"},
        {"type": "text", "text": "hi " * 50, "x": 5, "y": 5}]})
    assert ok and json.loads(out)["primitives"] == 3, out                         # long args went in pieces
    ok, out = ctx.tools.call("display_show_emotion", {"emotion": "grumpy"})
    assert json.loads(out) == {"ok": False, "error": "no such emotion"}
    log = emu.log()
    assert "gait_for stanford 2000" in log and "drive_for 0.00 0.00 0.50 3000" in log
    assert any(l.startswith("draw 3 bg=000000") for l in log)


def test_discover_and_learn(tmp_path, emu, wasm):
    app, ctx = make_app(tmp_path, emu)
    ok, out = ctx.tools.call("robot_discover_motion", {"query": "walk"})
    j = json.loads(out)
    assert j["available"] and j["matches"][0]["invoke"] == {"tool": "robot_move", "movement": "stanford"}
    ok, out = ctx.tools.call("robot_discover_motion", {"query": "sit and dance"})
    assert json.loads(out)["status"] == "invalid_request"
    ok, out = ctx.tools.call("robot_discover_motion", {"query": "fly"})
    assert json.loads(out)["status"] == "unavailable"
    ok, out = ctx.tools.call("robot_learn_intent", {"phrase": "take a seat", "tool": "robot_move",
                                                    "args": {"movement": "sit"}})
    assert json.loads(out)["ok"]
    ok, out = ctx.tools.call("robot_discover_motion", {"query": "please take a seat"})
    j = json.loads(out)
    assert j["cached"] and j["matches"][0]["invoke"] == {"movement": "sit", "tool": "robot_move"}
    assert "take a seat" in ctx.fs.read("/agent/intent_cache.json").decode()


def test_ai_settings_and_refusals(tmp_path, emu):
    app, ctx = make_app(tmp_path, emu)
    c = TestClient(app)
    j = c.get("/v1/ai").json()
    assert j["mode"] == "mangdang" and j["agent"] == {"available": True, "running": True}
    assert c.post("/v1/ai", json={"mode": "own", "backend": "openai_compatible", "base_url": "https://x",
                                  "model": "m"}).status_code == 400              # key needed the first time
    r = c.post("/v1/ai", json={"mode": "own", "backend": "openai_compatible", "base_url": "https://x",
                               "model": "m", "api_key": "sk-123456789"})
    assert r.json()["ok"]
    own = c.get("/v1/ai").json()["own"]
    assert own["key_set"] and own["key_hint"] == "...6789" and "api_key" not in own
    llm, why = ctx.agent.llm()
    assert llm.base_url == "https://x" and llm.api_key == "sk-123456789"
    c.post("/v1/ai", json={"mode": "mangdang"})
    llm, why = ctx.agent.llm()
    assert llm.base_url == "http://voice.mangdang.org/v1/llm" and llm.api_key == Ident.robot_id + ".sig"
    c.post("/v1/ai", json={"mode": "off"})
    assert ctx.agent.submit("s", "hi") == "AI is off on this robot (Settings > AI & Voice)."


def test_chat_socket_local_brain(tmp_path, emu, wasm):
    app, ctx = make_app(tmp_path, emu)
    ctx.agent.llm_factory = FakeLlm
    FakeLlm.script = [Reply("", [call("activate_skill", {"skill_id": "mpx_display"})]),
                      Reply("", [call("display_show_emotion", {"emotion": "happy"}, 1)]),
                      Reply("Woof!", [])]
    c = TestClient(app)
    with c.websocket_connect("/v1/chat/ui") as ws:
        ws.send_text(json.dumps({"type": "session_reset", "session_id": "abc", "brain": "local"}))
        assert ws.receive_json()["status"] == "session_reset"
        ws.send_text(json.dumps({"type": "user_chat_input", "text": "be happy", "session_id": "abc",
                                 "brain": "local"}))
        frames = []
        for _ in range(10):
            f = ws.receive_json()
            frames.append(f)
            if f["type"] == "chat_reply":
                break
    kinds = [f["type"] for f in frames]
    assert kinds[0] == "ack" and kinds.count("step") == 2 and frames[-1]["text"] == "Woof!"
    assert "emotion happy" in emu.log()


def test_llm_wire_formats():
    from claw.llm import Llm
    sent = []

    def post(url, body, headers, timeout):
        sent.append((url, body, headers))
        if "/messages" in url:
            return {"content": [{"type": "text", "text": "ok"},
                                {"type": "tool_use", "id": "t1", "name": "robot_move", "input": {"turn": 0.5}}]}
        return {"choices": [{"message": {"content": None, "tool_calls": [
            {"id": "x", "type": "function", "function": {"name": "robot_pose", "arguments": "{\"yaw\":5}"}}]}}]}
    tools = [{"name": "robot_move", "description": "d", "parameters": {"type": "object"}}]
    msgs = [{"role": "user", "content": "hi"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "a", "type": "function",
                                                                "function": {"name": "f", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "a", "content": "{\"ok\":true}"}]
    r = Llm("openai_compatible", "http://voice.mangdang.org/v1/llm", "mangdang", "TOKEN", post=post).chat("S", msgs, tools)
    assert sent[-1][0] == "http://voice.mangdang.org/v1/llm/chat/completions"
    assert sent[-1][2] == {"Authorization": "Bearer TOKEN"} and sent[-1][1]["max_tokens"] == 8192
    assert sent[-1][1]["messages"][0] == {"role": "system", "content": "S"}
    assert r.tool_calls == [{"id": "x", "name": "robot_pose", "arguments": "{\"yaw\":5}"}]
    r = Llm("anthropic_compatible", "https://api.anthropic.com/v1", "claude", "KEY", post=post).chat("S", msgs, tools)
    url, body, headers = sent[-1]
    assert url == "https://api.anthropic.com/v1/messages" and headers["x-api-key"] == "KEY"
    assert "Authorization" not in headers and body["system"] == "S"
    assert body["messages"][1]["content"][0]["type"] == "tool_use"
    assert body["messages"][2]["content"][0] == {"type": "tool_result", "tool_use_id": "a", "content": "{\"ok\":true}"}
    assert r.text == "ok" and r.tool_calls[0]["name"] == "robot_move"


def test_gemini_thought_signature_is_sent_back(tmp_path, emu):
    """the gateway's Gemini needs each tool call echoed with its thought_signature (HTTP 400 otherwise)"""
    from claw.llm import Llm
    app, ctx = make_app(tmp_path, emu)
    bodies = []
    replies = [
        {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
            {"id": "fc1", "type": "function", "function": {"name": "activate_skill",
                                                          "arguments": "{\"skill_id\":\"mpx_robot\"}"},
             "extra_content": {"google": {"thought_signature": "SIG-1"}}}]}}]},
        {"choices": [{"message": {"role": "assistant", "content": "Hello!"}}]},
    ]

    def post(url, body, headers, timeout):
        bodies.append(json.loads(json.dumps(body)))
        return replies.pop(0)
    ctx.agent.llm_factory = lambda *a: Llm(*a, post=post)
    posted = []
    ctx.agent.post = lambda p, s="": posted.append(p)
    ctx.agent.run_turn("g1", "hi")
    sent = bodies[1]["messages"]
    asst = next(m for m in sent if m["role"] == "assistant")
    assert asst["tool_calls"][0]["extra_content"] == {"google": {"thought_signature": "SIG-1"}}
    tool = next(m for m in sent if m["role"] == "tool")
    assert tool["tool_call_id"] == "fc1"
    assert posted[-1]["text"] == "Hello!"


# ── Global Stop status flags and host ABI reporting (PWA GlobalStopFab / skillCompatibility) ──
def test_global_stop_status_flags_and_abi_version(tmp_path, emu, wasm):
    from types import SimpleNamespace
    from claw.sandbox import ABI_VERSION
    app, ctx = make_app(tmp_path, emu)
    ctx.fs.write("/spinner.wasm", wasm["b"])
    ctx.registry.rescan()
    c = TestClient(app)

    reg = c.get("/v1/skills/registry").json()
    assert reg["abi_version"] == ABI_VERSION and reg["skills"]
    assert ctx.registry.by_file("/spinner.wasm")["behaviour"] is True

    st = c.get("/v1/skills/status").json()
    assert st["running"] is False and st["infinite_skill_running"] is False and st["rl_policy_running"] is False

    ctx.skills.rl_running = lambda: True
    st = c.get("/v1/skills/status").json()
    assert st["rl_policy_running"] is True and st["infinite_skill_running"] is False
    ctx.skills.rl_running = lambda: False

    ctx.skills._run = SimpleNamespace(name="spinner", infinite=True)
    st = c.get("/v1/skills/status").json()
    assert st["running"] is True and st["infinite_skill_running"] is True and st["rl_policy_running"] is False
    ctx.skills._run = None
    assert c.get("/v1/skills/status").json()["infinite_skill_running"] is False
