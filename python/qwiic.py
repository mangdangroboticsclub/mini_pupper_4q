"""qwiic.py -- the UNO Q's Qwiic connector: what is plugged in, and the Modulino LED Matrix (12 x 8), Buzzer and
Distance.

The connector belongs to the MCU (Wire1; the IMU is on Wire), so sketch/qwiic.cpp talks to the modules. The pictures
are made here: text, icons and drawings become a strip of columns (one byte each, bit 0 = the top LED), sent once
over the Bridge; the MCU then scrolls or animates it by itself. New icons or fonts need no new sketch.

  GET  /v1/qwiic              what is plugged in, the distance, what the matrix shows, the icons and tunes
  GET  /v1/qwiic?live=1       the same without the icons and tunes (the card asks once a second)
  GET  /v1/qwiic?scan=1       ... after looking at every address again
  POST /v1/qwiic/matrix       {"text": "HELLO", "speed": "slow" | "normal" | "fast"}
                              {"icon": "heart"}
                              {"pixels": ["............", ... 8 rows of 12, "#" = on]}
                              {"off": true}
                              {"flip": true}   the module is mounted upside down (alone, or with any of the above)
  POST /v1/qwiic/buzzer       {"tune": "happy"} | {"notes": [[440, 200], [0, 50], ...]} (Hz, ms; 0 = a rest) | {"stop": true}
  POST /v1/qwiic/settings     {"guard": true, "stop_cm": 30, "sounds": true}   any of them
                              guard = "Stop before walls": sketch/qwiic.cpp mpx_wall_vx takes the forward speed of
                              the walks away while the Distance sees something nearer than stop_cm
  GET  /v1/ui/qwiic.js        the card on the web app's Settings tab (qwiic_ui.js)

"distance": {"mm": 345} or {"mm": null} (nothing within about 1.2 m); null = no sensor.
What the matrix shows and the settings are kept in settings.json ("qwiic") and used again after a restart.
"""
import json
import os
import struct
import threading
import time
import unicodedata

from arduino.app_utils import Bridge

HERE = os.path.dirname(os.path.abspath(__file__))
W, H = 12, 8
MAX_COLS = 512             # sketch/qwiic.h MPX_QW_MAX_COLS
CHUNK = 160                # a Bridge message is 256 bytes
MAX_TEXT = 80
SPEED_MS = {"slow": 130, "normal": 80, "fast": 45}

# 7-bit addresses the Modulino library uses (Arduino_Modulino 0.10.0), for the names in the list
NAMES = {
    0x02: "Modulino Latch Relay", 0x14: "Modulino Opto Relay", 0x1E: "Modulino Buzzer", 0x29: "Modulino Distance",
    0x2C: "Modulino Joystick", 0x36: "Modulino Pixels", 0x38: "Modulino Vibro", 0x39: "Modulino LED Matrix",
    0x3A: "Modulino Knob", 0x3B: "Modulino Knob", 0x3E: "Modulino Buttons", 0x44: "Modulino Thermo",
    0x53: "Modulino Light", 0x5C: "Modulino Pressure", 0x6A: "Modulino Movement", 0x70: "Modulino Hub",
}
MATRIX, BUZZER, DISTANCE = 0x39, 0x1E, 0x29
CLEAR_MM = 4000            # sketch/qwiic_tof.h: nothing in range
MAX_NOTES = 40             # sketch/qwiic.h
STOP_CM = (10, 80)

# id -> (name, [(Hz, ms), ...]); 0 Hz = a rest
TUNES = {
    "beep": ("Beep", [(2000, 120)]),
    "hello": ("Hello", [(1047, 90), (0, 30), (1319, 90), (0, 30), (1568, 160)]),
    "happy": ("Happy", [(1047, 80), (1319, 80), (1568, 80), (2093, 220)]),
    "sad": ("Sad", [(784, 180), (0, 20), (698, 180), (0, 20), (587, 420)]),
    "bark": ("Bark", [(620, 40), (900, 50), (480, 60), (0, 130), (620, 40), (900, 50), (480, 70)]),
    "alarm": ("Alarm", [(1800, 150), (1300, 150)] * 4),
}

