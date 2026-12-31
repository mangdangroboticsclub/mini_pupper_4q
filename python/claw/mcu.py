"""claw/mcu.py -- the robot half of a skill's host functions, over the Bridge.

sketch/skill_host.cpp answers one Bridge call, mp_sk(Bin) -> Bin: a request is a
run of opcodes with packed little-endian arguments, the reply one flags byte and
then each opcode's packed result. OPS below is that table; keep it in step with
the enum in skill_host.cpp.

Bridge messages are about 256 bytes, so a request and its reply each stay under
LIMIT bytes and a longer batch goes as several calls.

Writes are batched: a skill setting twelve joints and calling flush() costs one
Bridge call, not thirteen. queue() keeps an op without waiting; call() sends
what is queued plus the op and returns its result; sync() sends the queue.
The sandbox calls sync() at every point where the skill could notice time
passing (delay, sleep, the end of on_start / on_tick), so ordering and timing
are what the skill wrote.
"""
import struct
import threading

LIMIT = 168          # request bytes per Bridge call, and reply bytes (skill_host.cpp REPLY_MAX 176)

# name: (opcode, argument format, result format)
#   formats are struct codes, "s" = a string (u8 length + bytes), "" = nothing
OPS = {
    "begin":            (0,  "",        "b"),
    "end":              (1,  "",        "b"),
    "ping":             (2,  "",        "b"),
    "gait":             (3,  "s",       "b"),
    "get_mode":         (4,  "",        "i"),
    "body_pose":        (5,  "fff",     "b"),
    "att_speed":        (6,  "f",       "b"),
    "att_speed_xyz":    (7,  "fff",     "b"),
    "set_config":       (8,  "hhhhh",   "b"),
    "get_config":       (9,  "",        "hhhhhh"),
    "set_angle":        (10, "bh",      "b"),
    "flush":            (11, "",        "b"),
    "set_speed":        (12, "bH",      "b"),
    "set_current":      (13, "bH",      "b"),
    "get_current":      (14, "b",       "i"),
    "read":             (15, "bb",      "i"),
    "set_offset":       (16, "bh",      "b"),
    "get_offset":       (17, "b",       "i"),
    "ping_servo":       (18, "b",       "i"),
    "ik":               (19, "bfff",    "b"),
    "imu_read":         (20, "",        "ffffff"),
    "imu_print":        (21, "",        "b"),
    "lock":             (22, "",        "b"),
    "unlock":           (23, "",        "b"),
    "is_locked":        (24, "",        "b"),
    "set_gain":         (25, "bbf",     "b"),
    "get_gain":         (26, "bb",      "bf"),
    "save_config":      (27, "b",       "b"),
    "restore_config":   (28, "b",       "b"),
    "stage":            (29, "bffff",   "b"),
    "commit":           (30, "",        "b"),
    "servo_read":       (31, "b",       "ffff"),
    "servo_read6":      (32, "b",       "f" * 24),
    "poll":             (33, "",        "b"),
    "direct":           (34, "bbff",    "b"),
    "scan":             (35, "",        "i"),
    "drive":            (36, "fff",     "b"),
    "drive_stop":       (37, "",        "b"),
    "set_walk_speed":   (38, "h",       "b"),
    "get_walk_speed":   (39, "",        "i"),
    "set_all_speed":    (40, "H",       "b"),
    "reset_offsets":    (41, "",        "b"),
    "temp_c":           (42, "b",       "f"),
    "scale_dd":         (43, "",        "f"),
    "overlay":          (44, "bf",      "b"),
    "overlay_get":      (45, "b",       "f"),
    "overlay_clear":    (46, "",        "b"),
    "get_gait":         (47, "",        "s"),
    "is_gait":          (48, "s",       "b"),
    "disp_wh":          (49, "",        "hh"),
    "disp_fill":        (50, "i",       "b"),
    "disp_pixel":       (51, "hhi",     "b"),
    "disp_rect":        (52, "hhhhihh", "b"),
    "disp_circle":      (53, "hhhih",   "b"),
    "disp_line":        (54, "hhhhih",  "b"),
    "disp_arc":         (55, "hhhhhih", "b"),
    "disp_text":        (56, "hhibbhs", "b"),
    "disp_show":        (57, "i",       "b"),
    "disp_face":        (58, "",        "b"),
    "disp_show_text":   (59, "s",       "b"),
    "disp_emotion":     (60, "s",       "b"),
    "disp_colors":      (61, "ii",      "b"),
    "disp_brightness":  (62, "b",       "b"),
    "disp_blit":        (63, "hhhhB",   "b"),     # B: raw bytes to the end of this op (w*h*2)
    "control":          (64, "b",       "b"),
    "rl_select":        (65, "s",       "b"),
    "rl_start":         (66, "ff",      "b"),
    "rl_cmd":           (67, "fff",     "b"),
    "rl_stop":          (68, "",        "b"),
    "rl_status":        (69, "",        "i"),
}

