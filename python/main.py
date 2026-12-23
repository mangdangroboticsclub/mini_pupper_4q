"""mpx_unoq -- Mini Pupper on the Arduino UNO Q, behaving like the ESP32-S3 firmware
(mpv2onlyRL): the same movement code on the MCU and the same web app here.

Open http://<board>:7000 for the ESP's web app (pwa-claw, in assets/). The routes
it calls are answered by esp_api.py; the robot and Servo Studio ones by the sketch.

Files in the app folder:
  nvs.json        what the ESP kept in NVS: calibration, config, current caps
  settings.json   this app's own settings, including cloud.url / cloud.enroll / cloud.chat
  .identity/      the software-backed robot identity (never serve or publish it)
  fs/             the robot's own files, as the ESP's LittleFS: installed skills (.wasm/.mpxe),
                  Lua scripts (lua/), the Local brain's sessions and intent cache (agent/)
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
from claw.hub import ChatHub                            # noqa: E402  (cloud chat + the Local brain)
import claw                                            # noqa: E402
import backflip_test                                   # noqa: E402  (the Skills tab's Backflip test)
import qwiic                                           # noqa: E402  (the Qwiic connector, the LED Matrix)
import web_speed                                       # noqa: E402  (the app's files compressed + 304)
import policy_net                                      # noqa: E402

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
web_speed.install(ui.app, camera.ASSETS)   # the web app's own files gzip-compressed and revalidated (ETag / 304)
identity_manager = None
enrollment = None
cloud_chat = None
try:
    cloud = settings.get("cloud", {})
    if not isinstance(cloud, dict):
        raise IdentityError("cloud settings must be an object")
    cloud_url = os.environ.get("MPX_CLOUD_URL", cloud.get("url", DEFAULT_CLOUD_URL))
    # Enrollment (the robot's key, sealed, to the cloud: what the Store needs to sell to and install on this robot)
    # is on, as on the ESP. "cloud": {"enroll": false} in settings.json or MPX_ENROLL=0 turns it off.
    enroll_env = os.environ.get("MPX_ENROLL", "").lower()
    enroll_enabled = (enroll_env in ("1", "true", "yes")) if enroll_env else bool(cloud.get("enroll", True))
    identity_manager = IdentityManager(
        link,
        BASE,
        cloud_url=cloud_url,
        app_version=os.environ.get("MPX_APP_VERSION", "mpx-unoq/1"),
        log=log,
    )
    enrollment = EnrollmentService(identity_manager, enabled=enroll_enabled, log=log)
    chat_enabled = os.environ.get("MPX_CLOUD_CHAT", "").lower() in ("1", "true", "yes") or bool(cloud.get("chat", False))
    cloud_chat = ChatHub(identity_manager, enabled=chat_enabled, log=log)
except (IdentityError, ValueError):
    log("cloud identity configuration is invalid; enrollment is disabled")


def _face(app):
    face_track.register(app, camera.CAMERA, link, log)
    esp_api.MOVE_LISTENERS.append(face_track.stop_for_move)


VOICE = []


def _voice(app):
    v = voice.register(app, link, log)
    VOICE.append(v)
    esp_api.GAIT_LISTENERS.append(v.on_web_gait)
    camera.PAGE_SCRIPTS.append("/v1/voice/ui.js")
    camera.PAGE_SCRIPTS.append("/v1/ui/home.js")     # the Camera & voice card (home_ui.js)

def _backflip(app):
    backflip_test.register(app, link, log)
    camera.PAGE_SCRIPTS.append("/v1/ui/skills.js")    # its card on the Skills tab (skills_ui.js)


def _qwiic(app):
    q = qwiic.register(app, link, settings, log, busy=policy_net.running)
    backflip_test.RESULT_LISTENERS.append(lambda landed: q.sound("happy" if landed else "sad"))
    camera.PAGE_SCRIPTS.append("/v1/ui/qwiic.js")     # its card on the Settings tab (qwiic_ui.js)


def _claw(app):
    try:
        ctx = claw.setup(app, settings, identity_manager, cloud_chat, log, BASE,
                         busy=lambda: "an RL skill is running" if policy_net.running() else None,
                         voice_getter=lambda: VOICE[0] if VOICE else None,
                         policies=policies, link=link)
        esp_api.GAIT_INTERCEPT.append(claw.api.gait_intercept(ctx))
        esp_api.POLICY_UPLOAD.append(ctx.rl.upload)                 # mpx rl upload, the Store's RL skills
        esp_api.POLICY_ACTIONS["custom_remove"] = lambda body: ctx.rl.remove()
        esp_api.POLICY_ACTIONS["getup_builtin"] = lambda body: ctx.rl.getup_builtin()
        link.on_ready.append(ctx.rl.at_sketch_start)
        esp_api.POLICY_FILTERS.append(ctx.rl.policy_filter)       # a format 2 walk's limits (forward only)
        esp_api.POLICY_SELECTED.append(ctx.rl.on_selected)
    except Exception as e:                           # the robot still works without them
        log("claw: skills / Lua / Local brain not started: %s" % e)


esp_api.register(ui.app, link, settings, log,
                 extra=[lambda app: display_api.register(app, link, log, BASE),
                        lambda app: camera.register(app, log),      # the camera window (camera.py)
                        lambda app: _face(app),                     # "Look at me" (face_track.py)
                        lambda app: _voice(app),                    # headset sounds + voice commands
                        lambda app: _claw(app),                     # skills, Lua, Local brain (claw/)
                        lambda app: _backflip(app),                 # the Skills tab's Backflip test
                        lambda app: _qwiic(app)],                   # the Qwiic connector (qwiic.py)
                 identity=identity_manager,
                 cloud_chat=cloud_chat)
if enrollment is not None:
    enrollment.start()
log("web app on port 7000; waiting for the sketch")
App.run()
