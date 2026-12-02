"""camera.py -- the robot's camera in the web app (UNO Media Carrier CAMERA0)

An IMX219 on the Media Carrier's CAMERA0 (enabled with arduino-linux-config and
tools/setup_camera.sh, README "Camera"). Frames come through Arduino's own camera
class (arduino.app_peripherals.camera, "csi:CAMERA0"); without it, through the same
GStreamer pipeline that class builds (libcamerasrc -> appsink, OpenCV).

The camera runs only while someone watches: the first viewer opens it, and it
closes IDLE_STOP_S after the last one went (the soft ISP turns the sensor's raw
frames into colour on the CPU, the same cores the RL networks use). Each frame is
turned 180 degrees if asked (the camera is mounted upside down), gets the picture
settings (white balance, contrast, colour: camera.json) and is JPEG-encoded once
for every viewer. Photos are kept in photos/.

Routes (register): /v1/camera/status, /v1/camera/snapshot.jpg, /v1/camera/stream.mjpg,
/v1/camera/settings (GET; POST {"saturation": 1.4, ...} or {"reset": true}),
/v1/camera/photo (POST: take one), /v1/camera/photos[/<name>[?download=1]],
/v1/camera/photos/<name>/delete (POST); the page parts camera_ui.js (/v1/camera/ui.js)
and home_ui.js (/v1/ui/home.js); and "/" + "/index.html": the ESP web app's page with
PAGE_SCRIPTS added, so assets/ stays as firmware-dev has it. /v1/ so the web app's
service worker never caches them (assets/sw.js).
"""
import asyncio
import json
import os
import re
import threading
import time

import numpy as np

from fastapi import Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

try:
    import cv2
except Exception:              # no OpenCV in the container: status says so
    cv2 = None

HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.join(os.path.dirname(HERE), "assets")
SETTINGS = os.path.join(os.path.dirname(HERE), "camera.json")
PAGE_SCRIPTS = ["/v1/camera/ui.js"]     # added to the web app's page; voice.py adds its own
PHOTOS = os.path.join(os.path.dirname(HERE), "photos")   # pictures taken (button, voice "picture")
CAMERA = None                           # the RobotCamera of register()


def take_photo(log=None):
    """a picture now, saved in photos/ (the camera starts if it was off): its file name"""
    cam = CAMERA
    if cam is None:
        raise RuntimeError("no camera")
    cam.want()
    seq, jpeg = cam.latest()
    seq, jpeg = cam.wait_newer(seq, 8.0)     # a fresh frame, not one from minutes ago
    if jpeg is None:
        raise RuntimeError(cam.status().get("error") or "the camera gave no picture")
    os.makedirs(PHOTOS, exist_ok=True)
    name = time.strftime("photo_%Y%m%d_%H%M%S.jpg")
    tmp = os.path.join(PHOTOS, name + ".part")
    with open(tmp, "wb") as f:
        f.write(jpeg)
    os.replace(tmp, os.path.join(PHOTOS, name))
    if log:
        log("camera: photo %s" % name)
    return name   # the picture settings, kept on the board

# The picture settings (the camera window's sliders): name -> (default, min, max).
# The IMX219 goes through the soft ISP, whose colours come out pale and cool;
# these are applied to every frame before it is encoded, so the stream, the
# photos and every viewer see the same picture.
TUNING = {
    "rotate180":  (True, None, None),   # the camera is mounted upside down in the head
    "auto_wb":    (True, None, None),   # grey-world white balance, follows the room's light
    "brightness": (0.0, -50.0, 50.0),
    "contrast":   (1.15, 0.5, 2.0),
    "saturation": (1.35, 0.0, 2.5),
    "warmth":     (0.0, -50.0, 50.0),   # + more red/less blue, - the other way
    "gamma":      (1.1, 0.5, 2.0),      # > 1 darker mid-tones, < 1 lighter (pale picture: a bit above 1)
}