# 5 x 7 letters, ASCII 32..126: five columns each, bit 0 = the top row
FONT = bytes.fromhex(
    "0000000000" "00005F0000" "0007000700" "147F147F14" "242A7F2A12" "2313086462" "3649552250" "0005030000"
    "001C224100" "0041221C00" "14083E0814" "08083E0808" "0050300000" "0808080808" "0060600000" "2010080402"
    "3E5149453E" "00427F4000" "4261514946" "2141454B31" "1814127F10" "2745454539" "3C4A494930" "0171090503"
    "3649494936" "064949291E" "0036360000" "0056360000" "0814224100" "1414141414" "0041221408" "0201510906"
    "324979413E" "7E1111117E" "7F49494936" "3E41414122" "7F4141221C" "7F49494941" "7F09090901" "3E4149497A"
    "7F0808087F" "00417F4100" "2040413F01" "7F08142241" "7F40404040" "7F020C027F" "7F0408107F" "3E4141413E"
    "7F09090906" "3E4151215E" "7F09192946" "4649494931" "01017F0101" "3F4040403F" "1F2040201F" "3F4038403F"
    "6314081463" "0708700807" "6151494543" "007F414100" "0204081020" "0041417F00" "0402010204" "4040404040"
    "0001020400" "2054545478" "7F48444438" "3844444420" "384444487F" "3854545418" "087E090102" "0C5252523E"
    "7F08040478" "00447D4000" "2040443D00" "7F10284400" "00417F4000" "7C04180478" "7C08040478" "3844444438"
    "7C14141408" "081414187C" "7C08040408" "4854545420" "043F444020" "3C4040207C" "1C2040201C" "3C4030403C"
    "4428102844" "0C5050503C" "4464544C44" "0008364100" "00007F0000" "0041360800" "1008081008")

# id -> (name, ms per picture, [pictures]); a picture is 8 rows of 12, "#" = on
ICONS = {
    "heart": ("Heart", 420, [
        ["............", "...##..##...", "..########..", "..########..", "...######...", "....####....", ".....##.....", "............"],
        ["..###..###..", ".##########.", ".##########.", ".##########.", "..########..", "...######...", "....####....", ".....##....."]]),
    "smile": ("Smile", 1000, [
        ["............", "..##....##..", "..##....##..", "............", ".#........#.", "..#......#..", "...######...", "............"]]),
    "eyes": ("Eyes", 180, [
        [".####..####.", "############", "##..####..##", "##..####..##", "############", ".####..####.", "............", "............"]] * 11 + [
        ["............", "............", "############", "############", "............", "............", "............", "............"]]),
    "paw": ("Paw", 1000, [
        ["....#..#....", "...##..##...", ".#.##..##.#.", ".##......##.", "....####....", "...######...", "...######...", "....#..#...."]]),
    "bolt": ("Bolt", 1000, [
        [".......##...", "......##....", ".....##.....", "....######..", "......##....", ".....##.....", "....##......", "...##......."]]),
    "arrow": ("Arrow", 90, None),
    "music": ("Music", 130, None),
    "check": ("Check", 1000, [
        ["............", "..........##", ".........##.", "........##..", "##.....##...", ".##...##....", "..##.##.....", "...###......"]]),
}


def rows_to_cols(rows):
    """8 rows of 12 characters -> 12 bytes, one per column, bit 0 = the top row"""
    return bytes(sum(1 << y for y in range(H) if rows[y][x] == "#") for x in range(W))


def _arrow():
    base = ["...##.", "....##", ".#####", ".#####", "....##", "...##."]
    rows = ["......"] + base + ["......"]
    return [["".join(rows[y][(x - s) % 6] for x in range(W)) for y in range(H)] for s in range(6)]


def _music():
    levels = [(3, 6, 4, 7), (5, 4, 6, 5), (7, 3, 5, 3), (4, 5, 7, 4), (6, 7, 3, 6), (5, 5, 5, 8), (3, 7, 6, 5), (4, 4, 8, 3)]
    out = []
    for lv in levels:
        out.append(["".join(("##." if H - y <= n else "...") for n in lv) for y in range(H)])
    return out


ICONS["arrow"] = ("Arrow", 90, _arrow())
ICONS["music"] = ("Music", 130, _music())


def text_cols(text):
    """the letters' columns, narrow letters narrow, one empty column between"""
    out = bytearray()
    for ch in text:
        if ch == " ":
            out += b"\0\0\0"
            continue
        i = (ord(ch) - 32) * 5
        g = FONT[i:i + 5].strip(b"\0")
        if out:
            out.append(0)
        out += g
    return bytes(out)


