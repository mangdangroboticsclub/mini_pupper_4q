"""claw/sandbox.py -- running a WebAssembly robot skill on the UNO Q (ABI v10).

The ESP runs a skill in WAMR on the robot (main/wasm/wasm_sandbox.cc) with the
host functions of main/sdk/wasm_host_functions.cc. Here the module runs on Linux
in wasmtime and the host functions are below, with the same names, signatures,
return codes and lifecycle:

  on_start()  then, if it called mpx_tick_every(), on_tick(period) at that period
  on_stop(reason)  0 returned, 1 trapped, 3 cancelled (stop or the watchdog)
  a 60 s default watchdog (manifest timeout_ms overrides it, 0 = no total limit; permission wait time is added back)
  one skill at a time; parameters "name=value;name=value"; per-run clock

What moves the robot goes to sketch/skill_host.cpp (claw/mcu.py): writes are
batched and sent at every point the skill could notice time passing, reads wait
for their answer. Files are the robot's (claw/fs.py), with the owner asked
before a write or a delete (claw/perms.py). Not on this robot yet: the
microphone, music and URL streaming (MPX_ERR_STATE, which a skill must already
handle: the ESP answers the same without its voice stack).
"""
import math
import struct
import threading
import time
import urllib.error
import urllib.request

import wasmtime

from claw import mpxe
from claw.mcu import McuError, SkillMcu, READ_KINDS

ABI_VERSION = 10

MPX_OK, MPX_ERR_ARG, MPX_ERR_NOT_LOCKED, MPX_ERR_NO_REPLY = 0, -1, -2, -3
MPX_ERR_READONLY, MPX_ERR_CANCELLED, MPX_ERR_STATE, MPX_ERR_BUSY = -4, -5, -6, -7
CTRL_NONE, CTRL_GAIT, CTRL_FEET, CTRL_JOINTS, CTRL_BUS = 0, 1, 2, 3, 4
INT32_MIN = -2**31

# SandboxResult (wasm_sandbox.h): /v1/skills/status result_code
R_SUCCESS, R_LOAD, R_INSTANTIATE, R_NOFUNC, R_EXEC, R_TIMEOUT = 0, 1, 2, 3, 4, 5

WATCHDOG_MS = 60000
TICK_OVERRUN_LIMIT = 3
PING_S = 0.5
BLIT_STRIP = 72          # pixels per disp_blit op (2 bytes each, under the Bridge limit)
MAX_PARAMS, MAX_PARAM_NAME = 16, 24


class Cancelled(Exception):
    pass


def parse_params(kv):
    """'speed=0.4;repeats=3' -> {'speed': 0.4, 'repeats': 3.0} (wasm_sandbox.cc set_params)"""
    out = {}
    for part in str(kv or "").replace(",", ";").split(";"):
        part = part.strip()
        if "=" not in part or len(out) >= MAX_PARAMS:
            continue
        name, val = part.split("=", 1)
        name = name.strip()[:MAX_PARAM_NAME - 1]
        try:
            out[name] = float(val.strip().split()[0]) if val.strip() else 0.0
        except (ValueError, IndexError):
            out[name] = 0.0
    return out


class _Run:
    """one skill run: its store, its link to the MCU, its flags"""

    def __init__(self, runner, path, name, params):
        self.runner = runner
        self.path = path
        self.name = name
        self.params = parse_params(params)
        self.mcu = SkillMcu(runner.mcu_call, runner.log)
        self.cancelled = threading.Event()
        self.stop_requested = False
        self.tick_period = 0
        self.tick_stop = False
        self.infinite = False
        self.control = CTRL_NONE
        self.locked = False
        self.start = time.monotonic()
        self.timeout_ms = WATCHDOG_MS
        self.extra_ms = 0
        self.trace = []
        self.output = []
        self.store = None
        self.mem = None
        self.engine = None
        self._cache = {}

    # ── helpers for the host functions ───────────────────────────────
    def millis(self):
        return int((time.monotonic() - self.start) * 1000) & 0xFFFFFFFF

    def check(self):
        if self.cancelled.is_set() or self.mcu.stop_requested:
            self.cancel()
            return True
        return False

    def cancel(self):
        if not self.cancelled.is_set():
            self.cancelled.set()
            self.tick_stop = True
            if self.engine is not None:
                self.engine.increment_epoch()          # traps a busy loop in the guest

    def allows(self, domain):
        return self.control in (CTRL_NONE, domain)

    def sleep_ms(self, ms):
        """True when the whole time passed, False when cancelled"""
        self.mcu.sync()
        end = time.monotonic() + ms / 1000.0
        while True:
            if self.check():
                return False
            left = end - time.monotonic()
            if left <= 0:
                return True
            time.sleep(min(0.05, left))

    def cached(self, key, fn):
        if key not in self._cache:
            self._cache[key] = fn()
        return self._cache[key]


