"""claw/lua_rt.py -- the robot's Lua (main/lua on the ESP), on Linux.

What uses it: the Store's deploy scripts (fs.write("/x.mpxe",
crypto.base64_decode("...")) is how a bought skill is installed), .lua moves
(/v1/lua/run), the agent's lua tool, and the scripts kept in /lua/.

Bindings, as the ESP's: print (captured), robot.* (the MCU, through
claw/mcu.py), wasm.run, crypto.base64_decode/encode, fs.* (the robot's files;
a write or delete asks the owner, as on the ESP), display.*, json.encode /
json.decode, tools.call / tools.list (the agent's robot tools, when the Local
brain is running). One script at a time, under a deadline (5 s for a snippet,
60 s for a file; time spent waiting for the owner is added back).

Unlike the ESP, io, package/require, dofile/loadfile and os.execute/remove/
rename/exit/getenv are not available: on the ESP they only reached its own
flash, here they would reach the whole board.
"""
import base64
import json
import threading
import time

from lupa import lua54

from claw.mcu import McuError, SkillMcu, READ_KINDS

INLINE_TIMEOUT_MS = 5000
FILE_TIMEOUT_MS = 60000
OUTPUT_MAX = 2048


class LuaTimeout(Exception):
    pass


def _b(v):
    return v.encode("utf-8") if isinstance(v, str) else v


def _s(v):
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).decode("utf-8", "replace")
    return "" if v is None else str(v)


