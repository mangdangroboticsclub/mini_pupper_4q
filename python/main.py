"""mpx_unoq -- Mini Pupper on the Arduino UNO Q, behaving like the ESP32-S3 firmware
(mpv2onlyRL): the same movement code on the MCU and the same web app here.

Open http://<board>:7000 for the ESP's web app (pwa-claw, in assets/). The routes
it calls are answered by esp_api.py; the robot and Servo Studio ones by the sketch.

Files in the app folder:
  nvs.json        what the ESP kept in NVS: calibration, config, current caps
  settings.json   this app's own settings, including cloud.url / cloud.enroll / cloud.chat
  .identity/      the software-backed robot identity (never serve or publish it)
  display/        the GIFs you added on the Display page (the built-in ones: python/display_gifs)
"""
import collections
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from arduino.app_utils import App                      # noqa: E402
from arduino.app_bricks.web_ui import WebUI            # noqa: E402

import display_api                                     # noqa: E402
import esp_api                                         # noqa: E402
import camera                                          # noqa: E402
import voice                                           # noqa: E402
import face_track                                      # noqa: E402
from mcu_link import McuLink                           # noqa: E402
from nvs_store import NvsStore                         # noqa: E402
from policy_net import Policies                        # noqa: E402
from identity import DEFAULT_CLOUD_URL, EnrollmentService, IdentityError, IdentityManager  # noqa: E402
from cloud_chat import CloudChatService                   # noqa: E402

BASE = os.path.dirname(HERE)


class Log:
    def __init__(self):
        self.lines = collections.deque(maxlen=300)

    def __call__(self, msg):
        line = time.strftime("%H:%M:%S ") + msg
        self.lines.append(line)
        print(line, flush=True)


class Settings(dict):
    def __init__(self, path):
        super().__init__()
        self.path = path
        try:
            with open(path) as f:
                self.update(json.load(f))
        except (OSError, ValueError):
            pass

    def save(self):
        try:
            with open(self.path, "w") as f:
                json.dump(dict(self), f, indent=2)
        except OSError:
            pass


log = Log()
settings = Settings(os.path.join(BASE, "settings.json"))
nvs = NvsStore(BASE, log)
link = McuLink(nvs, log)
policies = Policies(log)       # the RL networks the sketch asks for (pol_fwd)
ui = WebUI()
identity_manager = None
enrollment = None
cloud_chat = None
try:
    cloud = settings.get("cloud", {})
    if not isinstance(cloud, dict):
        raise IdentityError("cloud settings must be an object")
    cloud_url = os.environ.get("MPX_CLOUD_URL", cloud.get("url", DEFAULT_CLOUD_URL))
    enroll_enabled = os.environ.get("MPX_ENROLL", "").lower() in ("1", "true", "yes") or bool(cloud.get("enroll", False))
    identity_manager = IdentityManager(
        link,
        BASE,
        cloud_url=cloud_url,
        app_version=os.environ.get("MPX_APP_VERSION", "mpx-unoq/1"),
        log=log,
    )
    enrollment = EnrollmentService(identity_manager, enabled=enroll_enabled, log=log)
    chat_enabled = os.environ.get("MPX_CLOUD_CHAT", "").lower() in ("1", "true", "yes") or bool(cloud.get("chat", False))
    cloud_chat = CloudChatService(identity_manager, enabled=chat_enabled, log=log)
except (IdentityError, ValueError):
    log("cloud identity configuration is invalid; enrollment is disabled")


def _face(app):
    face_track.register(app, camera.CAMERA, link, log)
    esp_api.MOVE_LISTENERS.append(face_track.stop_for_move)


def _voice(app):
    v = voice.register(app, link, log)
    esp_api.GAIT_LISTENERS.append(v.on_web_gait)

esp_api.register(ui.app, link, settings, log,
                 extra=[lambda app: display_api.register(app, link, log, BASE),
                        lambda app: camera.register(app, log),      # the camera window (camera.py)
                        lambda app: _face(app),                     # "Look at me" (face_track.py)
                        lambda app: _voice(app)],                   # headset sounds + voice commands
                 identity=identity_manager,
                 cloud_chat=cloud_chat)
if enrollment is not None:
    enrollment.start()
log("web app on port 7000; waiting for the sketch")
App.run()