def plain(text):
    """accents off (é -> e), typographic quotes and dashes to ASCII; None when a letter has no picture"""
    for a, b in (("\u2018", "'"), ("\u2019", "'"), ("\u201c", '"'), ("\u201d", '"'), ("\u2013", "-"), ("\u2014", "-"),
                 ("\u2026", "...")):
        text = text.replace(a, b)
    text = " ".join("".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)).split())
    return text if all(32 <= ord(c) <= 126 for c in text) else None


class BadRequest(ValueError):
    pass


def make_strip(show):
    """what to show -> (columns, step, ms): step 0 = a still picture, 1 = scrolling, 12 = an animation"""
    if show.get("off"):
        return bytes(W), 0, 1000
    if "text" in show:
        text = plain(str(show["text"]))
        if text is None:
            raise BadRequest("the matrix has the letters A-Z, a-z, digits and signs only")
        if not text:
            raise BadRequest("type a text first")
        if len(text) > MAX_TEXT:
            raise BadRequest("at most %d letters" % MAX_TEXT)
        speed = show.get("speed", "normal")
        if speed not in SPEED_MS:
            raise BadRequest("speed: slow | normal | fast")
        cols = text_cols(text)
        if len(cols) <= W:
            left = (W - len(cols)) // 2
            return bytes(left) + cols + bytes(W - left - len(cols)), 0, 1000
        return bytes(W) + cols, 1, SPEED_MS[speed]     # in from the right, out to the left, again
    if "icon" in show:
        if show["icon"] not in ICONS:
            raise BadRequest("icon: " + " | ".join(ICONS))
        _, ms, pics = ICONS[show["icon"]]
        return b"".join(rows_to_cols(p) for p in pics), W if len(pics) > 1 else 0, ms
    if "pixels" in show:
        px = show["pixels"]
        if not (isinstance(px, list) and len(px) == H and all(isinstance(r, str) and len(r) == W for r in px)):
            raise BadRequest('pixels: 8 rows of 12 characters, "#" = on')
        return rows_to_cols(px), 0, 1000
    raise BadRequest("say what to show: text, icon, pixels or off")


def make_notes(body):
    """-> the bytes for the sketch: 4 per note, little-endian"""
    if body.get("stop"):
        return b""
    if "tune" in body:
        if body["tune"] not in TUNES:
            raise BadRequest("tune: " + " | ".join(TUNES))
        notes = TUNES[body["tune"]][1]
    else:
        notes = body.get("notes")
        if not isinstance(notes, list) or not 1 <= len(notes) <= MAX_NOTES:
            raise BadRequest("say what to play: tune, notes (1 to %d of [Hz, ms]) or stop" % MAX_NOTES)
    out = b""
    for n in notes:
        ok = isinstance(n, (list, tuple)) and len(n) == 2 and all(isinstance(v, (int, float)) for v in n)
        if not ok or not (n[0] == 0 or 50 <= n[0] <= 10000) or not 10 <= n[1] <= 5000:
            raise BadRequest("a note is [Hz, ms]: 50 to 10000 Hz (0 = a rest), 10 to 5000 ms")
        out += struct.pack("<HH", int(n[0]), int(n[1]))
    return out


