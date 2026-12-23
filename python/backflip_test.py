"""backflip_test.py -- the Skills tab's "Backflip test": a backflip, a pause, again, until Stop.

For an endurance video: it counts the landings and the falls. After each flip it waits for the move to end, lets
the robot settle and reads the IMU: standing, gravity is about (0, 0, -1) g in the body frame (esp_api.py
/unoq/imu), so the tilt is the angle from that. Over LAND_MAX_DEG it did not land: that counts as a fall, and the
test waits until someone stands the robot up (upright for UPRIGHT_HOLD_S), then the pause, then it flips again.

  POST /v1/test/backflip  {"action": "start", "pause": 5}   (seconds between flips, 2 .. 60)
                          {"action": "stop"}                (after the flip in progress)
  GET  /v1/test/backflip  the state: running, phase, landed, fell, attempts, streak (landed since the last fall),
                          best_streak, results ("L"/"F" per flip, in order), last tilt, battery, message
  GET  /v1/ui/skills.js   the card on the Skills tab (skills_ui.js)

The flip goes straight to the sketch (POST /v1/robot/gait {"mode": "backflip"}, the 4Q's backflip2), as the app's
own button does.
"""
import json
import math
import os
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
UPRIGHT_MAX_DEG = 35.0     # to start, the robot stands
LAND_MAX_DEG = 50.0        # after a flip, more than this: it did not land
SETTLE_S = 1.5             # after the move, before the IMU is read
MOVE_MAX_S = 20.0          # the move takes a few seconds; past this something is wrong
MIN_PAUSE_S = 2.0          # between flips, at least
UPRIGHT_HOLD_S = 2.0       # after a fall: upright this long = stood up and let go
AFTER_STANDUP_S = 3.0      # after a fall: at least this long after it stands, before the next flip


def tilt_deg(acc):
    x, y, z = (float(v) for v in acc)
    n = math.sqrt(x * x + y * y + z * z)
    if n < 0.3:                                   # no sensible reading (free fall, or nothing)
        return None
    return math.degrees(math.acos(max(-1.0, min(1.0, -z / n))))


RESULT_LISTENERS = []      # fn(landed: bool) after every flip (main.py: the Qwiic Buzzer)