class LuaRunner:
    def __init__(self, fs, perms, mcu_call, log=None, skills=None, registry=None):
        """skills: the SkillRunner (wasm.run); registry rescans after a skill file changes"""
        self.fs = fs
        self.perms = perms
        self.mcu_call = mcu_call
        self.log = log or (lambda m: None)
        self.skills = skills
        self.registry = registry
        self.tools = None                  # set by the agent: .call(name, args) -> (ok, text), .names()
        self._run_lock = threading.Lock()
        self.running = False
        self.label = ""
        self.last_output = ""
        self.last_ok = True
        self._deadline = 0.0

    # ── one VM per run: nothing leaks from one script into the next ──
    def _new_vm(self, out, session_id=""):
        rt = lua54.LuaRuntime(encoding=None, unpack_returned_tuples=True,
                              register_eval=False, register_builtins=False)
        g = rt.globals()
        mcu = SkillMcu(self.mcu_call, self.log)
        lua = self

        def table(v):
            """python value -> Lua (strings as Lua strings, lists/dicts as tables)"""
            if isinstance(v, str):
                return v.encode("utf-8")
            if isinstance(v, dict):
                return rt.table_from({_b(k): table(x) for k, x in v.items()})
            if isinstance(v, (list, tuple)):
                return rt.table_from([table(x) for x in v])
            return v

        def py(v, depth=0):
            """Lua -> python (tables to dict / list, strings decoded)"""
            if depth > 20:
                return None
            if isinstance(v, (bytes, bytearray)):
                return bytes(v).decode("utf-8", "replace")
            if lua54.lua_type(v) == "table":
                items = list(v.items())
                keys = [k for k, _ in items]
                if keys and all(isinstance(k, int) for k in keys) and sorted(keys) == list(range(1, len(keys) + 1)):
                    return [py(x, depth + 1) for _, x in sorted(items)]
                if not keys:
                    return {}
                return {_s(k): py(x, depth + 1) for k, x in items}
            return v

        def check():
            if lua._deadline and time.monotonic() > lua._deadline:
                raise LuaTimeout("script timed out")

        def extend(seconds):
            if lua._deadline:
                lua._deadline += seconds

        def ask(kind, desc):
            t0 = time.monotonic()
            ok = lua.perms.request(kind, desc, 60000, session_id=session_id)
            extend(time.monotonic() - t0)
            return ok

        # print
        def show(a):
            if a is None:
                return "nil"
            if isinstance(a, bool):
                return "true" if a else "false"
            if isinstance(a, (bytes, bytearray)):
                return _s(a)
            if isinstance(a, float) and a.is_integer():
                return "%.1f" % a
            return str(a)

        def lprint(*args):
            out.append("\t".join(show(a) for a in args))
        setattr(g, "print", lprint)          # attribute names become Lua strings (item keys would not)
        setattr(g, "__check", check)

        # robot.*
        robot = {}

        def r(name):
            def deco(fn):
                robot[name] = fn
                return fn
            return deco

        def call(op, *a):
            check()
            try:
                return mcu.call(op, *a)
            except McuError as e:
                raise RuntimeError("robot: %s" % e)

        r("gait")(lambda name: call("gait", _s(name)) == 0)
        r("get_mode")(lambda: call("get_mode"))
        cfg_keys = ("period", "height", "up_height", "stride", "tilt", "sg_speed")
        r("get_config")(lambda: table(dict(zip(cfg_keys, call("get_config")))))

        @r("set_config")
        def _setcfg(t):
            cur = dict(zip(cfg_keys, call("get_config")))
            new = py(t) if lua54.lua_type(t) == "table" else {}
            for k in cfg_keys[:5]:
                if k in new:
                    cur[k] = int(new[k])
            call("set_config", *(cur[k] for k in cfg_keys[:5]))
            if "sg_speed" in new:
                call("set_walk_speed", int(new["sg_speed"]))
            return True

        r("set_servo_angle")(lambda i, deg: call("set_angle", int(i), int(round(float(deg) * 100))) == 0)
        r("set_servo_speed")(lambda i, v: call("set_speed", int(i), int(v)) == 0)
        r("set_all_servo_speed")(lambda v: call("set_all_speed", int(v)) == 0)
        r("set_servo_current")(lambda i, v: call("set_current", int(i), max(0, int(v))) == 0)
        r("get_servo_current")(lambda i: call("get_current", int(i)))
        r("flush")(lambda: call("flush") == 0)
        for kind in READ_KINDS:
            robot["read_" + kind] = (lambda k: lambda i: call("read", READ_KINDS[k], int(i)))(kind)
        r("ping")(lambda i: call("ping_servo", int(i)))
        r("set_offset")(lambda i, deg: call("set_offset", int(i), int(round(float(deg) * 100))) == 0)
        r("get_offset")(lambda i: call("get_offset", int(i)) / 100.0)
        r("reset_offsets")(lambda: call("reset_offsets") == 0)

        @r("delay_ms")
        def _delay(ms):
            end = time.monotonic() + max(0, float(ms)) / 1000.0
            while True:
                check()
                left = end - time.monotonic()
                if left <= 0:
                    return True
                time.sleep(min(0.05, left))

        for leg, n in enumerate(("fr", "fl", "rr", "rl")):
            robot["ik_" + n] = (lambda lg: lambda x, th0, z: call("ik", lg, float(x), float(th0), float(z)) == 0)(leg)

        @r("imu_read")
        def _imu():
            v = call("imu_read")
            return table(dict(zip(("ax", "ay", "az", "gx", "gy", "gz"), v))) if v else None

        r("imu_print")(lambda: call("imu_print") == 0)
        g.robot = rt.table_from({_b(k): v for k, v in robot.items()})

        # wasm.run
        def wasm_run(path, func=None):
            if lua.skills is None:
                return False
            p = _s(path)
            p = p if p.startswith("/") else "/" + p
            err = lua.skills.start(p, p.lstrip("/"), "")
            if err:
                return False
            while not lua.skills.wait(0.1):
                if lua._deadline and time.monotonic() > lua._deadline:
                    lua.skills.stop()
                    lua.skills.wait(5)
                    raise LuaTimeout("script timed out")
            return lua.skills.last_result == 0
        g.wasm = rt.table_from({b"run": wasm_run})

        # crypto
        def b64d(s):
            raw = b"".join(_b(s).split())
            raw = bytes(c for c in raw if c in b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/")
            raw += b"=" * (-len(raw) % 4)
            try:
                return base64.b64decode(raw)
            except ValueError:
                return b""
        g.crypto = rt.table_from({b"base64_decode": b64d,
                                  b"base64_encode": lambda s: base64.b64encode(_b(s) or b"")})

        # fs
        def skill_changed(path):
            if lua.registry is not None and (path.endswith(".wasm") or path.endswith(".mpxe")):
                lua.registry.rescan()

        def fs_write(path, data):
            p = _s(path)
            if not p:
                return False
            data = _b(data) or b""
            desc = "Write file '%s' (%d bytes)" % (p, len(data))
            if lua.perms.write_granted(p):
                lua.perms.action("file_write", desc, "approved", session_id=session_id)
            elif not ask("file_write", desc):
                return False
            ok, _ = lua.fs.write(p, data)
            if ok:
                skill_changed(p)
            return ok

        def fs_delete(path):
            p = _s(path)
            if not p:
                return False
            desc = "Delete file '%s'" % p
            if lua.perms.write_granted(p):
                lua.perms.action("file_delete", desc, "approved", session_id=session_id)
            elif not ask("file_delete", desc):
                return False
            ok = lua.fs.delete(p)
            if ok:
                skill_changed(p)
            return ok

        def fs_list(path=None):
            items = lua.fs.list_dir(_s(path) or "/") or []
            return table([{"name": n, "is_dir": d, "size": s} for n, d, s in items])

        def fs_info():
            total, used = lua.fs.stats()
            return table({"total": total, "used": used})

        g.fs = rt.table_from({b"read": lambda p: lua.fs.read(_s(p)), b"write": fs_write, b"delete": fs_delete,
                              b"exists": lambda p: lua.fs.exists(_s(p)), b"list": fs_list, b"info": fs_info})

        # json
        def jenc(v):
            return json.dumps(py(v), ensure_ascii=False, separators=(",", ":")).encode("utf-8")

        def jdec(s):
            try:
                return table(json.loads(_s(s)))
            except ValueError:
                return None
        g.json = rt.table_from({b"encode": jenc, b"decode": jdec})

        # display (the screen's canvas)
        disp = {
            b"width": lambda: call("disp_wh")[0],
            b"height": lambda: call("disp_wh")[1],
            b"rgb": lambda r_, g_, b_: ((int(r_) & 255) << 16) | ((int(g_) & 255) << 8) | (int(b_) & 255),
            b"clear": lambda c=0: call("disp_fill", int(c)) == 0,
            b"pixel": lambda x, y, c: call("disp_pixel", int(x), int(y), int(c)) == 0,
            b"rect": lambda x, y, w, h, c, rad=0, bd=0: call("disp_rect", int(x), int(y), int(w), int(h), int(c),
                                                            int(rad), int(bd)) == 0,
            b"circle": lambda x, y, rr, c, bd=0: call("disp_circle", int(x), int(y), int(rr), int(c), int(bd)) == 0,
            b"line": lambda a, b_, c_, d, col, wd=1: call("disp_line", int(a), int(b_), int(c_), int(d), int(col),
                                                          int(wd)) == 0,
            b"arc": lambda x, y, rr, a0, a1, c, wd=1: call("disp_arc", int(x), int(y), int(rr), int(a0), int(a1),
                                                           int(c), int(wd)) == 0,
            b"text": lambda x, y, t, c=0xFFFFFF, size=16, align=0, maxw=0: call(
                "disp_text", int(x), int(y), int(c), int(size), int(align), int(maxw), _s(t)) == 0,
            b"show": lambda hold=0: call("disp_show", int(hold)) == 0,
            b"face": lambda: call("disp_face") == 0,
        }
        g.display = rt.table_from(disp)

        # tools (the agent's)
        def tools_call(name, args=None):
            if lua.tools is None:
                return None, b"the Local brain is not running"
            a = py(args) if args is not None else {}
            ok, text = lua.tools.call(_s(name), a if isinstance(a, dict) else {})
            check()
            if not ok:
                return None, _b(text)
            try:
                return table(json.loads(text))
            except ValueError:
                return _b(text)
        g.tools = rt.table_from({b"call": tools_call,
                                 b"list": lambda: table(lua.tools.names() if lua.tools else [])})

        # what the ESP's Lua has that is not safe on Linux
        rt.execute(b"""
            io = nil; package = nil; require = nil; dofile = nil; loadfile = nil
            if os then
              local keep = { time = os.time, clock = os.clock, date = os.date, difftime = os.difftime }
              os = keep
            end
            local sethook, check = debug.sethook, __check
            __check = nil
            debug = { traceback = debug.traceback }
            __arm = function() sethook(function() check() end, "", 2000) end
        """)
        return rt, mcu

    # ── running ───────────────────────────────────────────────────────
    def run(self, script=None, path=None, timeout_ms=None, session_id=""):
        """(ok, output). One at a time; a second caller waits for the first."""
        with self._run_lock:
            return self._run(script, path, timeout_ms, session_id)

    def try_run_async(self, script=None, path=None):
        """POST /v1/lua/run {"async":true}: False when a script is already running"""
        if not self._run_lock.acquire(blocking=False):
            return False

        def go():
            try:
                self._run(script, path, None, "")
            finally:
                self._run_lock.release()
        threading.Thread(target=go, name="lua-run", daemon=True).start()
        return True

    def _run(self, script, path, timeout_ms, session_id):
        if path:
            code = self.fs.read(path)
            if code is None:
                self.last_ok, self.last_output = False, "file not found: %s" % path
                return False, self.last_output
            label = path
            timeout_ms = FILE_TIMEOUT_MS if timeout_ms is None else timeout_ms
        else:
            code = _b(script or "")
            label = "(inline)"
            timeout_ms = INLINE_TIMEOUT_MS if timeout_ms is None else timeout_ms
        out = []
        self.running, self.label = True, label
        self._deadline = time.monotonic() + timeout_ms / 1000.0 if timeout_ms else 0.0
        mcu = None
        try:
            rt, mcu = self._new_vm(out, session_id)
            rt.execute(b"__arm()")
            fn = rt.execute(b"return load(...)", code, b"=" + _b(label))
            if isinstance(fn, tuple):          # load() returned nil, message
                ok, msg = False, _s(fn[1] if len(fn) > 1 else "syntax error")
                out.append(msg)
            else:
                res = fn()
                if res is not None and not out:
                    out.append(_s(res) if not isinstance(res, tuple) else "\t".join(_s(x) for x in res))
                ok = True
            if mcu is not None:
                mcu.sync()
        except LuaTimeout:
            ok = False
            out.append("timeout: the script ran longer than %d s" % (timeout_ms // 1000))
        except lua54.LuaError as e:
            ok = False
            msg = _s(e.args[0] if e.args else e)
            out.append("timeout: the script ran longer than %d s" % (timeout_ms // 1000)
                       if "script timed out" in msg else msg)
        except Exception as e:
            ok = False
            out.append("error: %s" % e)
        finally:
            self.running = False
            self._deadline = 0.0
        text = "\n".join(out)
        if len(text) > OUTPUT_MAX:
            text = text[:OUTPUT_MAX - 3] + "..."
        self.last_ok, self.last_output = ok, text
        self.log("lua %s: %s" % (label, "ok" if ok else text[:200]))
        return ok, text