class Qwiic:
    def __init__(self, settings, log, busy=lambda: False, clock=time.monotonic):
        self.settings = settings
        self.log = log
        self.busy = busy              # an RL run: the Bridge is for its 20 ms steps
        self.clock = clock
        self.lock = threading.Lock()  # one strip at a time
        self.last = None              # the last state read, and when
        self.last_t = 0.0

    # ── the sketch ──────────────────────────────────────────────────────
    @staticmethod
    def _parse(text):
        d = dict(kv.split("=", 1) for kv in str(text).split(";") if "=" in kv)
        if "error" in d:
            return {"error": d["error"]}
        return {"matrix": d.get("matrix") == "1", "bus": d.get("bus", "ok"), "scans": int(d.get("scans", 0)),
                "frames": int(d.get("frames", 0)), "lost": int(d.get("lost", 0)), "id": d.get("id", ""),
                "buzz": d.get("buzz") == "1", "tof": d.get("tof") == "1", "mm": int(d.get("mm", CLEAR_MM)),
                "guard": d.get("guard") == "1", "wall": d.get("wall") == "1",
                "devs": [int(a, 16) for a in d.get("devs", "").split(",") if a]}

    def _ask(self, scan=False):
        s = self._parse(Bridge.call("mp_qw_state", bool(scan), timeout=3))
        self.last, self.last_t = s, self.clock()
        return s

    def _why(self, e):
        t = str(e)
        if any(w in t.lower() for w in ("not available", "not found", "unknown method", "no method")):
            return "the sketch on the robot is older than this app: compile and upload it again"
        return "the sketch is not answering (%s)" % t[:120]

    def state(self, scan=False):
        """-> the reply of GET /v1/qwiic"""
        saved = self._saved()
        out = {"ok": True, "matrix": False, "buzzer": False, "distance": None, "wall": False, "bus": "ok", "devices": [],
               "show": saved.get("show"), "flip": bool(saved.get("flip")), **self._settings(), "message": ""}
        live = not self.busy()
        if not live:
            s = self.last or {}
            out["message"] = "an RL skill is running: checked again after it"
        else:
            try:
                first = self.last is None
                fresh = self.last is not None and self.clock() - self.last_t < 0.4
                s = self.last if fresh and not scan else self._ask()
                if (scan or first or not s.get("scans")) and "error" not in s:
                    n = s["scans"]
                    self._ask(scan=True)
                    end = self.clock() + 2.5
                    while self.clock() < end:
                        time.sleep(0.05)
                        s = self._ask()
                        if s["scans"] > n:
                            break
            except Exception as e:
                return dict(out, ok=False, message=self._why(e))
            if "error" in s:
                return dict(out, ok=False, message=s["error"])
        here = {MATRIX: s.get("matrix"), BUZZER: s.get("buzz"), DISTANCE: s.get("tof")}   # watched all the time
        devs = sorted([a for a in s.get("devs", []) if a not in here] + [a for a in here if here[a]])
        if s.get("tof"):
            out["distance"] = {"mm": s["mm"] if live and s["mm"] < CLEAR_MM else None}
        out.update(matrix=bool(s.get("matrix")), buzzer=bool(s.get("buzz")), wall=bool(live and s.get("wall")),
                   bus=s.get("bus", "ok"),
                   devices=[{"address": "0x%02X" % a, "name": NAMES.get(a, "unknown module")} for a in devs])
        if not out["message"]:
            if out["bus"] == "stuck":
                out["message"] = "the Qwiic lines are held down: unplug the cable and plug it in again"
            elif out["guard"] and not s.get("tof"):
                out["message"] = "the Distance does not answer: the robot does not stop before walls"
            elif not devs:
                out["message"] = "nothing found on the Qwiic connector"
        return out

    def _send(self, show, flip):
        cols, step, ms = make_strip(show)
        with self.lock:
            for i in range(0, len(cols), CHUNK):
                if not Bridge.call("mp_qw_put", i, cols[i:i + CHUNK], timeout=3):
                    raise RuntimeError("the sketch refused the picture")
            if not Bridge.call("mp_qw_show", len(cols), step, ms, True, bool(flip), timeout=3):
                raise RuntimeError("the sketch refused the picture")

    # ── the buzzer, the wall stop ───────────────────────────────────────
    def buzz(self, body):
        """-> (HTTP status, reply)"""
        try:
            notes = make_notes(body if isinstance(body, dict) else {})
        except BadRequest as e:
            return 400, {"ok": False, "error": str(e)}
        if self.busy():
            return 409, {"ok": False, "error": "an RL skill is running: stop it first"}
        try:
            if not Bridge.call("mp_qw_tune", notes, timeout=3):
                raise RuntimeError("the sketch refused the notes")
        except Exception as e:
            return 503, {"ok": False, "error": self._why(e)}
        return 200, {"ok": True}

    def sound(self, tune):
        """a sound of the robot's own (the backflip test): only with a buzzer there and Sounds on"""
        if self._settings()["sounds"] and self.last and self.last.get("buzz") and not self.busy():
            self.buzz({"tune": tune})

    def _settings(self):
        s = self._saved()
        return {"guard": bool(s.get("guard", False)), "stop_cm": int(s.get("stop_cm", 30)),
                "sounds": bool(s.get("sounds", True))}

    def _send_guard(self, g):
        if not Bridge.call("mp_qw_guard", g["guard"], g["stop_cm"] * 10, g["sounds"], timeout=3):
            raise RuntimeError("the sketch refused the wall setting")

    def configure(self, body):
        """-> (HTTP status, reply)"""
        if not isinstance(body, dict) or not any(k in body for k in ("guard", "stop_cm", "sounds")):
            return 400, {"ok": False, "error": "guard, stop_cm or sounds"}
        g = self._settings()
        if "stop_cm" in body:
            v = body["stop_cm"]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not STOP_CM[0] <= v <= STOP_CM[1]:
                return 400, {"ok": False, "error": "stop_cm: %d to %d" % STOP_CM}
            g["stop_cm"] = int(v)
        for k in ("guard", "sounds"):
            if k in body:
                g[k] = bool(body[k])
        if self.busy():
            return 409, {"ok": False, "error": "an RL skill is running: stop it first"}
        try:
            self._send_guard(g)
        except Exception as e:
            return 503, {"ok": False, "error": self._why(e)}
        self._save(g)
        return 200, {"ok": True, **g}

    def _save(self, new):
        self.settings["qwiic"] = dict(self._saved(), **new)
        self.settings.save()

    # ── what is shown ───────────────────────────────────────────────────
    def _saved(self):
        s = self.settings.get("qwiic")
        return s if isinstance(s, dict) else {}

    def show(self, body):
        """-> (HTTP status, reply)"""
        if not isinstance(body, dict):
            return 400, {"ok": False, "error": "a JSON object is needed"}
        saved = self._saved()
        flip = bool(body.get("flip", saved.get("flip", False)))
        want = {k: body[k] for k in ("text", "speed", "icon", "pixels", "off") if k in body}
        if not want:
            if "flip" not in body:
                return 400, {"ok": False, "error": "say what to show: text, icon, pixels or off"}
            want = saved.get("show") or {"off": True}
        try:
            make_strip(want)
        except BadRequest as e:
            return 400, {"ok": False, "error": str(e)}
        if self.busy():
            return 409, {"ok": False, "error": "an RL skill is running: stop it first"}
        try:
            self._send(want, flip)
        except Exception as e:
            return 503, {"ok": False, "error": self._why(e)}
        self._save({"show": want, "flip": flip})
        return 200, {"ok": True, "show": want, "flip": flip}

    def at_sketch_start(self):
        """the sketch (re)started: the picture again. Nothing saved = the connector was never used: leave it alone"""
        self.last = None
        saved = self._saved()
        if not saved:
            return
        try:
            if any(k in saved for k in ("guard", "stop_cm", "sounds")):
                self._send_guard(self._settings())
            if saved.get("show"):
                self._send(saved["show"], saved.get("flip", False))
            self._ask()                          # what is there, for sound()
        except BadRequest:
            pass
        except Exception as e:
            self.log("qwiic: %s" % self._why(e))


