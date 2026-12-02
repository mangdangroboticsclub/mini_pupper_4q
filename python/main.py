"""mpx_unoq -- Mini Pupper on the Arduino UNO Q, behaving like the ESP32-S3 firmware
(mpv2onlyRL): the same movement code on the MCU and the same web app here.

Open http://<board>:7000 for the ESP's web app (pwa-claw, in assets/). The routes
it calls are answered by esp_api.py; the robot and Servo Studio ones by the sketch.

Files in the app folder:
  nvs.json        what the ESP kept in NVS: calibration, config, current caps
  settings.json   this app's own settings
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


def _face(app):
    face_track.register(app, camera.CAMERA, link, log)
    esp_api.MOVE_LISTENERS.append(face_track.stop_for_move)


def _voice(app):
    v = voice.register(app, link, log)
    esp_api.GAIT_LISTENERS.append(v.on_web_gait)
    camera.PAGE_SCRIPTS.append("/v1/voice/ui.js")
    camera.PAGE_SCRIPTS.append("/v1/ui/home.js")     # the Camera & voice card (home_ui.js)

esp_api.register(ui.app, link, settings, log,
                 extra=[lambda app: display_api.register(app, link, log, BASE),
                        lambda app: camera.register(app, log),      # the camera window (camera.py)
                        lambda app: _face(app),                     # "Look at me" (face_track.py)
                        lambda app: _voice(app)])                   # headset sounds + voice commands
log("web app on port 7000; waiting for the sketch")
App.run()
