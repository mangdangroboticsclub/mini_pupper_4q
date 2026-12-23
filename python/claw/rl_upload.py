"""claw/rl_upload.py -- an uploaded RL walk ("custom") on the UNO Q: `mpx rl upload`, `mpx rl use custom`,
`mpx rl remove`, and the Store's RL install (they all POST /v1/policy/upload).

On the ESP the robot keeps the .mpxp on its flash and loads it as "custom". The UNO Q's MCU has no files and
runs no networks (python/policy_net.py runs them), so here:
  * the full file is kept in the robot's files (/rl/custom.mpxp) and its network is added to policy_net;
  * the MCU gets the file without its weights (the same strip as tools/port_from_esp.py's built-ins), in RAM, as
    the slot "custom" (sketch.ino mp_pol_*, policy_run.cpp hook_custom_policy);
  * then POST /v1/policy {"action":"policy","name":"custom"} selects and self-tests it, exactly as a built-in.
A refusal at any step puts the previous custom back (or none). The slot is never selected at boot: after a reset
the robot is on its built-in walk, and Linux hands the copy over again so `mpx rl use custom` works.

What the UNO Q takes: a walk for the robot this one runs as, "sku1" (the 4Q has the SKU1's legs and IMU frame;
"sku4q" is relabelled "sku1", as its built-ins were). A format 2 file is taken when its skill block (SKL1) is a
continuous walk with the format 1 inputs (gyro, gravity, command, joint pos, joint vel, previous action): the block
is dropped, which gives the same bytes as `mpx rl export --format 1`, and the firmware runs the two the same way
(its runner follows the header flags and the DEC1 block; SKL1's command and controls are what the app shows). What
the block said that format 1 cannot carry (forward only, a run limit) is kept in /rl/custom.json and applied to
POST /v1/policy run / cmd while "custom" drives (policy_filter).
A format 2 walk with other inputs (the stride clock of a gallop, the heading error, zeros) stays format 2: the runner
reads its input blocks (port_from_esp.py hook_format2_runner, python/policy_net.py).
Not (yet): an uploaded get-up; one-shot skills; SKU2 policies.
"""
import json
import struct
import threading
import zlib

MAGIC = b"MPXP"
HEADER = 640
FLAG_GETUP = 2
FLAG_REMOTE = 0x40000000
KEEP_FIXTURES = 6
OBS = 45
MAX_BYTES = 2 * 1024 * 1024
PIECE = 160
CUSTOM = "/rl/custom.mpxp"
CUSTOM_META = "/rl/custom.json"
FLAG_CLIMB = 8
FLAG_DECODER = 32
DEC_MAGIC = 0x31434544
SKL_MAGIC = 0x314C4B53
SKL_WORDS = 85
SKL_BYTES = 4 * SKL_WORDS
V1_WALK_INPUTS = (1, 2, 3, 6, 7, 8)      # policy_core.c pol_program_v1 for a walk
WALK_INPUTS = {1, 2, 3, 5, 6, 7, 8, 9, 10}   # a walk's blocks (no phase: a one-shot's or a get-up's)
IN_SIZE = {1: 3, 2: 3, 3: 3, 4: 3, 5: 2, 6: 12, 7: 12, 8: 12, 9: 1}
IN_NAMES = {1: "gyro", 2: "gravity", 3: "command", 4: "phase", 5: "clock", 6: "joint pos", 7: "joint vel",
            8: "previous action", 9: "heading error", 10: "zeros"}
THIS_ROBOT = "sku1"
RELABEL = ("sku4q", "4q", "unoq")