READ_KINDS = {"position": 0, "angle_cdeg": 1, "speed": 2, "load": 3, "voltage": 4,
              "temperature": 5, "moving": 6, "current": 7}

STR_MAX = 60


class McuError(Exception):
    pass


def _clamp(code, v):
    """keep a skill's number inside the packed field instead of raising"""
    lim = {"b": (-128, 127), "B": (0, 255), "h": (-32768, 32767), "H": (0, 65535),
           "i": (-2**31, 2**31 - 1)}.get(code)
    if lim is None:
        return float(v)
    try:
        v = int(v)
    except (TypeError, ValueError, OverflowError):
        v = 0
    return max(lim[0], min(lim[1], v))


def pack_op(name, *args):
    code, afmt, _ = OPS[name]
    out = bytearray([code])
    args = list(args)
    for c in afmt:
        if c == "s":
            b = str(args.pop(0) if args else "").encode("utf-8", "replace")[:STR_MAX]
            out += bytes([len(b)]) + b
        elif c == "B":                       # disp_blit's pixels
            out += bytes(args.pop(0) if args else b"")
        else:
            out += struct.pack("<" + c, _clamp(c, args.pop(0) if args else 0))
    return bytes(out)


def reply_size(name):
    rfmt = OPS[name][2]
    if rfmt == "s":
        return 1 + STR_MAX
    return struct.calcsize("<" + rfmt)


def unpack_result(name, buf, pos):
    rfmt = OPS[name][2]
    if rfmt == "s":
        if pos >= len(buf):
            raise McuError("short reply")
        n = buf[pos]
        s = bytes(buf[pos + 1:pos + 1 + n]).decode("utf-8", "replace")
        return s, pos + 1 + n
    size = struct.calcsize("<" + rfmt)
    if pos + size > len(buf):
        raise McuError("short reply")
    vals = struct.unpack_from("<" + rfmt, buf, pos)
    return (vals[0] if len(vals) == 1 else vals), pos + size


class SkillMcu:
    """One skill's link to skill_host.cpp. call_fn(bytes) -> bytes is Bridge.call("mp_sk", ...)."""

    def __init__(self, call_fn, log=None):
        self._call = call_fn
        self._log = log or (lambda m: None)
        self._lock = threading.RLock()
        self._queue = []                    # (name, packed)
        self.stop_requested = False         # the robot asked the skill to stop (reply flags bit 0)
        self.mcu_running = False            # skill_host.cpp thinks a skill is running (bit 1)
        self.calls = 0                      # Bridge round trips (tests, the status page)

    # ── sending ───────────────────────────────────────────────────────
    def _send(self, batch):
        """batch: [(name, packed)] that fits LIMIT both ways -> [results]"""
        req = b"".join(p for _, p in batch)
        try:
            rep = self._call(req)
        except Exception as e:
            raise McuError("the sketch did not answer: %s" % e)
        self.calls += 1
        rep = bytes(rep or b"")
        if not rep:
            raise McuError("empty reply from the sketch")
        self.stop_requested = self.stop_requested or bool(rep[0] & 1)
        self.mcu_running = bool(rep[0] & 2)
        out, pos = [], 1
        for name, _ in batch:
            if pos >= len(rep) and reply_size(name) > 0:
                out.append(None)            # the sketch stopped early (malformed / full)
                continue
            v, pos = unpack_result(name, rep, pos)
            out.append(v)
        return out

    def _run(self, items):
        """send items in as few calls as LIMIT allows; returns every result"""
        results, batch, req_n, rep_n = [], [], 0, 0
        for name, packed in items:
            rs = reply_size(name)
            if len(packed) > LIMIT:
                raise McuError("%s: request too large" % name)
            if batch and (req_n + len(packed) > LIMIT or rep_n + rs > LIMIT):
                results += self._send(batch)
                batch, req_n, rep_n = [], 0, 0
            batch.append((name, packed))
            req_n += len(packed)
            rep_n += rs
        if batch:
            results += self._send(batch)
        return results

    # ── the skill's side ──────────────────────────────────────────────
    def queue(self, name, *args):
        """an op whose result the skill does not wait for (a write)"""
        with self._lock:
            self._queue.append((name, pack_op(name, *args)))
            if sum(len(p) for _, p in self._queue) >= LIMIT * 3:
                self.sync()

    def sync(self):
        with self._lock:
            if self._queue:
                q, self._queue = self._queue, []
                self._run(q)

    def call(self, name, *args):
        """an op whose result the skill needs: the queue goes first, in order"""
        with self._lock:
            q, self._queue = self._queue, []
            res = self._run(q + [(name, pack_op(name, *args))])
            return res[-1]

    def drop_queue(self):
        with self._lock:
            self._queue = []