def register(app, link, settings, log, busy=lambda: False):
    import asyncio

    from fastapi import Request
    from fastapi.responses import JSONResponse, Response

    q = Qwiic(settings, log, busy)
    link.on_ready.append(q.at_sketch_start)
    icons = [{"id": k, "name": v[0], "pixels": v[2][0]} for k, v in ICONS.items()]

    tunes = [{"id": k, "name": v[0]} for k, v in TUNES.items()]

    def _j(obj, status=200):
        return JSONResponse(obj, status_code=status, headers={"Cache-Control": "no-store"})

    @app.get("/v1/qwiic")
    async def qwiic_state(scan: int = 0, live: int = 0):
        st = await asyncio.to_thread(q.state, bool(scan))
        return _j(st if live else dict(st, icons=icons, tunes=tunes))

    async def _post(request, fn):
        try:
            body = json.loads((await request.body()) or b"{}")
        except ValueError:
            body = None
        st, j = await asyncio.to_thread(fn, body)
        return _j(j, st)

    @app.post("/v1/qwiic/matrix")
    async def qwiic_matrix(request: Request):
        return await _post(request, q.show)

    @app.post("/v1/qwiic/buzzer")
    async def qwiic_buzzer(request: Request):
        return await _post(request, q.buzz)

    @app.post("/v1/qwiic/settings")
    async def qwiic_settings(request: Request):
        return await _post(request, q.configure)

    @app.get("/v1/ui/qwiic.js")
    async def qwiic_ui():
        with open(os.path.join(HERE, "qwiic_ui.js"), "rb") as f:
            return Response(f.read(), media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    return q