def strip_policy(data):
    """the .mpxp without its weights, for the MCU (tools/port_from_esp.py strip_policy)"""
    hdr = bytearray(data[:HEADER])
    n_layers = struct.unpack_from("<I", hdr, 80)[0]
    dims = struct.unpack_from("<9I", hdr, 84)
    floats = sum(dims[l] * dims[l + 1] + dims[l + 1] for l in range(n_layers))
    rest = data[HEADER + 4 * floats:]
    n_fix, = struct.unpack_from("<I", hdr, 128)
    keep = min(n_fix, KEEP_FIXTURES)
    obs_b, act_b = 4 * n_fix * dims[0], 4 * n_fix * 12
    rest = rest[:4 * keep * dims[0]] + rest[obs_b:obs_b + 4 * keep * 12] + rest[obs_b + act_b:]
    struct.pack_into("<I", hdr, 128, keep)
    struct.pack_into("<I", hdr, 124, struct.unpack_from("<I", hdr, 124)[0] | FLAG_REMOTE)
    out = bytearray(hdr) + rest
    struct.pack_into("<I", out, 8, len(out))
    struct.pack_into("<I", out, 12, zlib.crc32(bytes(out[16:])) & 0xFFFFFFFF)
    return bytes(out)


def _cstr(b):
    return bytes(b).split(b"\0", 1)[0].decode("utf-8", "replace")


def _reseal(out):
    struct.pack_into("<I", out, 12, zlib.crc32(bytes(out[16:])) & 0xFFFFFFFF)


def to_format1(data):
    """a format 2 walk -> (bytes, the skill's meta) or raises ValueError((422, reason)): with the format 1 inputs, the
    format 1 file (meta["format"] 1); with others (the stride clock ...), the file as it is (meta["format"] 2)"""
    n_layers = struct.unpack_from("<I", data, 80)[0]
    dims = struct.unpack_from("<9I", data, 84)[:n_layers + 1]
    flags, n_fix = struct.unpack_from("<II", data, 124)
    off = HEADER + 4 * sum(dims[l] * dims[l + 1] + dims[l + 1] for l in range(n_layers))
    off += 4 * n_fix * (dims[0] + 12)
    try:
        if flags & FLAG_CLIMB:
            off += 8 + 48 + 48 * struct.unpack_from("<I", data, off)[0]
        if flags & FLAG_DECODER:
            if struct.unpack_from("<I", data, off)[0] != DEC_MAGIC:
                raise ValueError((400, "the policy file's decoder block is damaged"))
            off += 4 * struct.unpack_from("<I", data, off + 8)[0]
        magic, sver, words = struct.unpack_from("<III", data, off)
    except struct.error:                      # no skill block where it should be
        magic = sver = words = 0
    if magic != SKL_MAGIC or sver != 1 or words != SKL_WORDS or off + SKL_BYTES != len(data):
        raise ValueError((422, "a format 2 policy whose skill block this robot cannot read: export it with "
                               "mpx rl export ... --format 1"))
    s = off + 12
    title = _cstr(data[s:s + 32])
    mode, command, controls, ui_flags = struct.unpack_from("<4I", data, s + 128)
    length_s, settle_s, hold_in_s, max_s, tilt_grace_s = struct.unpack_from("<5f", data, s + 144)
    n_in = struct.unpack_from("<I", data, s + 164)[0]
    ins = [struct.unpack_from("<If", data, s + 168 + 8 * i) for i in range(min(n_in, 16))]
    what = title or "this skill"
    if mode == 1 or flags & FLAG_CLIMB:
        raise ValueError((422, "%s is a one-shot motion (a jump, a trick): the UNO Q runs uploaded walks only for "
                               "now" % what))
    if mode == 2 or flags & FLAG_GETUP:
        raise ValueError((422, "%s is a get-up: uploading a get-up is not on the UNO Q yet (the built-in one stays)"
                               % what))
    if mode != 0:
        raise ValueError((422, "%s: unknown skill mode %d" % (what, mode)))
    meta = {"title": title, "forward_only": controls == 1, "start_stop": controls == 2,
            "max_s": float(max_s) if max_s > 0 else 0.0}
    bad = [i for i, _ in ins if i not in WALK_INPUTS]
    if bad:
        raise ValueError((422, "%s reads %s: not a walk's input (the UNO Q runs uploaded walks only)"
                          % (what, ", ".join(IN_NAMES.get(i, "?%d" % i) for i in bad))))
    if tuple(i for i, _ in ins) != V1_WALK_INPUTS or any(p for _, p in ins):
        # other walk inputs (the stride clock, the heading error, zeros): the runner reads them from the skill
        # block (port_from_esp.py hook_format2_runner): the file stays format 2
        meta["format"] = 2
        meta["inputs"] = ", ".join(IN_NAMES.get(i, "?%d" % i) for i, _ in ins)
        meta["frame"] = sum(int(round(p)) if i == 10 else IN_SIZE[i] for i, p in ins)
        return bytes(data), meta
    meta["format"] = 1
    out = bytearray(data[:off])
    struct.pack_into("<I", out, 4, 1)
    struct.pack_into("<I", out, 8, len(out))
    _reseal(out)
    return bytes(out), meta