class SkillRunner:
    """POST /v1/skills/run and friends: one skill at a time."""

    def __init__(self, fs, registry, mcu_call, perms, log=None, busy=None, audio_play=None, rl_running=None):
        """mcu_call(bytes) -> bytes is Bridge.call("mp_sk", ...); busy() -> reason or None (an RL
        run); audio_play(path) -> bool plays a WAV from the robot's files (voice.py), or None"""
        self.fs = fs
        self.registry = registry
        self.mcu_call = mcu_call
        self.perms = perms
        self.log = log or (lambda m: None)
        self.busy = busy or (lambda: None)
        self.audio_play = audio_play
        self.rl_running = rl_running or (lambda: False)
        self._lock = threading.Lock()
        self._run = None
        self._thread = None
        self._done = threading.Event()
        self._done.set()
        self.last_name = ""
        self.last_result = -1
        self.last_stopped = False
        self.last_error = ""
        self.listeners = []          # fn(name, result_code) when a run ends (the agent, voice)

    # ── state ─────────────────────────────────────────────────────────
    @property
    def running(self):
        return self._run is not None

    @property
    def running_name(self):
        r = self._run
        return r.name if r else ""

    @property
    def running_path(self):
        r = self._run
        return r.path if r else ""

    def status(self):
        r = self._run
        try:
            rl = bool(self.rl_running())
        except Exception:
            rl = False
        infinite = bool(r is not None and r.timeout_ms == 0)
        j = {"running": r is not None,
             "infinite_skill_running": infinite,
             "rl_policy_running": rl,
             "stop_required": infinite or rl}
        if r is not None:
            j["name"] = r.name
            j["timeout_ms"] = int(r.timeout_ms)
        if r is None and self.last_result >= 0:
            j["result"] = ("stopped" if self.last_stopped else
                           "succeeded" if self.last_result == R_SUCCESS else "failed")
            j["result_code"] = self.last_result
            if self.last_error:
                j["error"] = self.last_error
        j["safe_mode"] = False
        return j

    def wait(self, timeout_s):
        return self._done.wait(timeout_s)

    def stop(self):
        r = self._run
        if r is None:
            return False
        r.stop_requested = True
        r.cancel()
        return True

    # ── starting ──────────────────────────────────────────────────────
    def resolve(self, given):
        """what a client calls a skill -> (path, name) (http_server.cc resolve_skill_name)"""
        given = str(given or "").strip()
        if not given:
            return None, None
        path = given if given.startswith("/") else "/" + given
        name = given.lstrip("/")
        e = self.registry.by_slug(given)
        if e:
            return e["file"], e["slug"]
        if any(x["file"] == path for x in self.registry.all()):
            return path, name
        if not self.fs.exists(path) and self.fs.exists(path + ".wasm"):
            path += ".wasm"
        return path, name

    def start(self, path, name, params=""):
        """None when started, else (http status, reason)"""
        with self._lock:
            if self._run is not None:
                return 409, "a skill is already running"
            why = self.busy()
            if why:
                return 409, why
            e = self.registry.by_file(path)
            if e and not e["valid"]:
                return 422, "skill failed integrity check"
            if not self.fs.exists(path):
                return 404, "skill not installed"
            if not (path.endswith(".wasm") or path.endswith(".mpxe")):
                return 400, "only .wasm and .mpxe files run as skills"
            run = _Run(self, path, name, params)
            run.timeout_ms = int(e.get("timeout_ms", 0 if e.get("behaviour") else WATCHDOG_MS)) if e else WATCHDOG_MS
            try:
                rc = run.mcu.call("begin")
            except McuError as ex:
                return 503, "the sketch is not answering: %s" % ex
            if rc != MPX_OK:
                return 409, "the robot is busy (an RL skill or the Raspberry Pi has it)"
            self._run = run
            self._done.clear()
            self.last_name = name
            self.last_result = -1
            self.last_stopped = False
            self.last_error = ""
            self._thread = threading.Thread(target=self._thread_main, args=(run,), name="skill", daemon=True)
            self._thread.start()
            self.log("skill '%s' started" % name)
            return None

    def start_movement(self, movement):
        e = self.registry.by_gait(movement)
        if not e:
            return 404, "no such movement"
        return self.start(e["file"], e["slug"])

    # ── the run ───────────────────────────────────────────────────────
    def _thread_main(self, run):
        result = R_EXEC
        hb_stop = threading.Event()

        def heartbeat():
            while not hb_stop.wait(PING_S):
                try:
                    run.mcu.call("ping")
                except McuError:
                    pass
                if run.mcu.stop_requested:
                    run.cancel()

        hb = threading.Thread(target=heartbeat, name="skill-ping", daemon=True)
        hb.start()
        watchdog_fired = [False]

        def watchdog():
            budget = run.timeout_ms
            if budget <= 0:
                return                      # manifest timeout_ms = 0: no total watchdog
            while not run.finished.wait(0.05):
                if run.extra_ms:
                    budget += run.extra_ms
                    run.extra_ms = 0
                if (time.monotonic() - run.start) * 1000 > budget:
                    watchdog_fired[0] = True
                    self.log("skill '%s' exceeded the %d s watchdog: stopping it" % (run.name, budget // 1000))
                    run.cancel()
                    return

        run.finished = threading.Event()
        wd = threading.Thread(target=watchdog, name="skill-watchdog", daemon=True)
        try:
            result = self._execute(run, wd)
            if watchdog_fired[0]:
                result = R_TIMEOUT
        except Exception as ex:                          # never leave the robot locked
            run.output.append("host error: %s" % ex)
            self.log("skill '%s': %s" % (run.name, ex))
            result = R_EXEC
        finally:
            run.finished.set()
            hb_stop.set()
            try:
                run.mcu.sync()
            except McuError:
                run.mcu.drop_queue()
            try:
                run.mcu.call("end")
            except McuError as ex:
                self.log("skill '%s': could not end the run on the sketch (%s); its deadman will" % (run.name, ex))
            self.last_result = result
            self.last_stopped = run.stop_requested
            if result != R_SUCCESS and not self.last_error:
                self.last_error = run.output[-1] if run.output else ""
            self._run = None
            self._done.set()
            self.log("skill '%s' completed with result=%d" % (run.name, result))
            for fn in list(self.listeners):
                try:
                    fn(run.name, result)
                except Exception:
                    pass

    def _execute(self, run, wd):
        try:
            wasm = self.registry.load_plain(run.path)
        except (mpxe.MpxeError, ValueError) as ex:
            self.last_error = str(ex)
            return R_LOAD
        cfg = wasmtime.Config()
        cfg.epoch_interruption = True
        engine = wasmtime.Engine(cfg)   # Engine takes ownership of its Config: fresh config per run
        run.engine = engine
        try:
            module = wasmtime.Module(engine, bytes(wasm))
        except wasmtime.WasmtimeError as ex:
            self.last_error = "not loadable WebAssembly: %s" % str(ex).splitlines()[0]
            return R_LOAD
        store = wasmtime.Store(engine)
        store.set_epoch_deadline(1)
        run.store = store
        linker = wasmtime.Linker(engine)
        _define_host(linker, run, self)
        try:
            linker.define_unknown_imports_as_traps(module)
            instance = linker.instantiate(store, module)
        except (wasmtime.WasmtimeError, wasmtime.Trap) as ex:
            self.last_error = "instantiate failed: %s" % str(ex).splitlines()[0]
            return R_INSTANTIATE
        exports = instance.exports(store)
        mem = exports.get("memory") if hasattr(exports, "get") else None
        run.mem = mem if isinstance(mem, wasmtime.Memory) else None
        fn = _export(exports, "on_start") or _export(exports, "_start")
        if fn is None:
            self.last_error = "the skill exports no on_start()"
            return R_NOFUNC
        wd.start()
        run.start = time.monotonic()
        exec_ok = self._call(run, fn)
        if exec_ok and not run.cancelled.is_set() and run.tick_period > 0:
            self._tick_loop(run, exports)
        run.mcu.sync() if not run.cancelled.is_set() else None
        reason = 1 if not exec_ok else (3 if run.cancelled.is_set() else 0)
        stop_fn = _export(exports, "on_stop")
        if stop_fn is not None:
            run.cancelled_for_stop = run.cancelled.is_set()
            run.cancelled.clear()                       # on_stop may still talk to the robot
            run.mcu.stop_requested = False
            store.set_epoch_deadline(1)
            t = threading.Timer(2.0, engine.increment_epoch)   # but not for ever
            t.start()
            try:
                self._call(run, stop_fn, reason)
                run.mcu.sync()
            except McuError:
                pass
            finally:
                t.cancel()
            if run.cancelled_for_stop:
                run.cancelled.set()
        if not exec_ok:
            return R_EXEC
        return R_SUCCESS

    def _call(self, run, fn, *args):
        """True when fn returned; False when it trapped (or was cancelled mid-instruction)"""
        try:
            run.store.set_epoch_deadline(1)
            fn(run.store, *args)
            run.mcu.sync()
            return True
        except Cancelled:
            return False
        except wasmtime.Trap as ex:
            if not run.cancelled.is_set():
                msg = str(ex).splitlines()[0] if str(ex) else "trap"
                run.output.append("trapped: %s" % msg)
                self.last_error = "the skill trapped: %s" % msg
            return False
        except wasmtime.WasmtimeError as ex:
            run.output.append(str(ex).splitlines()[0] if str(ex) else "error")
            return False
        except McuError as ex:
            run.output.append(str(ex))
            self.last_error = str(ex)
            return False

    def _tick_loop(self, run, exports):
        fn = _export(exports, "on_tick")
        if fn is None:
            self.log("skill '%s' asked for a tick but exports no on_tick()" % run.name)
            return
        period = run.tick_period
        nxt = run.start + period / 1000.0
        overruns = 0
        while not run.tick_stop and not run.check():
            now = time.monotonic()
            if nxt > now:
                time.sleep(min(nxt - now, 0.05))
                continue
            if not self._call(run, fn, period):
                break
            nxt += period / 1000.0
            after = time.monotonic()
            if (after - nxt) * 1000 > period:
                overruns += 1
                if overruns >= TICK_OVERRUN_LIMIT:
                    self.log("skill '%s': on_tick() overran its %d ms period %d times: stopping the loop"
                             % (run.name, period, overruns))
                    break
                nxt = after + period / 1000.0
            else:
                overruns = 0


def _export(exports, name):
    try:
        f = exports[name]
    except (KeyError, IndexError, wasmtime.WasmtimeError):
        return None
    return f if isinstance(f, wasmtime.Func) else None


# ══ the host functions (wasm_host_functions.h NATIVE_SYMBOLS) ══════════

def _define_host(linker, run, runner):
    I, F = wasmtime.ValType.i32(), wasmtime.ValType.f32()

    def ty(sig):
        params, res = sig[1:].split(")")
        conv = lambda c: F if c == "f" else I
        return wasmtime.FuncType([conv(c) for c in params], [conv(c) for c in res])

    def mem(caller):
        m = caller.get("memory")
        if not isinstance(m, wasmtime.Memory):
            m = run.mem
        return m

    def rd(caller, ptr, n):
        if ptr <= 0 or n < 0:
            return None
        m = mem(caller)
        if m is None or ptr + n > m.data_len(caller):
            return None
        return bytes(m.read(caller, ptr, ptr + n))

    def wr(caller, ptr, data):
        m = mem(caller)
        if m is None or ptr <= 0 or ptr + len(data) > m.data_len(caller):
            return False
        m.write(caller, data, ptr)
        return True

    def cstr(caller, ptr, limit=4096):
        if ptr <= 0:
            return None
        m = mem(caller)
        if m is None:
            return None
        end = min(m.data_len(caller), ptr + limit)
        if ptr >= end:
            return None
        raw = bytes(m.read(caller, ptr, end))
        return raw.split(b"\0", 1)[0].decode("utf-8", "replace")

    mcu = run.mcu
    table = {}

    def host(name, sig):
        def deco(fn):
            table[name] = (sig, fn)
            return fn
        return deco

    def cancelled(code=MPX_ERR_CANCELLED):
        return code if run.check() else None

    # ── ABI / SDK ──
    host("mpx_abi_version", "()i")(lambda c: ABI_VERSION)

    # C library builtins that clang emits as `env` imports (ESP's WAMR provides these automatically).
    # Bounds-checked against linear memory; memcpy/memmove share memmove semantics.
    def _str_len(c, p, cap=65536):
        m = mem(c)
        if m is None or p <= 0 or p >= m.data_len(c):
            return None
        n, size = 0, m.data_len(c)
        while n < cap:
            step = min(256, cap - n, size - (p + n))
            if step <= 0:
                break
            chunk = bytes(m.read(c, p + n, p + n + step))
            if not chunk:
                break
            z = chunk.find(0)
            if z >= 0:
                return n + z
            n += len(chunk)
            if p + n >= size:
                break
        return n

    @host("strlen", "(i)i")
    def _libc_strlen(c, p):
        n = _str_len(c, p)
        return n if n is not None else 0

    @host("memcpy", "(iii)i")
    def _libc_memcpy(c, dst, src, n):
        if n <= 0:
            return dst
        b = rd(c, src, min(n, 16 * 1024 * 1024))
        if b is not None:
            wr(c, dst, b)
        return dst

    host("memmove", "(iii)i")(table["memcpy"][1])

    @host("memset", "(iii)i")
    def _libc_memset(c, dst, val, n):
        n = max(0, min(n, 16 * 1024 * 1024))
        pos = 0
        byte = bytes([val & 0xFF]) * 65536
        while pos < n:
            chunk = byte if n - pos >= 65536 else byte[:n - pos]
            if not wr(c, dst + pos, chunk):
                break
            pos += len(chunk)
        return dst

    @host("memcmp", "(iii)i")
    def _libc_memcmp(c, a, b, n):
        n = max(0, min(n, 16 * 1024 * 1024))
        pos = 0
        while pos < n:
            k = min(4096, n - pos)
            ba, bb = rd(c, a + pos, k), rd(c, b + pos, k)
            if ba is None or bb is None:
                return -1
            if ba != bb:
                for x, y in zip(ba, bb):
                    if x != y:
                        return x - y
            pos += k
        return 0

    @host("strcmp", "(ii)i")
    def _libc_strcmp(c, a, b):
        na, nb = _str_len(c, a), _str_len(c, b)
        if na is None or nb is None:
            return 0
        ra, rb = rd(c, a, na), rd(c, b, nb)
        if ra == rb:
            return 0
        for x, y in zip(ra, rb):
            if x != y:
                return x - y
        return (na - nb) if len(ra) == na and len(rb) == nb else 0

    @host("strncmp", "(iii)i")
    def _libc_strncmp(c, a, b, n):
        if n <= 0:
            return 0
        na, nb = _str_len(c, a, n), _str_len(c, b, n)
        la = min(n, na) if na is not None else 0
        lb = min(n, nb) if nb is not None else 0
        ra, rb = rd(c, a, la) or b"", rd(c, b, lb) or b""
        for i in range(min(len(ra), len(rb))):
            if ra[i] != rb[i]:
                return ra[i] - rb[i]
        return 0 if (len(ra) == len(rb) and la == lb) else (1 if len(ra) > len(rb) else -1)

    @host("strcpy", "(ii)i")
    def _libc_strcpy(c, dst, src):
        n = _str_len(c, src)
        b = rd(c, src, n + 1) if n is not None else None
        if b is not None:
            wr(c, dst, b)
        return dst

    @host("strncpy", "(iii)i")
    def _libc_strncpy(c, dst, src, n):
        n = max(0, min(n, 16 * 1024 * 1024))
        if n == 0:
            return dst
        sl = _str_len(c, src, n)
        cnt = min(n, sl) if sl is not None else n
        b = rd(c, src, cnt)
        if b is not None:
            pad = b"\0" * (n - len(b))
            wr(c, dst, b + pad)
        return dst

    @host("print", "($i)i")
    def _print(c, ptr, n):
        if run.check():
            return -1
        if n <= 0 or ptr == 0:
            return -1
        b = rd(c, ptr, min(n, 4096))
        if b is None:
            return -1
        text = b.split(b"\0", 1)[0].decode("utf-8", "replace")
        run.output.append(text)
        del run.output[:-50]
        runner.log("skill '%s': %s" % (run.name, text))
        return 0

    # ── robot: gait ──
    @host("robot_gait", "($)i")
    def _gait(c, p):
        if run.check():
            return -1
        name = cstr(c, p, 64)
        if not name:
            return -1
        if not run.allows(CTRL_GAIT):
            return MPX_ERR_BUSY
        return mcu.call("gait", name)

    host("robot_get_mode", "()i")(lambda c: mcu.call("get_mode"))

    @host("robot_set_body_pose", "(fff)i")
    def _pose(c, r, p, y):
        if run.check():
            return MPX_ERR_CANCELLED
        if not run.allows(CTRL_GAIT):
            return MPX_ERR_BUSY
        mcu.queue("body_pose", r, p, y)
        return 0

    @host("robot_set_attitude_speed", "(i)i")
    def _atts(c, dps):
        if run.check():
            return -1
        mcu.queue("att_speed", float(dps))
        return 0

    @host("robot_set_attitude_speed_xyz", "(iii)i")
    def _attsx(c, a, b, d):
        if run.check():
            return -1
        mcu.queue("att_speed_xyz", float(a), float(b), float(d))
        return 0

    # ── robot: configuration ──
    @host("robot_set_config", "(iiiii)i")
    def _setcfg(c, period, height, up, stride, tilt):
        mcu.queue("set_config", period, height, up, stride, tilt)
        return 0

    def cfg_field(i):
        return lambda c: mcu.call("get_config")[i]
    for i, n in enumerate(("period", "height", "up_height", "stride", "tilt")):
        host("robot_get_" + n, "()i")(cfg_field(i))

    # ── robot: low-level servo ──
    def ok_id(i):
        return 1 <= i <= 12

    @host("robot_set_servo_angle", "(ii)i")
    def _angle(c, i, cdeg):
        if not ok_id(i):
            return -1
        if not run.allows(CTRL_JOINTS):
            return MPX_ERR_BUSY
        mcu.queue("set_angle", i, cdeg)
        return 0

    @host("robot_flush", "()i")
    def _flush(c):
        mcu.queue("flush")
        return 0

    @host("robot_set_servo_speed", "(ii)i")
    def _sspeed(c, i, v):
        if not ok_id(i):
            return -1
        mcu.queue("set_speed", i, v & 0xFFFF)
        return 0

    @host("robot_set_servo_current", "(ii)i")
    def _scur(c, i, ma):
        if not ok_id(i):
            return -1
        mcu.queue("set_current", i, max(0, ma) & 0xFFFF)
        return 0

    host("robot_get_servo_current", "(i)i")(lambda c, i: mcu.call("get_current", i) if ok_id(i) else 0)

    def reader(kind, bad=-1):
        return lambda c, i: mcu.call("read", READ_KINDS[kind], i) if ok_id(i) else bad
    for k in ("position", "speed", "load", "voltage", "temperature", "moving", "current"):
        host("robot_read_" + k, "(i)i")(reader(k))
    host("robot_read_angle_cdeg", "(i)i")(reader("angle_cdeg", INT32_MIN))

    @host("robot_set_offset", "(ii)i")
    def _soff(c, i, cdeg):
        if not ok_id(i):
            return -1
        mcu.queue("set_offset", i, cdeg)
        return 0

    host("robot_get_offset", "(i)i")(lambda c, i: mcu.call("get_offset", i) if ok_id(i) else 0)
    host("robot_ping_servo", "(i)i")(lambda c, i: mcu.call("ping_servo", i) if ok_id(i) else -1)

    @host("robot_delay_ms", "(i)i")
    def _delay(c, ms):
        if ms <= 0:
            return 0
        return 0 if run.sleep_ms(ms) else -1

    def ik(leg):
        def f(c, x, th0, z):
            if run.check():
                return MPX_ERR_CANCELLED
            if not run.allows(CTRL_FEET):
                return MPX_ERR_BUSY
            mcu.queue("ik", leg, x, th0, z)
            return MPX_OK
        return f
    for leg, n in enumerate(("fr", "fl", "rr", "rl")):
        host("robot_ik_" + n, "(fff)i")(ik(leg))

    @host("robot_imu_read", "(i)i")
    def _imu(c, ptr):
        if run.check() or ptr == 0:
            return -1
        v = mcu.call("imu_read")
        return 0 if v and wr(c, ptr, struct.pack("<6f", *v)) else -1

    @host("robot_imu_print", "()i")
    def _imup(c):
        if run.check():
            return -1
        mcu.call("imu_print")
        return 0

    # ── SDK v2 servo bus ──
    @host("servo_lock", "()i")
    def _lock(c):
        if run.check():
            return MPX_ERR_CANCELLED
        rc = mcu.call("lock")
        run.locked = run.locked or rc == MPX_OK
        return rc

    @host("servo_unlock", "()i")
    def _unlock(c):
        if run.check():
            return MPX_ERR_CANCELLED
        mcu.call("unlock")
        run.locked = False
        return MPX_OK

    @host("servo_is_locked", "()i")
    def _islocked(c):
        if run.check():
            return MPX_ERR_CANCELLED
        v = mcu.call("is_locked")
        run.locked = bool(v == 1)
        return v

    @host("servo_set_gain", "(iif)i")
    def _sgain(c, i, p, v):
        return MPX_ERR_CANCELLED if run.check() else mcu.call("set_gain", i, p, v)

    @host("servo_get_gain", "(iii)i")
    def _ggain(c, i, p, out):
        if run.check():
            return MPX_ERR_CANCELLED
        rc, v = mcu.call("get_gain", i, p)
        if rc == MPX_OK and not wr(c, out, struct.pack("<f", v)):
            return MPX_ERR_ARG
        return rc

    host("servo_save_config", "(i)i")(lambda c, i: MPX_ERR_CANCELLED if run.check() else mcu.call("save_config", i))
    host("servo_restore_config", "(i)i")(lambda c, i: MPX_ERR_CANCELLED if run.check() else mcu.call("restore_config", i))

    @host("servo_stage", "(iffff)i")
    def _stage(c, i, q, tau, kp, kd):
        if run.check():
            return MPX_ERR_CANCELLED
        if not ok_id(i):
            return MPX_ERR_ARG
        if not run.locked:
            return MPX_ERR_NOT_LOCKED
        mcu.queue("stage", i, q, tau, kp, kd)
        return MPX_OK

    @host("servo_commit", "()i")
    def _commit(c):
        if run.check():
            return MPX_ERR_CANCELLED
        if not run.locked:
            return MPX_ERR_NOT_LOCKED
        mcu.queue("commit")
        mcu.sync()
        return MPX_OK

    @host("servo_write_all", "(ii)i")
    def _wall(c, ptr, n):
        if run.check():
            return MPX_ERR_CANCELLED
        if n < 1 or n > 12:
            return MPX_ERR_ARG
        if not run.locked:
            return MPX_ERR_NOT_LOCKED
        b = rd(c, ptr, n * 16)
        if b is None:
            return MPX_ERR_ARG
        for k in range(n):
            q, tau, kp, kd = struct.unpack_from("<4f", b, k * 16)
            mcu.queue("stage", k + 1, q, tau, kp, kd)
        return mcu.call("commit")

    @host("servo_read_all", "(i)i")
    def _rall(c, ptr):
        if run.check():
            return MPX_ERR_CANCELLED
        a = mcu.call("servo_read6", 1)
        b = mcu.call("servo_read6", 7)
        return MPX_OK if a and b and wr(c, ptr, struct.pack("<48f", *(tuple(a) + tuple(b)))) else MPX_ERR_ARG

    @host("servo_read", "(ii)i")
    def _rone(c, i, ptr):
        if run.check():
            return MPX_ERR_CANCELLED
        if not ok_id(i):
            return MPX_ERR_ARG
        v = mcu.call("servo_read", i)
        return MPX_OK if v and wr(c, ptr, struct.pack("<4f", *v)) else MPX_ERR_ARG

    host("servo_poll", "()i")(lambda c: MPX_ERR_CANCELLED if run.check() else mcu.call("poll"))
    host("servo_direct", "(iiff)i")(lambda c, i, m, q, t: MPX_ERR_CANCELLED if run.check()
                                     else (mcu.call("direct", i, m, q, t) if ok_id(i) else MPX_ERR_ARG))
    host("servo_scan", "()i")(lambda c: MPX_ERR_CANCELLED if run.check() else mcu.call("scan"))

    # ── ABI v3: control domains, clock, drive, feet ──
    @host("mpx_control_take", "(i)i")
    def _take(c, d):
        if run.check():
            return MPX_ERR_CANCELLED
        if d < CTRL_GAIT or d > CTRL_BUS:
            return MPX_ERR_ARG
        if run.control not in (CTRL_NONE, d):
            return MPX_ERR_BUSY
        run.control = d
        mcu.queue("control", d)
        return MPX_OK

    @host("mpx_control_release", "()i")
    def _release(c):
        run.control = CTRL_NONE
        mcu.queue("control", 0)
        return MPX_OK

    host("mpx_control_owner", "()i")(lambda c: run.control)
    host("mpx_millis", "()i")(lambda c: struct.unpack("<i", struct.pack("<I", run.millis()))[0])

    @host("mpx_sleep_until", "(i)i")
    def _sleep_until(c, t):
        left = t - run.millis()
        if left <= 0:
            return MPX_ERR_CANCELLED if run.check() else MPX_OK
        return MPX_OK if run.sleep_ms(left) else MPX_ERR_CANCELLED

    @host("mpx_drive", "(fff)i")
    def _drive(c, f, s, t):
        if run.check():
            return MPX_ERR_CANCELLED
        if not run.allows(CTRL_GAIT):
            return MPX_ERR_BUSY
        mcu.queue("drive", f, s, t)
        return MPX_OK

    @host("mpx_drive_stop", "()i")
    def _dstop(c):
        mcu.queue("drive_stop")
        return MPX_OK

    @host("mpx_set_walk_speed", "(i)i")
    def _wspeed(c, v):
        if run.check():
            return MPX_ERR_CANCELLED
        mcu.queue("set_walk_speed", v)
        return MPX_OK

    host("mpx_get_walk_speed", "()i")(lambda c: mcu.call("get_walk_speed"))

    @host("mpx_foot", "(ifff)i")
    def _foot(c, leg, x, th0, z):
        if run.check():
            return MPX_ERR_CANCELLED
        if not run.allows(CTRL_FEET):
            return MPX_ERR_BUSY
        if leg < 0 or leg > 3:
            return MPX_ERR_ARG
        mcu.queue("ik", leg, x, th0, z)
        return MPX_OK

    @host("mpx_set_all_servo_speed", "(i)i")
    def _allspeed(c, v):
        if run.check():
            return MPX_ERR_CANCELLED
        if v < 0 or v > 2047:
            return MPX_ERR_ARG
        mcu.queue("set_all_speed", v)
        return MPX_OK

    @host("mpx_reset_offsets", "()i")
    def _roff(c):
        if run.check():
            return MPX_ERR_CANCELLED
        mcu.queue("reset_offsets")
        return MPX_OK

    host("mpx_read_temperature_c", "(i)f")(lambda c, i: mcu.call("temp_c", i) if ok_id(i) else -1.0)
    host("mpx_board_scale_dd", "()f")(lambda c: run.cached("scale", lambda: mcu.call("scale_dd")))

    @host("mpx_param_f", "($f)f")
    def _pf(c, p, fb):
        n = cstr(c, p, MAX_PARAM_NAME) if p else None
        return run.params.get(n, fb) if n is not None else fb

    @host("mpx_param_i", "($i)i")
    def _pi(c, p, fb):
        n = cstr(c, p, MAX_PARAM_NAME) if p else None
        if n is None or n not in run.params:
            return fb
        v = run.params[n]
        return int(max(-2**31, min(2**31 - 1, v))) if math.isfinite(v) else fb

    # ── ABI v4: overlays, the tick loop, traces ──
    @host("mpx_overlay", "(if)i")
    def _ov(c, i, d):
        if run.check():
            return MPX_ERR_CANCELLED
        if not ok_id(i):
            return MPX_ERR_ARG
        mcu.queue("overlay", i, d)
        return MPX_OK

    host("mpx_overlay_get", "(i)f")(lambda c, i: mcu.call("overlay_get", i) if ok_id(i) else 0.0)

    @host("mpx_overlay_clear", "()i")
    def _ovc(c):
        mcu.queue("overlay_clear")
        return MPX_OK

    @host("mpx_tick_every", "(i)i")
    def _tick(c, period):
        if run.check():
            return MPX_ERR_CANCELLED
        if period < 0:
            return MPX_ERR_ARG
        run.tick_period = 0 if period == 0 else max(10, min(1000, period))
        return MPX_OK

    @host("mpx_tick_stop", "()i")
    def _tstop(c):
        run.tick_stop = True
        return MPX_OK

    @host("mpx_trace", "($f)i")
    def _trace(c, p, v):
        n = cstr(c, p, 32) if p else None
        if not n:
            return MPX_ERR_ARG
        run.trace.append((run.millis(), n, v))
        del run.trace[:-512]
        return MPX_OK

    # ── ABI v6: the display ──
    host("display_width", "()i")(lambda c: run.cached("wh", lambda: mcu.call("disp_wh"))[0])
    host("display_height", "()i")(lambda c: run.cached("wh", lambda: mcu.call("disp_wh"))[1])
    host("display_rgb", "(iii)i")(lambda c, r, g, b: ((r & 0xFF) << 16) | ((g & 0xFF) << 8) | (b & 0xFF))

    def draw(op, sig):
        def f(c, *a):
            if run.check():
                return MPX_ERR_CANCELLED
            mcu.queue(op, *a)
            return MPX_OK
        host(*sig)(f)
    draw("disp_fill", ("display_clear", "(i)i"))
    draw("disp_pixel", ("display_pixel", "(iii)i"))
    draw("disp_rect", ("display_rect", "(iiiiiii)i"))
    draw("disp_circle", ("display_circle", "(iiiii)i"))
    draw("disp_line", ("display_line", "(iiiiii)i"))
    draw("disp_arc", ("display_arc", "(iiiiiii)i"))

    @host("display_text", "(ii$iiii)i")
    def _text(c, x, y, p, color, size, align, maxw):
        if run.check():
            return MPX_ERR_CANCELLED
        t = cstr(c, p, 256)
        if t is None:
            return MPX_ERR_ARG
        mcu.queue("disp_text", x, y, color, size, align, maxw, t)
        return MPX_OK

    @host("display_blit", "(iiiiii)i")
    def _blit(c, x, y, w, h, ptr, n):
        if run.check():
            return MPX_ERR_CANCELLED
        if w < 1 or h < 1 or w > 4096 or h > 4096 or n < w * h * 2:
            return MPX_ERR_ARG
        data = rd(c, ptr, w * h * 2)
        if data is None:
            return MPX_ERR_ARG
        for row in range(h):
            for col in range(0, w, BLIT_STRIP):
                cw = min(BLIT_STRIP, w - col)
                off = (row * w + col) * 2
                mcu.queue("disp_blit", x + col, y + row, cw, 1, data[off:off + cw * 2])
        mcu.sync()
        return MPX_OK

    @host("display_show", "(i)i")
    def _show(c, hold):
        mcu.queue("disp_show", hold)
        mcu.sync()
        return MPX_OK

    host("display_face", "()i")(lambda c: mcu.call("disp_face"))

    @host("display_show_text", "($)i")
    def _stext(c, p):
        t = cstr(c, p, 256)
        return MPX_ERR_ARG if t is None else mcu.call("disp_show_text", t)

    @host("display_show_emotion", "($)i")
    def _emo(c, p):
        t = cstr(c, p, 64)
        return MPX_ERR_ARG if t is None else mcu.call("disp_emotion", t)

    host("display_set_colors", "(ii)i")(lambda c, bg, eyes: mcu.call("disp_colors", bg, eyes))
    host("display_set_brightness", "(i)i")(lambda c, p: mcu.call("disp_brightness", max(0, min(100, p))))

    # ── ABI v6: files ──
    def ask(kind, desc):
        t0 = time.monotonic()
        ok = runner.perms.request(kind, desc, 60000) if runner.perms else False
        run.extra_ms += int((time.monotonic() - t0) * 1000)
        return ok

    @host("fs_read", "($ii)i")
    def _fsr(c, p, buf, cap):
        if run.check():
            return MPX_ERR_CANCELLED
        path = cstr(c, p, 256)
        if not path or cap < 0 or not runner.fs.exists(path):
            return MPX_ERR_ARG
        data = runner.fs.read(path) or b""
        if data and cap > 0:
            if not wr(c, buf, data[:cap]):
                return MPX_ERR_ARG
        return len(data)

    @host("fs_write", "($ii)i")
    def _fsw(c, p, ptr, n):
        if run.check():
            return MPX_ERR_CANCELLED
        path = cstr(c, p, 256)
        if not path or n < 0:
            return MPX_ERR_ARG
        data = b""
        if n > 0:
            data = rd(c, ptr, n)
            if data is None:
                return MPX_ERR_ARG
        if not runner.perms.write_granted(path) and not ask("file_write", "Write file '%s' (%d bytes)" % (path, n)):
            return MPX_ERR_ARG
        ok, _ = runner.fs.write(path, data)
        if ok and (path.endswith(".wasm") or path.endswith(".mpxe")):
            runner.registry.rescan()
        return MPX_OK if ok else MPX_ERR_ARG

    @host("fs_delete", "($)i")
    def _fsd(c, p):
        if run.check():
            return MPX_ERR_CANCELLED
        path = cstr(c, p, 256)
        if not path:
            return MPX_ERR_ARG
        if not runner.perms.write_granted(path) and not ask("file_delete", "Delete file '%s'" % path):
            return MPX_ERR_ARG
        ok = runner.fs.delete(path)
        if ok and (path.endswith(".wasm") or path.endswith(".mpxe")):
            runner.registry.rescan()
        return MPX_OK if ok else MPX_ERR_ARG

    host("fs_exists", "($)i")(lambda c, p: 1 if (cstr(c, p, 256) and runner.fs.exists(cstr(c, p, 256))) else 0)

    @host("fs_list", "($ii)i")
    def _fsl(c, p, buf, cap):
        if run.check():
            return MPX_ERR_CANCELLED
        d = (cstr(c, p, 256) if p else None) or "/"
        if buf == 0 or cap <= 0:
            return MPX_ERR_ARG
        items = runner.fs.list_dir(d)
        if items is None:
            return MPX_ERR_ARG
        text = "".join("%s\t%d\t%s\n" % (n, s, "d" if isd else "f") for n, isd, s in items).encode("utf-8")
        if len(text) > cap:
            return MPX_ERR_ARG
        if not wr(c, buf, text + (b"\0" if len(text) < cap else b"")):
            return MPX_ERR_ARG
        return len(text)

    @host("fs_info", "(i)i")
    def _fsi(c, ptr):
        total, used = runner.fs.stats()
        return MPX_OK if wr(c, ptr, struct.pack("<ii", min(total, 2**31 - 1), min(used, 2**31 - 1))) else MPX_ERR_ARG

    # ── ABI v6/v8: music and audio ──
    host("music_play", "($ii)i")(lambda c, w, t, cap: MPX_ERR_STATE)
    host("music_stop", "()i")(lambda c: MPX_ERR_STATE)

    @host("mpx_audio_play_file", "($)i")
    def _play(c, p):
        if run.check():
            return MPX_ERR_CANCELLED
        path = cstr(c, p, 256)
        if not path or not runner.fs.exists(path):
            return MPX_ERR_ARG
        if runner.audio_play is None:
            return MPX_ERR_STATE
        try:
            return MPX_OK if runner.audio_play(runner.fs.real(path)) else MPX_ERR_STATE
        except Exception:
            return MPX_ERR_STATE

    @host("mpx_audio_stream_url", "($)i")
    def _stream(c, p):
        if run.check():
            return MPX_ERR_CANCELLED
        u = (cstr(c, p, 1024) or "").lower()
        if not (u.startswith("http://") or u.startswith("https://")):
            return MPX_ERR_ARG
        return MPX_ERR_STATE

    # ── ABI v9: internet APIs ──
    def http(c, method, up, bp, resp, cap):
        if run.check():
            return MPX_ERR_CANCELLED
        url = cstr(c, up, 2048) or ""
        if not (url.lower().startswith("http://") or url.lower().startswith("https://")):
            return MPX_ERR_ARG
        if resp == 0 or cap <= 0 or rd(c, resp, cap) is None:
            return MPX_ERR_ARG
        wr(c, resp, b"\0")
        body = (cstr(c, bp, 65536) or "").encode("utf-8") if bp else None
        req = urllib.request.Request(url, data=body if method == "POST" else None, method=method)
        if method == "POST":
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                status, data = r.status, r.read(cap - 1)
        except urllib.error.HTTPError as e:
            status, data = e.code, (e.read(cap - 1) if e.fp else b"")
        except Exception:
            return MPX_ERR_STATE
        if run.check():
            return MPX_ERR_CANCELLED
        wr(c, resp, data[:cap - 1] + b"\0")
        return status

    host("mpx_http_get", "($ii)i")(lambda c, u, r, cap: http(c, "GET", u, 0, r, cap))
    host("mpx_http_post", "($$ii)i")(lambda c, u, b, r, cap: http(c, "POST", u, b, r, cap))

    # ── ABI v10: on-device RL policy control (runs on the MCU policy runner via skill_host opcodes) ──
    # Policy started with mpx_rl_start is marked skill-owned on the MCU and stopped in skill teardown
    # (end_run -> stop_skill_policy), before servo gains are restored and the skill bus is released.

    @host("mpx_rl_select", "($)i")
    def _rl_select(c, p):
        if run.check():
            return MPX_ERR_CANCELLED
        s = cstr(c, p, 48)
        return mcu.call("rl_select", s) if s else MPX_ERR_ARG

    @host("mpx_rl_start", "(ff)i")
    def _rl_start(c, seconds, hold_s):
        if run.check():
            return MPX_ERR_CANCELLED
        return mcu.call("rl_start", seconds, hold_s)

    @host("mpx_rl_cmd", "(fff)i")
    def _rl_cmd(c, vx, vy, wz):
        if run.check():
            return MPX_ERR_CANCELLED
        return mcu.call("rl_cmd", vx, vy, wz)

    # stop and status are never skipped on cancel: teardown and on_stop use them to unwind.
    host("mpx_rl_stop", "()i")(lambda c: mcu.call("rl_stop"))
    host("mpx_rl_status", "()i")(lambda c: mcu.call("rl_status"))

    # ── robot state ──
    @host("robot_get_config", "(i)i")
    def _gcfg(c, ptr):
        v = mcu.call("get_config")
        return MPX_OK if v and wr(c, ptr, struct.pack("<6i", *v)) else MPX_ERR_ARG

    @host("robot_get_gait", "(ii)i")
    def _ggait(c, buf, cap):
        name = (mcu.call("get_gait") or "none").encode("utf-8")
        if buf == 0 or cap < len(name):
            return MPX_ERR_ARG
        if not wr(c, buf, name + (b"\0" if cap > len(name) else b"")):
            return MPX_ERR_ARG
        return len(name)

    # ── ABI v7: the microphone (not on this robot yet) ──
    host("mpx_mic_start", "(i)i")(lambda c, r: MPX_ERR_CANCELLED if run.check() else MPX_ERR_STATE)
    host("mpx_mic_read", "(ii)i")(lambda c, p, n: MPX_ERR_CANCELLED if run.check() else MPX_ERR_STATE)
    host("mpx_mic_stop", "()i")(lambda c: MPX_OK)

    # register: a cancelled run's robot calls are skipped by raising Cancelled after the check
    for name, (sig, fn) in table.items():
        linker.define_func("env", name, ty(sig), _guard(run, name, fn, sig), access_caller=True)


def _guard(run, name, fn, sig):
    """an McuError inside a host function ends the run (the sketch stopped answering)"""
    res = sig.split(")")[1]

    def wrapped(caller, *args):
        try:
            v = fn(caller, *args)
        except McuError as ex:
            run.output.append("%s: %s" % (name, ex))
            run.cancel()
            raise Cancelled(str(ex))
        if res == "f":
            try:
                return float(v)
            except (TypeError, ValueError):
                return 0.0
        try:
            return int(v) if v is not None else MPX_ERR_STATE
        except (TypeError, ValueError):
            return MPX_ERR_STATE
    return wrapped
