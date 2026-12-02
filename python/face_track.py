"""face_track.py -- "Look at me": the robot turns its head (body yaw / pitch) to your face

The camera's pictures (camera.py) go through YuNet, OpenCV's small face detector
(python/face/, MIT licence, ~230 KB), at 320x240, about 10 times a second: through
OpenCV's FaceDetectorYN where OpenCV has its dnn module, else through onnxruntime
(the UNO Q's OpenCV is built without dnn), which is installed into .pylibs/ the first
time Look at me starts (~25 MB, pylibs.py). The
biggest face steers the same look the web app's POSE stick sends
(GET /v1/robot/look?yaw=..&pitch=..: yaw -30..30 deg, + = right; pitch -20..20, + = up):
each step moves the look a part of the way towards the face, so the face ends up in
the middle of the picture. No face for LOST_S: the look glides back to straight ahead.

It lets go at once when something else moves the robot: a move or the sticks in the
web app (esp_api.MOVE_LISTENERS), a voice command (voice.py), "stop". The camera
window draws the face it follows (camera.RobotCamera.overlays).

Routes: /v1/face/status, POST /v1/face {"on": true|false, "flip_x": .., "flip_y": ..}.
The settings (flip_x / flip_y: when the head turns away from the face) are in face.json.
"""
import json
import os
import threading
import time

import numpy as np

import pylibs
from fastapi import Request
from fastapi.responses import JSONResponse

try:
    import cv2
except Exception:
    cv2 = None

HERE = os.path.dirname(os.path.abspath(__file__))
MODEL = os.path.join(HERE, "face", "face_detection_yunet_2023mar.onnx")
SETTINGS = os.path.join(os.path.dirname(HERE), "face.json")

W, H = 320, 240          # detection size
RATE_HZ = 10.0
GAIN = 0.35              # part of the way to the face per step (stable with the robot's glide)
DEADBAND = 0.08          # face this close to the middle (of half the picture): stay
YAW_MAX, PITCH_MAX = 30, 20
LOST_S = 1.5             # no face this long: back to straight ahead
MIN_SCORE = 0.6

TRACKER = None           # the FaceTracker of register(): voice.py stops it before a move