def check(data, builtin_names=(), meta=None):
    """(fixed bytes, notes) or raises ValueError((status, reason)); a format 2 skill's meta goes into `meta`"""
    if len(data) < 64 or data[:4] != MAGIC:
        raise ValueError((400, "not a .mpxp policy file (make one with: mpx rl export)"))
    if len(data) > MAX_BYTES:
        raise ValueError((400, "a policy file of 64 B to 2048 KB, not %d bytes" % len(data)))
    if len(data) < HEADER:
        raise ValueError((400, "the policy file is cut short"))
    version, total, crc = struct.unpack_from("<III", data, 4)
    if total != len(data) or (zlib.crc32(data[16:]) & 0xFFFFFFFF) != crc:
        raise ValueError((400, "the policy file is damaged (its size or checksum does not match)"))
    skill = None
    if version == 2:
        data, skill = to_format1(data)
        version = struct.unpack_from("<I", data, 4)[0]
    if version not in (1, 2):
        raise ValueError((422, "unsupported policy file version %d" % version))
    frame = skill["frame"] if version == 2 else OBS
    flags, = struct.unpack_from("<I", data, 124)
    if flags & FLAG_GETUP:
        raise ValueError((422, "a get-up policy: uploading a get-up is not on the UNO Q yet (the built-in one stays)"))
    if flags & FLAG_REMOTE:
        raise ValueError((422, "a weightless copy, not the full policy file"))
    n_layers = struct.unpack_from("<I", data, 80)[0]
    dims = struct.unpack_from("<9I", data, 84)[:n_layers + 1]
    history = max(1, struct.unpack_from("<I", data, 132)[0])
    if not 1 <= n_layers <= 8 or dims[-1] != 12 or dims[0] != frame * history:
        raise ValueError((422, "not a walk this runner can feed: %s inputs for a %d-step history of %d" %
                          (dims[0], history, frame)))
    floats = sum(dims[l] * dims[l + 1] + dims[l + 1] for l in range(n_layers))
    if HEADER + 4 * floats > len(data):
        raise ValueError((400, "the policy file is cut short (its layers)"))
    out = bytearray(data)
    notes = []
    if skill is not None:
        bits = [b for b, on in (("forward only", skill["forward_only"]), ("Start/Stop only", skill["start_stop"]),
                                ("runs at most %g s" % skill["max_s"], skill["max_s"] > 0)) if on]
        if skill["format"] == 1:
            notes.append("format 2 -> 1%s: its skill block dropped (the same file as --format 1)%s"
                         % (" (%s)" % skill["title"] if skill["title"] else "",
                            "; kept here: " + ", ".join(bits) if bits else ""))
        else:
            notes.append("format 2%s, run as it is (inputs: %s)%s"
                         % (" (%s)" % skill["title"] if skill["title"] else "", skill["inputs"],
                            "; kept here: " + ", ".join(bits) if bits else ""))
        if meta is not None:
            meta.update({k: skill[k] for k in ("title", "forward_only", "start_stop", "max_s")})
    robot = _cstr(out[64:80])
    if robot.lower() in RELABEL:
        out[64:80] = THIS_ROBOT.encode().ljust(16, b"\0")
        notes.append("robot %s runs here as %s" % (robot, THIS_ROBOT))
    elif robot != THIS_ROBOT:
        raise ValueError((422, "trained for the %s: this robot (Mini Pupper 4Q, UNO Q) runs %s policies"
                          % (robot or "?", THIS_ROBOT)))
    name = _cstr(out[16:64])
    if name in builtin_names:                 # never replace a built-in's network on Linux
        new = (name[:44] + "~up").encode()
        out[16:64] = new.ljust(48, b"\0")
        notes.append("renamed %s -> %s (a built-in has that name)" % (name, new.decode()))
    if notes:
        _reseal(out)
    return bytes(out), notes