class BackflipTest:
    def __init__(self, link, log, mode="backflip"):
        self.link = link
        self.log = log or (lambda m: None)
        self.mode = mode
        self.lock = threading.Lock()
        self.stop_ev = threading.Event()
        self.thread = None
        self.state = {"running": False, "phase": "idle", "landed": 0, "fell": 0, "attempts": 0, "streak": 0,
                      "best_streak": 0, "results": "", "pause_s": 5.0, "tilt_deg": None, "volts": None,
                      "started": None, "message": ""}

    # ── the sketch ──────────────────────────────────────────────────────
    def _json(self, method, uri, body=""):
        st, _, text = self.link.http(method, uri, body)
        try:
            return st, json.loads(text) if text else {}
        except ValueError:
            return st, {"error": text}

    def _tilt(self):
        try:
            return tilt_deg(self.link.imu().get("acc", [0, 0, 0]))
        except Exception:
            return None

    def _volts(self):
        try:
            st, j = self._json("GET", "/v1/robot/battery")
            return round(float(j["volts"]), 2) if st == 200 and j.get("valid") else None
        except Exception:
            return None

    def _mode(self):
        try:
            st, j = self._json("GET", "/v1/robot/status")
            return str(j.get("mode", "")) if st == 200 else ""
        except Exception:
            return ""

    def _set(self, **kw):
        with self.lock:
            self.state.update(kw)

    # ── the routes ──────────────────────────────────────────────────────
    def status(self):
        with self.lock:
            s = dict(self.state)
        if s["started"]:
            s["elapsed_s"] = round(time.time() - s["started"])
        return s

    def start(self, pause_s=5.0):
        with self.lock:
            if self.state["running"]:
                return 409, {"ok": False, "error": "the test is already running"}
        tilt = self._tilt()
        if tilt is None or tilt > UPRIGHT_MAX_DEG:
            return 409, {"ok": False, "error": "stand the robot up first (it reads %s)" %
                         ("no IMU" if tilt is None else "%.0f deg tilt" % tilt)}
        pause_s = max(MIN_PAUSE_S, min(60.0, float(pause_s)))
        self.stop_ev.clear()
        self._set(running=True, phase="starting", landed=0, fell=0, attempts=0, streak=0, best_streak=0,
                  results="", pause_s=pause_s, tilt_deg=round(tilt, 1), volts=self._volts(), started=time.time(),
                  message="")
        self.thread = threading.Thread(target=self._loop, name="backflip-test", daemon=True)
        self.thread.start()
        self.log("backflip test: started (%.0f s between flips)" % pause_s)
        return 200, {"ok": True, **self.status()}

    def stop(self):
        self.stop_ev.set()
        with self.lock:
            if self.state["running"] and self.state["phase"] in ("pause", "fallen", "resume"):
                self.state["phase"] = "stopping"
        return 200, {"ok": True, **self.status()}

    # ── the test ────────────────────────────────────────────────────────
    def _loop(self):
        why = "stopped"
        try:
            while not self.stop_ev.is_set():
                n = self.state["attempts"] + 1
                self._set(attempts=n, phase="flipping")
                # compact: the sketch's json_get_str() looks for "mode":" with no space after the colon
                st, j = self._json("POST", "/v1/robot/gait", json.dumps({"mode": self.mode}, separators=(",", ":")))
                if st != 200 or (isinstance(j, dict) and j.get("ok") is False):
                    why = "the robot refused flip %d: %s" % (n, j.get("error") or j.get("message") or "HTTP %d" % st)
                    break
                # the move: its name shows in the status while it plays (backflip2), then the gait it ends in
                t0, seen = time.time(), False
                while time.time() - t0 < MOVE_MAX_S:
                    time.sleep(0.25)
                    playing = self._mode().startswith("backflip")
                    seen = seen or playing
                    if (seen and not playing) or (not seen and time.time() - t0 > 3.0):
                        break
                self._set(phase="checking")
                time.sleep(SETTLE_S)
                tilt = self._tilt()
                self._set(tilt_deg=None if tilt is None else round(tilt, 1), volts=self._volts())
                if tilt is None or tilt > LAND_MAX_DEG:
                    st_ = self.state
                    self._set(fell=st_["fell"] + 1, streak=0, results=(st_["results"] + "F")[-500:], phase="fallen",
                              message="fell on flip %d (%s)" % (n, "no IMU reading" if tilt is None
                                                                 else "%.0f deg tilt" % tilt))
                    self.log("backflip test: flip %d fell (%s)" % (n, tilt))
                    self._tell(False)
                    if not self._wait_standing():
                        break
                    if self.stop_ev.wait(max(AFTER_STANDUP_S, self.state["pause_s"])):
                        break
                    continue
                st_ = self.state
                streak = st_["streak"] + 1
                self._set(landed=st_["landed"] + 1, streak=streak, best_streak=max(streak, st_["best_streak"]),
                          results=(st_["results"] + "L")[-500:], phase="pause", message="")
                self.log("backflip test: flip %d landed (%.0f deg)" % (n, tilt))
                self._tell(True)
                if self.stop_ev.wait(self.state["pause_s"]):
                    break
            if why == "stopped":
                s_ = self.state
                why = "stopped: %d landed, %d fell, best %d in a row" % (s_["landed"], s_["fell"], s_["best_streak"])
        except Exception as e:
            why = "error: %s" % e
        finally:
            self._set(running=False, phase="done" if why.startswith("stopped") else "failed", message=why)
            self.log("backflip test: " + why)

    def _tell(self, landed):
        for fn in list(RESULT_LISTENERS):
            try:
                fn(landed)
            except Exception as e:
                self.log("backflip test: %s" % e)

    def _wait_standing(self):
        """after a fall: until the robot is upright for UPRIGHT_HOLD_S (someone stood it up), or Stop -> False"""
        since = None
        while not self.stop_ev.wait(0.25):
            tilt = self._tilt()
            if tilt is not None and tilt <= UPRIGHT_MAX_DEG:
                since = since or time.time()
                if time.time() - since >= UPRIGHT_HOLD_S:
                    self._set(phase="resume", tilt_deg=round(tilt, 1))
                    return True
            else:
                since = None
        return False


def register(app, link, log):
    from fastapi import Request
    from fastapi.responses import JSONResponse, Response

    test = BackflipTest(link, log)

    def _j(obj, status=200):
        return JSONResponse(obj, status_code=status, headers={"Cache-Control": "no-store"})

    @app.get("/v1/test/backflip")
    async def backflip_status():
        return _j(test.status())

    @app.post("/v1/test/backflip")
    async def backflip_action(request: Request):
        import asyncio
        try:
            body = json.loads((await request.body()) or b"{}")
        except ValueError:
            body = {}
        action = body.get("action") if isinstance(body, dict) else None
        if action == "start":
            st, j = await asyncio.to_thread(test.start, body.get("pause", 5))
        elif action == "stop":
            st, j = test.stop()
        else:
            st, j = 400, {"ok": False, "error": "action: start | stop"}
        return _j(j, st)

    @app.get("/v1/ui/skills.js")
    async def skills_ui():
        with open(os.path.join(HERE, "skills_ui.js"), "rb") as f:
            return Response(f.read(), media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    return test