class RobotCamera:
    IDLE_STOP_S = 10.0

    def __init__(self, log, source="csi:CAMERA0", size=(640, 480), fps=15, quality=70):
        self.log = log
        self.source = source
        self.size = size
        self.fps = fps
        self.quality = quality
        self._cv = threading.Condition()
        self._jpeg = None
        self._bgr = None
        self._seq = 0
        self.overlays = []                   # fn(frame): draws on the streamed picture
        self._err = ""
        self._state = "off"
        self._backend = ""
        self._real_size = None
        self._last_want = 0.0
        self._thread = None
        self._frames = 0
        self._t_first = 0.0
        self._wb = np.ones(3, np.float32)      # grey-world gains, b g r
        self._tune = self._load_tuning()

    # ── picture settings ─────────────────────────────────────────────────
    @staticmethod
    def _clean(d):
        out = {}
        for k, (dflt, lo, hi) in TUNING.items():
            v = d.get(k, dflt)
            if isinstance(dflt, bool):
                out[k] = v in (True, 1, "1", "true", "on")
            else:
                try:
                    out[k] = min(hi, max(lo, float(v)))
                except (TypeError, ValueError):
                    out[k] = dflt
        return out

    def _load_tuning(self):
        try:
            with open(SETTINGS) as f:
                return self._clean(json.load(f))
        except (OSError, ValueError):
            return self._clean({})

    def tuning(self):
        return dict(self._tune)

    def set_tuning(self, changes, reset=False):
        new = self._clean({} if reset else dict(self._tune, **changes))
        self._tune = new
        try:
            tmp = SETTINGS + ".tmp"
            with open(tmp, "w") as f:
                json.dump(new, f, indent=1)
            os.replace(tmp, SETTINGS)
        except OSError as e:
            self.log("camera: settings not saved: %s" % e)
        return new

    def _process(self, frame):
        """the picture settings, on one BGR frame (a few ms at 640x480)"""
        t = self._tune
        if t["rotate180"]:
            frame = cv2.rotate(frame, cv2.ROTATE_180)
        if t["auto_wb"]:
            if self._frames % 5 == 0:          # the room's light changes slowly
                m = frame[::8, ::8].reshape(-1, 3).mean(axis=0) + 1.0
                g = np.clip(m.mean() / m, 0.5, 2.5).astype(np.float32)
                self._wb = 0.8 * self._wb + 0.2 * g
            gains = self._wb.copy()
        else:
            gains = np.ones(3, np.float32)
        w = t["warmth"] / 100.0
        gains *= np.array([1.0 - w, 1.0, 1.0 + w], np.float32)
        x = np.arange(256, dtype=np.float32) / 255.0
        lut = np.empty((256, 1, 3), np.uint8)
        for c in range(3):
            v = x * gains[c]
            v = (v - 0.5) * t["contrast"] + 0.5 + t["brightness"] / 100.0
            v = np.clip(v, 0.0, 1.0) ** t["gamma"]
            lut[:, 0, c] = np.round(v * 255.0).astype(np.uint8)
        frame = cv2.LUT(np.ascontiguousarray(frame), lut)
        sat = t["saturation"]
        if abs(sat - 1.0) > 0.01:
            grey = cv2.cvtColor(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
            frame = cv2.addWeighted(frame, sat, grey, 1.0 - sat, 0.0)
        return frame

    # ── viewers ──────────────────────────────────────────────────────────
    def want(self):
        """a viewer is there: keep the camera open (start it if it is not)"""
        self._last_want = time.monotonic()
        with self._cv:
            if self._thread is None or not self._thread.is_alive():
                self._state = "starting"
                self._thread = threading.Thread(target=self._run, name="camera", daemon=True)
                self._thread.start()

    def latest(self):
        with self._cv:
            return self._seq, self._jpeg

    def frame_newer(self, seq, timeout):
        """the newest picture as a BGR array (after the settings, without overlays), once newer than seq"""
        with self._cv:
            self._cv.wait_for(lambda: self._seq != seq or self._state in ("error", "off"), timeout)
            return self._seq, self._bgr

    def wait_newer(self, seq, timeout):
        with self._cv:
            self._cv.wait_for(lambda: self._seq != seq or self._state in ("error", "off"), timeout)
            return self._seq, self._jpeg

    def status(self):
        el = time.monotonic() - self._t_first if self._t_first else 0
        return {"ok": self._state != "error", "state": self._state, "error": self._err,
                "backend": self._backend, "source": self.source,
                "size": list(self._real_size or self.size), "fps_target": self.fps,
                "fps": round(self._frames / el, 1) if el > 1 else 0.0, "opencv": cv2 is not None}

    # ── the camera ───────────────────────────────────────────────────────
    def _open(self):
        first_err = ""
        try:
            from arduino.app_peripherals.camera import Camera   # App Lab's own camera class
            cam = Camera(self.source, resolution=self.size, fps=self.fps)
            cam.start()
            return "arduino", cam
        except Exception as e:
            first_err = "%s: %s" % (type(e).__name__, e)
        if cv2 is None:
            raise RuntimeError("no camera library (%s) and no OpenCV" % first_err)
        w, h = self.size
        pipe = ("libcamerasrc ! video/x-raw,width=%d,height=%d,framerate=%d/1 ! videoconvert ! "
                "video/x-raw,format=BGR ! appsink drop=true max-buffers=1" % (w, h, self.fps))
        cap = cv2.VideoCapture(pipe, cv2.CAP_GSTREAMER)
        if not cap.isOpened():
            raise RuntimeError("camera class: %s; GStreamer libcamerasrc did not open either" % first_err)
        return "gstreamer", cap

    @staticmethod
    def _read(kind, cam):
        if kind == "arduino":
            return cam.capture()
        ok, frame = cam.read()
        return frame if ok else None

    @staticmethod
    def _close(kind, cam):
        try:
            cam.stop() if kind == "arduino" else cam.release()
        except Exception:
            pass

    def _run(self):
        kind = cam = None
        fails = 0
        try:
            while time.monotonic() - self._last_want < self.IDLE_STOP_S:
                if cam is None:
                    try:
                        kind, cam = self._open()
                        self._backend = kind
                        self._err = ""
                        self._state = "on"
                        self._frames, self._t_first = 0, time.monotonic()
                        self.log("camera on (%s, %s)" % (kind, self.source))
                    except Exception as e:
                        self._err = str(e)[:300]
                        self._state = "error"
                        with self._cv:
                            self._cv.notify_all()
                        self.log("camera: " + self._err)
                        time.sleep(3.0)
                        continue
                try:
                    frame = self._read(kind, cam)
                except Exception as e:
                    frame = None
                    self._err = str(e)[:300]
                if frame is None:
                    fails += 1
                    if fails > 50:                  # about 1 s of nothing: open it again
                        self._close(kind, cam)
                        kind = cam = None
                        fails = 0
                    time.sleep(0.02)
                    continue
                fails = 0
                if cv2 is None:
                    continue
                self._real_size = (frame.shape[1], frame.shape[0])
                try:
                    frame = self._process(frame)
                except Exception as e:          # a bad setting must not stop the picture
                    self._err = "picture settings: %s" % e
                shown = frame
                if self.overlays:                # e.g. face_track.py's box, on the picture only
                    shown = frame.copy()
                    for draw in list(self.overlays):
                        try:
                            draw(shown)
                        except Exception:
                            pass
                ok, buf = cv2.imencode(".jpg", shown, [int(cv2.IMWRITE_JPEG_QUALITY), self.quality])
                if ok:
                    with self._cv:
                        self._bgr = frame
                        self._jpeg = buf.tobytes()
                        self._seq += 1
                        self._frames += 1
                        self._cv.notify_all()
        finally:
            if cam is not None:
                self._close(kind, cam)
                self.log("camera off (nobody watching)")
            with self._cv:
                if self._state != "error":
                    self._state = "off"
                self._cv.notify_all()


def register(app, log):
    global CAMERA
    cam = CAMERA = RobotCamera(log)
    boundary = "mpxframe"

    @app.get("/v1/camera/status")
    async def camera_status():
        return JSONResponse(cam.status(), headers={"Cache-Control": "no-store"})

    @app.get("/v1/camera/settings")
    async def camera_settings_get():
        return JSONResponse({"ok": True, "settings": cam.tuning(),
                             "limits": {k: [lo, hi] for k, (d, lo, hi) in TUNING.items() if lo is not None},
                             "defaults": {k: d for k, (d, lo, hi) in TUNING.items()}},
                            headers={"Cache-Control": "no-store"})

    @app.post("/v1/camera/settings")
    async def camera_settings_set(request: Request):
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        reset = bool(body.pop("reset", False))
        return JSONResponse({"ok": True, "settings": cam.set_tuning(body, reset=reset)},
                            headers={"Cache-Control": "no-store"})

    @app.get("/v1/camera/snapshot.jpg")
    async def camera_snapshot():
        cam.want()
        seq, jpeg = cam.latest()
        if jpeg is None or seq == 0:
            seq, jpeg = await asyncio.to_thread(cam.wait_newer, seq, 8.0)
        if jpeg is None:
            st = cam.status()
            return JSONResponse({"ok": False, "error": st["error"] or "no frame yet"}, status_code=503)
        return Response(jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @app.get("/v1/camera/stream.mjpg")
    async def camera_stream(request: Request):
        async def frames():
            seq = -1
            while not await request.is_disconnected():
                cam.want()
                new, jpeg = await asyncio.to_thread(cam.wait_newer, seq, 2.0)
                if jpeg is None or new == seq:
                    await asyncio.sleep(0.5)        # camera starting, or failed: check again soon
                    continue
                seq = new
                yield (b"--" + boundary.encode() + b"\r\nContent-Type: image/jpeg\r\nContent-Length: "
                       + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n")
        return StreamingResponse(frames(), media_type="multipart/x-mixed-replace; boundary=" + boundary,
                                 headers={"Cache-Control": "no-store"})

    @app.post("/v1/camera/photo")
    async def camera_photo():
        try:
            name = await asyncio.to_thread(take_photo, log)
        except Exception as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=503)
        return JSONResponse({"ok": True, "name": name, "url": "/v1/camera/photos/" + name})

    @app.get("/v1/camera/photos")
    async def camera_photos():
        try:
            names = sorted((f for f in os.listdir(PHOTOS) if f.endswith(".jpg")), reverse=True)
        except OSError:
            names = []
        return JSONResponse({"ok": True, "photos": names[:60], "count": len(names)},
                            headers={"Cache-Control": "no-store"})

    @app.get("/v1/camera/photos/{name}")
    async def camera_photo_file(name: str, download: int = 0):
        if not re.fullmatch(r"photo_[0-9_]+\.jpg", name) or not os.path.exists(os.path.join(PHOTOS, name)):
            return JSONResponse({"ok": False, "error": "no such photo"}, status_code=404)
        with open(os.path.join(PHOTOS, name), "rb") as f:
            data = f.read()
        h = {"Cache-Control": "max-age=86400"}
        if download:
            h["Content-Disposition"] = 'attachment; filename="%s"' % name
        return Response(data, media_type="image/jpeg", headers=h)

    @app.post("/v1/camera/photos/{name}/delete")
    async def camera_photo_delete(name: str):
        p = os.path.join(PHOTOS, name)
        if not re.fullmatch(r"photo_[0-9_]+\.jpg", name) or not os.path.exists(p):
            return JSONResponse({"ok": False, "error": "no such photo"}, status_code=404)
        os.remove(p)
        return JSONResponse({"ok": True})

    @app.get("/v1/ui/home.js")
    async def home_ui():
        with open(os.path.join(HERE, "home_ui.js"), "rb") as f:
            return Response(f.read(), media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    @app.get("/v1/camera/ui.js")
    async def camera_ui():
        with open(os.path.join(HERE, "camera_ui.js"), "rb") as f:
            return Response(f.read(), media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    # the ESP web app's page, with the camera window added
    async def index():
        with open(os.path.join(ASSETS, "index.html"), "r", encoding="utf-8") as f:
            html = f.read()
        tags = "".join('  <script src="%s" defer></script>\n' % u for u in PAGE_SCRIPTS)
        html = html.replace("</body>", tags + "  </body>", 1)
        return Response(html, media_type="text/html", headers={"Cache-Control": "no-cache"})

    app.add_api_route("/", index, methods=["GET"])
    app.add_api_route("/index.html", index, methods=["GET"])
    return cam