class RlUpload:
    def __init__(self, fs, policies, bridge_call, link_http, log=None, busy=None):
        """bridge_call(name, *args); link_http(method, uri, body) -> (status, ctype, text)"""
        self.fs = fs
        self.policies = policies
        self.call = bridge_call
        self.http = link_http
        self.log = log or (lambda m: None)
        self.busy = busy or (lambda: None)
        self.lock = threading.Lock()
        self.builtin_names = set()
        self.selected = False                # "custom" is the MCU's walk (policy_filter applies its meta)
        self.meta = self._load_meta()
        if policies is not None:
            self.builtin_names = {n.name for n in policies.nets.values()}

    def _load_meta(self):
        try:
            raw = self.fs.read(CUSTOM_META)
            return json.loads(raw) if raw else {}
        except (ValueError, OSError):
            return {}

    def _save_meta(self, meta):
        if meta:
            self.fs.write(CUSTOM_META, json.dumps(meta).encode())
        else:
            self.fs.delete(CUSTOM_META)
        self.meta = dict(meta or {})

    # ── POST /v1/policy, before and after the sketch (esp_api POLICY_FILTERS / POLICY_SELECTED) ──
    def policy_filter(self, body):
        """run / cmd while the uploaded walk drives: what its skill block allowed (forward only, its run limit)"""
        m = self.meta
        if not (self.selected and m and isinstance(body, dict) and body.get("action") in ("run", "cmd")):
            return body
        b = dict(body)
        if m.get("forward_only") or m.get("start_stop"):
            try:
                vx = float(b.get("vx", 0.0) or 0.0)
            except (TypeError, ValueError):
                vx = 0.0
            b["vx"] = 0.0 if m.get("start_stop") or vx < 0.0 else vx
            b["vy"] = 0.0
            b["wz"] = 0.0                     # the heading is held (its decoder's loop): no turn on a forward-only stick
        if body.get("action") == "run" and m.get("max_s"):
            try:
                sec = float(b.get("seconds", 10.0))
            except (TypeError, ValueError):
                sec = 10.0
            if sec <= 0.0 or sec > m["max_s"]:
                b["seconds"] = m["max_s"]
        return b

    def on_selected(self, name):
        self.selected = name == "custom"

    # ── the MCU ───────────────────────────────────────────────────────
    def _status(self):
        try:
            st, _, text = self.http("GET", "/v1/policy", "")
            return st, json.loads(text)
        except Exception as e:
            return 503, {"ok": False, "error": "the sketch is not answering: %s" % e}

    def _push(self, full):
        """the weightless copy into the MCU's slot; None or the reason"""
        stripped = strip_policy(full)
        crc = struct.unpack_from("<I", stripped, 12)[0]
        try:
            if str(self.call("mp_pol_crc")).strip() == "%08x" % crc:
                return None                   # the MCU has this one already
            if not self.call("mp_pol_begin", len(stripped)):
                return "the robot has no room for the policy (%d KB)" % (len(stripped) // 1024 + 1)
            for off in range(0, len(stripped), PIECE):
                if not self.call("mp_pol_put", off, stripped[off:off + PIECE]):
                    return "the copy to the robot was refused at byte %d" % off
            r = str(self.call("mp_pol_end"))
            return None if r == "ok" else r
        except Exception as e:
            return "the sketch is not answering (flash the new sketch?): %s" % e

    def _clear(self):
        try:
            r = str(self.call("mp_pol_clear"))
            return None if r == "ok" else r
        except Exception as e:
            return "the sketch is not answering: %s" % e

    # ── the routes ────────────────────────────────────────────────────
    def upload(self, data):
        """POST /v1/policy/upload -> (http status, json)"""
        with self.lock:
            meta = {}
            try:
                full, notes = check(bytes(data), self.builtin_names, meta)
            except ValueError as e:
                status, why = e.args[0]
                return status, {"ok": False, "error": why}
            if self.busy():
                return 409, {"ok": False, "error": "a run or a test is on"}
            st, j = self._status()
            if st == 200 and j.get("active"):
                return 409, {"ok": False, "error": "a run or a test is on"}
            old = self.fs.read(CUSTOM)
            old_meta = dict(self.meta)
            ok, why = self.fs.write(CUSTOM, full)
            if not ok:
                return 507 if why == "no room" else 500, {"ok": False, "error": "cannot store the policy file: %s" % why}
            try:
                name = self.policies.add(self.fs.real(CUSTOM)) if self.policies is not None else None
            except Exception as e:
                self._restore(old, old_meta)
                return 422, {"ok": False, "error": "its network does not load: %s" % e}
            why = self._push(full)
            if why:
                self._restore(old, old_meta)
                return 422, {"ok": False, "error": why}
            self._save_meta(meta)
            st, text = self._select("custom")
            if st != 200:
                self._restore(old, old_meta)
                try:
                    j = json.loads(text)
                except ValueError:
                    j = {"ok": False, "error": text}
                j["ok"] = False
                return 422 if st < 500 else st, j
            self.selected = True
            self.log("rl: uploaded policy %s is 'custom'%s" % (name, (" (" + "; ".join(notes) + ")") if notes else ""))
            try:
                j = json.loads(text)
            except ValueError:
                j = {"ok": True}
            if notes:
                j["upload_notes"] = notes
            return 200, j

    def _select(self, name):
        try:
            st, _, text = self.http("POST", "/v1/policy", json.dumps({"action": "policy", "name": name},
                                                                    separators=(",", ":")))
            return st, text
        except Exception as e:
            return 503, json.dumps({"ok": False, "error": "the sketch is not answering: %s" % e})

    def _restore(self, old, old_meta=None):
        """the previous custom back (or none)"""
        self.selected = False
        self._save_meta(old_meta if old else None)
        if old:
            self.fs.write(CUSTOM, old)
            try:
                if self.policies is not None:
                    self.policies.add(self.fs.real(CUSTOM))
                self._push(old)
            except Exception:
                pass
        else:
            self.fs.delete(CUSTOM)
            self._clear()

    def remove(self):
        """POST /v1/policy {"action":"custom_remove"}"""
        with self.lock:
            st, j = self._status()
            if st == 200 and j.get("active"):
                return 409, {"ok": False, "error": "a run, a test or an install is on"}
            why = self._clear()
            if why:
                return 409, {"ok": False, "error": why}
            self.fs.delete(CUSTOM)
            self._save_meta(None)
            self.selected = False
            self.log("rl: uploaded policy removed")
            return self._status()

    def getup_builtin(self):
        """POST /v1/policy {"action":"getup_builtin"} (`mpx rl remove --getup`): no uploaded get-up here"""
        st, j = self._status()
        return st, j

    def at_sketch_start(self):
        """the sketch (re)started: hand it the uploaded copy again (not selected)"""
        self.selected = False
        full = self.fs.read(CUSTOM)
        if not full:
            return
        try:
            if self.policies is not None:
                self.policies.add(self.fs.real(CUSTOM))
            why = self._push(full)
            self.log("rl: uploaded policy handed to the sketch" if not why else "rl: uploaded policy not handed over: %s" % why)
        except Exception as e:
            self.log("rl: uploaded policy: %s" % e)