class YuNetORT:
    """YuNet through onnxruntime, decoded as OpenCV's face_detect.cpp does (same boxes and
    scores as cv2.FaceDetectorYN). detect(bgr) -> rows [x, y, w, h, score], or None."""
    STRIDES = (8, 16, 32)

    def __init__(self, path, size, score, nms=0.3, top_k=5):
        import onnxruntime as ort
        so = ort.SessionOptions()
        so.log_severity_level = 3
        so.intra_op_num_threads = 2               # leaves cores to the RL networks and the camera
        self.sess = ort.InferenceSession(path, so, providers=["CPUExecutionProvider"])
        self.names = [o.name for o in self.sess.get_outputs()]
        self.w, self.h = size
        self.pw, self.ph = ((self.w - 1) // 32 + 1) * 32, ((self.h - 1) // 32 + 1) * 32
        self.score, self.nms, self.top_k = score, nms, top_k

    def detect(self, bgr):
        blob = np.zeros((1, 3, self.ph, self.pw), np.float32)     # padded to a multiple of 32
        blob[0, :, :self.h, :self.w] = bgr.transpose(2, 0, 1)
        out = dict(zip(self.names, self.sess.run(None, {"input": blob})))
        boxes, scores = [], []
        for st in self.STRIDES:
            cols = self.pw // st
            sc = np.sqrt(np.clip(out["cls_%d" % st].reshape(-1), 0, 1) *
                         np.clip(out["obj_%d" % st].reshape(-1), 0, 1))
            keep = np.nonzero(sc >= self.score)[0]
            if not len(keep):
                continue
            bb = out["bbox_%d" % st].reshape(-1, 4)[keep]
            cx, cy = (keep % cols + bb[:, 0]) * st, (keep // cols + bb[:, 1]) * st
            w, h = np.exp(bb[:, 2]) * st, np.exp(bb[:, 3]) * st
            boxes.append(np.stack([cx - w / 2, cy - h / 2, w, h], 1))
            scores.append(sc[keep])
        if not boxes:
            return None
        b, s = np.concatenate(boxes), np.concatenate(scores)
        order, picked = np.argsort(-s), []
        while len(order) and len(picked) < self.top_k:              # non-maximum suppression
            i, rest = order[0], order[1:]
            picked.append(i)
            x1, y1 = np.maximum(b[i, 0], b[rest, 0]), np.maximum(b[i, 1], b[rest, 1])
            x2 = np.minimum(b[i, 0] + b[i, 2], b[rest, 0] + b[rest, 2])
            y2 = np.minimum(b[i, 1] + b[i, 3], b[rest, 1] + b[rest, 3])
            inter = np.clip(x2 - x1, 0, None) * np.clip(y2 - y1, 0, None)
            iou = inter / (b[i, 2] * b[i, 3] + b[rest, 2] * b[rest, 3] - inter + 1e-9)
            order = rest[iou <= self.nms]
        return np.concatenate([b[picked], s[picked, None]], 1)


class FaceTracker:
    def __init__(self, cam, link, log):
        self.cam = cam
        self.link = link
        self.log = log
        self.cfg = {"flip_x": False, "flip_y": False}
        try:
            with open(SETTINGS) as f:
                self.cfg.update({k: bool(v) for k, v in json.load(f).items() if k in self.cfg})
        except (OSError, ValueError):
            pass
        self._on = False
        self._thread = None
        self._det = None
        self.state = {"on": False, "face": False, "yaw": 0, "pitch": 0, "fps": 0.0, "ms": 0.0,
                      "error": "", "why_off": "", "engine": ""}
        self._box = None                 # (x, y, w, h) in the full picture, for the overlay
        self._box_t = 0.0
        cam.overlays.append(self._draw)

    # ── on / off ─────────────────────────────────────────────────────────
    def start(self):
        if self._on:
            return
        self._on = True
        self.state.update(on=True, error="", why_off="")
        self._thread = threading.Thread(target=self._run, name="face", daemon=True)
        self._thread.start()

    def stop(self, why="off"):
        if not self._on:
            return
        self._on = False
        self.state.update(on=False, why_off=why)
        self.log("face: stopped (%s)" % why)

    def set(self, changes):
        for k in ("flip_x", "flip_y"):
            if k in changes:
                self.cfg[k] = bool(changes[k])
        try:
            with open(SETTINGS, "w") as f:
                json.dump(self.cfg, f)
        except OSError:
            pass
        if "on" in changes:
            self.start() if changes["on"] else self.stop("off")

    # ── the loop ─────────────────────────────────────────────────────────
    def _detector(self):
        """YuNet through OpenCV if its dnn module is there, else through onnxruntime"""
        if self._det is not None:
            return self._det
        if cv2 is None:
            raise RuntimeError("no OpenCV in the app")
        if not os.path.exists(MODEL):
            raise RuntimeError("no face model (%s)" % MODEL)
        try:
            det = cv2.FaceDetectorYN.create(MODEL, "", (W, H), MIN_SCORE, 0.3, 5)
            self._det = lambda img: det.detect(img)[1]
            self.state["engine"] = "OpenCV"
        except Exception:                         # OpenCV without dnn (the UNO Q's)
            if not pylibs.have("onnxruntime"):
                self.state["error"] = "installing the face engine (once, ~25 MB)\u2026"
                ok, err = pylibs.install("onnxruntime", "onnxruntime", lambda m: self.log("face: " + m))
                if not ok:
                    raise RuntimeError(err)
                self.state["error"] = ""
            self._det = YuNetORT(MODEL, (W, H), MIN_SCORE).detect
            self.state["engine"] = "onnxruntime"
        return self._det

    def _look(self, yaw, pitch):
        try:
            self.link.http("GET", "/v1/robot/look?yaw=%d&pitch=%d" % (yaw, pitch), "")
        except Exception as e:
            self.state["error"] = "robot: %s" % e

    def _wake(self):
        """stand up first if resting: the look of a lying robot would be used up by the wake-up"""
        try:
            st, _, txt = self.link.http("GET", "/v1/robot/power", "")
            if st == 200 and json.loads(txt).get("state") != "holding":
                self.link.http("POST", "/v1/robot/power", '{"action":"wake"}')
                time.sleep(2.0)
        except Exception:
            pass

    def _run(self):
        st = self.state
        try:
            det = self._detector()
        except Exception as e:
            st.update(error=str(e), on=False)
            self._on = False
            self.log("face: %s" % e)
            return
        self.log("face: following faces")
        self._wake()
        yaw = pitch = 0.0
        sent = None
        seq = -1
        last_face = time.monotonic()
        n, t0 = 0, time.monotonic()
        while self._on:
            t_step = time.monotonic()
            self.cam.want()                       # keeps the camera on while it looks
            seq, frame = self.cam.frame_newer(seq, 1.0)
            if not self._on:
                break
            if frame is None:
                st["error"] = self.cam.status().get("error") or "waiting for the camera"
                time.sleep(0.2)
                continue
            st["error"] = ""
            fh, fw = frame.shape[:2]
            small = cv2.resize(frame, (W, H), interpolation=cv2.INTER_AREA)
            t = time.monotonic()
            faces = det(small)
            st["ms"] = round((time.monotonic() - t) * 1000, 1)
            n += 1
            if time.monotonic() - t0 >= 2.0:
                st["fps"] = round(n / (time.monotonic() - t0), 1)
                n, t0 = 0, time.monotonic()
            if faces is not None and len(faces):
                x, y, w, h = max(faces, key=lambda f: f[2] * f[3])[:4]
                last_face = time.monotonic()
                st["face"] = True
                sx, sy = fw / W, fh / H
                self._box, self._box_t = (int(x * sx), int(y * sy), int(w * sx), int(h * sy)), time.monotonic()
                ex = (x + w / 2 - W / 2) / (W / 2)            # -1 (left) .. 1 (right)
                ey = (H / 2 - (y + h / 2)) / (H / 2)          # -1 (down) .. 1 (up)
                if self.cfg["flip_x"]:
                    ex = -ex
                if self.cfg["flip_y"]:
                    ey = -ey
                if abs(ex) > DEADBAND:
                    yaw += GAIN * ex * YAW_MAX
                if abs(ey) > DEADBAND:
                    pitch += GAIN * ey * PITCH_MAX
            else:
                st["face"] = False
                if time.monotonic() - last_face > LOST_S:     # gone: slowly back to straight ahead
                    yaw *= 0.85
                    pitch *= 0.85
            yaw = max(-YAW_MAX, min(YAW_MAX, yaw))
            pitch = max(-PITCH_MAX, min(PITCH_MAX, pitch))
            cmd = (int(round(yaw)), int(round(pitch)))
            if abs(cmd[0]) < 1 and abs(cmd[1]) < 1:
                cmd = (0, 0)
            if cmd != sent and self._on:
                self._look(*cmd)
                sent = cmd
            st["yaw"], st["pitch"] = cmd
            time.sleep(max(0.0, 1.0 / RATE_HZ - (time.monotonic() - t_step)))
        if sent not in (None, (0, 0)) and st.get("why_off") in ("off", "stop"):
            self._look(0, 0)                      # straight ahead again (not when a move took over)
        st.update(face=False, yaw=0, pitch=0)
        self._box = None

    def _draw(self, frame):
        b = self._box
        if b is None or not self._on or time.monotonic() - self._box_t > 0.5:
            return
        x, y, w, h = b
        cv2.rectangle(frame, (x, y), (x + w, y + h), (0, 225, 255), 3)

    def status(self):
        return dict(self.state, flip_x=self.cfg["flip_x"], flip_y=self.cfg["flip_y"])


def stop_for_move(why):
    """something else moves the robot now (voice command, the web app's sticks / moves)"""
    if TRACKER is not None:
        TRACKER.stop(why)


def register(app, cam, link, log):
    global TRACKER
    t = TRACKER = FaceTracker(cam, link, log)

    @app.get("/v1/face/status")
    async def face_status():
        return JSONResponse(t.status(), headers={"Cache-Control": "no-store"})

    @app.post("/v1/face")
    async def face_set(request: Request):
        try:
            body = await request.json()
        except Exception:
            body = {}
        t.set(body if isinstance(body, dict) else {})
        return JSONResponse(dict(t.status(), ok=True))

    return t
