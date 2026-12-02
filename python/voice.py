"""voice.py -- the robot's voice and ears: sounds on a Bluetooth headset, voice commands

Sounds: barks, chirps and whines when it does a command, when a Quick action starts
in the web app, when the battery runs low, and from the sound board. Your own .wav
files in the app folder's sounds/ (bark.wav, happy.wav, ...) replace the built-in ones.

Voice commands (COMMANDS below): "sit", "dance", "forward", "stop", "picture" ...
  * Hold to talk: the phone records while the button is held (voice_ui.js) and sends
    the audio here (/v1/voice/ptt). The wake word is not needed.
  * Always listening: a microphone on the board (USB, or the Media Carrier jack) and
    the wake word first: "puppy, sit".
Speech is recognised on the board, offline, by Vosk (small English model, ~45 MB),
limited to the words of COMMANDS: fast on the UNO Q and hard to confuse. Vosk and its
model are installed from the web app (Set up speech) into .pylibs/ and models/, not
by requirements.txt: a failed install there would stop the whole robot app.

Moves: the same requests as the web app (compact JSON: the sketch's json_get_str()
wants "mode":"x" with no space). The robot is woken first if it is resting; walking
uses the MOVE stick's /v1/robot/joy at 10 Hz; "stop" ends walking, moves and RL runs.

Audio: through PipeWire, which App Lab runs on the board and shares with the app
(/run/user/1000/pipewire-0; ALSA device "pipewire:NODE=<node>"). A paired headset
(tools/setup_bt_audio.sh) is bluez_output.* there. The headset is kept in music mode
(A2DP): headset mode (HFP) passes no audio on the UNO Q. No headset: the board's jacks.

Routes (register): /v1/voice/status, /v1/voice/settings (GET/POST), /v1/voice/say?s=bark,
/v1/voice/ptt (POST audio), /v1/voice/model (POST: set up speech), /v1/voice/a2dp and
/v1/voice/hfp (POST: headset mode), /v1/voice/devices, /v1/voice/test?text=puppy+sit,
/v1/voice/ui.js. Settings are kept in voice.json in the app folder.
"""
import json
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import wave
import zipfile

import numpy as np

try:
    import alsaaudio
except Exception:               # not in the container: status says so
    alsaaudio = None

from fastapi import Request
from fastapi.responses import JSONResponse, Response

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(HERE)
SETTINGS = os.path.join(APP, "voice.json")
SOUNDS_DIR = os.path.join(APP, "sounds")
MODELS_DIR = os.path.join(APP, "models")
LIBS_DIR = os.path.join(APP, ".pylibs")     # vosk, installed from the web app (not requirements.txt:
                                            # a failed install there would stop the whole robot app)
if os.path.isdir(LIBS_DIR) and LIBS_DIR not in sys.path:
    sys.path.append(LIBS_DIR)
MODEL_NAME = "vosk-model-small-en-us-0.15"
MODEL_URL = "https://alphacephei.com/vosk/models/%s.zip" % MODEL_NAME
RATE = 16000

# ── what it understands ──────────────────────────────────────────────────
# phrase -> (what it does, seconds, sound)
#   "joy:f,s,t"  walk like the MOVE stick (f forward, s left, t turn left; -1..1) for <seconds>
#   "<move>"     a move / trick, as the app's Quick actions start it (POST /v1/robot/gait)
#   "rest"/"wake" lie down (servos off) / stand up (POST /v1/robot/power)
#   "stop"       stop walking or a move
#   "photo"      take a picture with the camera (photos/ in the app folder)
#   None         only the sound
COMMANDS = [
    (("stop",),             ("stop", 0, "chirp")),
    (("halt",),             ("stop", 0, "chirp")),
    (("freeze",),           ("stop", 0, "chirp")),
    (("enough",),           ("stop", 0, "chirp")),
    (("wait",),             ("stop", 0, "chirp")),
    (("stand",),            ("wake", 0, "ok")),
    (("stand", "up"),       ("wake", 0, "ok")),
    (("wake", "up"),        ("wakeup", 0, "happy")),
    (("lie", "down"),       ("rest", 0, "ok")),
    (("down",),             ("rest", 0, "ok")),
    (("sleep",),            ("rest", 0, "whine")),
    (("forward",),          ("joy:0.8,0,0", 3.0, "ok")),
    (("go",),               ("joy:0.8,0,0", 3.0, "ok")),
    (("come", "here"),      ("joy:0.8,0,0", 3.0, "happy")),
    (("back",),             ("joy:-0.6,0,0", 2.0, "ok")),
    (("turn", "left"),      ("joy:0,0,0.8", 2.0, "ok")),
    (("left",),             ("joy:0,0,0.8", 2.0, "ok")),
    (("turn", "right"),     ("joy:0,0,-0.8", 2.0, "ok")),
    (("right",),            ("joy:0,0,-0.8", 2.0, "ok")),
    (("sit",),              ("paw", 0, "bark")),
    (("sit", "up"),         ("situp", 0, "bark")),
    (("paw",),              ("paw", 0, "bark")),
    (("give", "paw"),       ("paw", 0, "bark")),
    (("dance",),            ("trot", 0, "happy")),
    (("shake",),            ("shake", 0, "bark")),
    (("bow",),              ("bow", 0, "bark")),
    (("dig",),              ("dig", 0, "bark")),
    (("look",),             ("look", 0, "ok")),
    (("look", "around"),    ("look", 0, "ok")),
    (("scratch",),          ("scratch", 0, "bark")),
    (("scared",),           ("cower", 0, "whine")),
    (("jump",),             ("jump", 0, "happy")),
    (("spin",),             ("chase", 0, "happy")),
    (("push", "up"),        ("pushup", 0, "ok")),
    (("picture",),          ("photo", 0, "shutter")),
    (("take", "picture"),   ("photo", 0, "shutter")),
    (("photo",),            ("photo", 0, "shutter")),
    (("cheese",),           ("photo", 0, "shutter")),
    (("speak",),            (None, 0, "bark")),
    (("hello",),            (None, 0, "happy")),
    (("good", "boy"),       (None, 0, "happy")),
    (("good", "dog"),       (None, 0, "happy")),
]
WAKE_WORDS = ["puppy", "doggy", "buddy", "robot"]

DEFAULTS = {
    "listen": False,          # the microphone and the speech recogniser run
    "need_wake": True,        # "puppy, sit": only commands after the wake word
    "wake_word": "puppy",
    "moves": True,            # a command moves the robot (off: it only answers with a sound)
    "sounds": True,           # the robot makes sounds at all
    "action_sounds": True,    # a sound when a Quick action / move starts from the web app
    "battery_sound": True,
    "volume": 0.8,
    "output": "auto",         # auto: the Bluetooth headset if there is one, else PipeWire's default
    "bt_mic": False,          # use the headset's microphone (headset mode / HFP). Off: on the UNO Q the
                              # headset-mode audio goes to the chip's PCM pins, not to Linux: no sound,
                              # no microphone. The headset then stays in music mode (A2DP) for the sounds.
}


def _clean(d):
    out = dict(DEFAULTS)
    for k, v in (d or {}).items():
        if k not in DEFAULTS:
            continue
        dv = DEFAULTS[k]
        if isinstance(dv, bool):
            out[k] = v in (True, 1, "1", "true", "on")
        elif isinstance(dv, float):
            try:
                out[k] = min(1.0, max(0.0, float(v)))
            except (TypeError, ValueError):
                pass
        elif k == "wake_word":
            out[k] = v if v in WAKE_WORDS else dv
        elif k == "output":
            out[k] = v if v in ("auto", "bluetooth", "default") else dv
    return out


# ── the built-in sounds (16 kHz mono float, -1..1) ──────────────────────
def _env(n, attack, release):
    e = np.ones(n, np.float32)
    a, r = max(1, int(attack * RATE)), max(1, int(release * RATE))
    e[:a] = np.linspace(0, 1, a)
    e[-r:] *= np.linspace(1, 0, r)
    return e


def _sweep(f0, f1, dur, shape="exp"):
    n = int(dur * RATE)
    t = np.arange(n) / RATE
    f = f0 * (f1 / f0) ** (t / dur) if shape == "exp" else np.linspace(f0, f1, n)
    return np.sin(2 * np.pi * np.cumsum(f) / RATE).astype(np.float32), f


def _woof(f_hi=520.0, f_lo=260.0, dur=0.22, seed=0):
    """one bark: a harmonic voice whose pitch drops, with breathy noise, through a mouth-like resonance"""
    rng = np.random.default_rng(seed)
    n = int(dur * RATE)
    t = np.arange(n) / RATE
    f = f_lo + (f_hi - f_lo) * np.exp(-t / (dur * 0.35))
    ph = 2 * np.pi * np.cumsum(f) / RATE
    v = sum(np.sin(k * ph) / k ** 1.1 for k in range(1, 9))
    noise = rng.standard_normal(n)
    noise = np.convolve(noise, np.ones(6) / 6, "same")
    x = 0.8 * v / 2.5 + 0.35 * noise
    # a resonance around 900 Hz (two-pole filter)
    r, w = 0.96, 2 * np.pi * 900 / RATE
    a1, a2 = -2 * r * math.cos(w), r * r
    y = np.zeros(n)
    y1 = y2 = 0.0
    for i in range(n):
        y0 = x[i] - a1 * y1 - a2 * y2
        y[i] = y0
        y2, y1 = y1, y0
    y = y / (np.max(np.abs(y)) + 1e-9)
    return (y * _env(n, 0.008, dur * 0.6)).astype(np.float32)


def _gap(s):
    return np.zeros(int(s * RATE), np.float32)


def _builtin_sounds():
    s = {}
    s["bark"] = np.concatenate([_woof(seed=1), _gap(0.09), _woof(560, 270, 0.2, seed=2)])
    s["happy"] = np.concatenate([_woof(900, 600, 0.12, seed=3), _gap(0.05),
                                 _woof(980, 650, 0.12, seed=4), _gap(0.05), _woof(1050, 700, 0.14, seed=5)])
    c, _ = _sweep(900, 1900, 0.13)
    s["chirp"] = c * _env(len(c), 0.005, 0.05) * 0.7
    a, _ = _sweep(880, 880, 0.08, "lin")
    b, _ = _sweep(1320, 1320, 0.11, "lin")
    s["ok"] = np.concatenate([a * _env(len(a), 0.005, 0.03), _gap(0.03), b * _env(len(b), 0.005, 0.05)]) * 0.6
    w, f = _sweep(700, 380, 0.45)
    s["confused"] = (w * (1 + 0.25 * np.sin(2 * np.pi * 9 * np.arange(len(w)) / RATE)) / 1.25
                     * _env(len(w), 0.02, 0.15) * 0.6).astype(np.float32)
    n = int(0.9 * RATE)
    t = np.arange(n) / RATE
    f = 1100 - 380 * t / 0.9 + 40 * np.sin(2 * np.pi * 6 * t)
    s["whine"] = (np.sin(2 * np.pi * np.cumsum(f) / RATE) * _env(n, 0.08, 0.3) * 0.5).astype(np.float32)
    notes = [523.25, 659.25, 783.99, 1046.5]
    parts = []
    for fr in notes:
        x, _ = _sweep(fr, fr, 0.1, "lin")
        parts += [x * _env(len(x), 0.005, 0.06) * 0.55, _gap(0.02)]
    s["ready"] = np.concatenate(parts)
    s["whee"] = np.concatenate([_sweep(500, 1500, 0.35)[0] * _env(int(0.35 * RATE), 0.02, 0.1) * 0.6])
    rng = np.random.default_rng(7)
    def click(n, f):
        x = rng.standard_normal(n) * np.exp(-np.arange(n) / (n / 5))
        return np.convolve(x, np.ones(f) / f, "same")
    sh = np.concatenate([click(int(0.025 * RATE), 3), _gap(0.06), click(int(0.04 * RATE), 6)])
    s["shutter"] = (sh / (np.max(np.abs(sh)) + 1e-9) * 0.7).astype(np.float32)
    return {k: v.astype(np.float32) for k, v in s.items()}


SOUND_NAMES = ["bark", "happy", "chirp", "ok", "confused", "whine", "ready", "whee", "shutter"]


def _read_wav(path):
    with wave.open(path, "rb") as w:
        ch, sw, sr, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        raw = w.readframes(n)
    if sw == 2:
        x = np.frombuffer(raw, "<i2").astype(np.float32) / 32768.0
    elif sw == 1:
        x = (np.frombuffer(raw, np.uint8).astype(np.float32) - 128) / 128.0
    elif sw == 4:
        x = np.frombuffer(raw, "<i4").astype(np.float32) / 2147483648.0
    else:
        raise ValueError("%d-byte samples" % sw)
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    if sr != RATE and len(x) > 1:
        m = int(len(x) * RATE / sr)
        x = np.interp(np.linspace(0, len(x) - 1, m), np.arange(len(x)), x).astype(np.float32)
    return x[: RATE * 6]           # at most 6 s


# ── PipeWire: which device is the headset ───────────────────────────────
def _pw_dump():
    try:
        r = subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=5)
        if r.returncode != 0 or not r.stdout.strip():
            return None                       # PipeWire not reachable (started after the app?)
        objs = json.loads(r.stdout)
        return objs if objs else None
    except Exception:
        return None


def audio_devices():
    """{"sinks": [...], "sources": [...], "bt": [...]} from PipeWire (None: PipeWire not reachable)"""
    objs = _pw_dump()
    if objs is None:
        return None
    sinks, sources, bt = [], [], []
    for o in objs:
        info = o.get("info") or {}
        props = info.get("props") or {}
        if o.get("type") == "PipeWire:Interface:Node":
            mc = props.get("media.class", "")
            if mc not in ("Audio/Sink", "Audio/Source"):
                continue
            d = {"name": props.get("node.name", ""), "desc": props.get("node.description", ""),
                 "bt": str(props.get("node.name", "")).startswith("bluez_"), "id": o.get("id")}
            (sinks if mc == "Audio/Sink" else sources).append(d)
        elif o.get("type") == "PipeWire:Interface:Device" and props.get("device.api") == "bluez5":
            params = info.get("params") or {}
            profs = [{"index": p.get("index"), "name": p.get("name"), "desc": p.get("description"),
                      "available": p.get("available")} for p in params.get("EnumProfile") or []]
            cur = (params.get("Profile") or [{}])[0]
            bt.append({"id": o.get("id"), "name": props.get("device.description") or props.get("device.alias", ""),
                       "address": props.get("api.bluez5.address", ""), "profiles": profs,
                       "profile": cur.get("name", "")})
    return {"sinks": sinks, "sources": sources, "bt": bt}


def _set_profile(dev, family, what):
    """switch a Bluetooth headset to the best profile of a family (pw-cli, kept by WirePlumber)"""
    cands = [p for p in dev["profiles"] if str(p.get("name", "")).startswith(family)
             and p.get("available") != "no"]
    if not cands:
        return False, "the headset offers no %s profile" % what
    cands.sort(key=lambda p: (p["name"] != family, p["name"]))   # the plain name: the best codec
    if dev["profile"] == cands[0]["name"]:
        return True, cands[0]["name"]
    try:
        r = subprocess.run(["pw-cli", "set-param", str(dev["id"]), "Profile",
                            "{ index: %d, save: true }" % cands[0]["index"]],
                           capture_output=True, text=True, timeout=5)
        if r.returncode != 0:
            return False, (r.stderr or r.stdout).strip()[:200]
    except Exception as e:
        return False, str(e)
    return True, cands[0]["name"]


def set_music_profile(dev):
    """music mode (A2DP): good sound, no microphone. What the robot uses."""
    return _set_profile(dev, "a2dp-sink", "music")


def set_headset_profile(dev):
    """headset mode (HFP): microphone + earpiece. On the UNO Q its audio goes to the
    Bluetooth chip's PCM pins, not to Linux: no sound and no microphone (README)."""
    return _set_profile(dev, "headset-head-unit", "headset (microphone)")


# ── the voice ────────────────────────────────────────────────────────────
class RobotVoice:
    def __init__(self, link, log):
        self.link = link
        self.log = log
        self.cfg = self._load()
        self.sounds = _builtin_sounds()
        self._q = queue.Queue(maxsize=4)
        self._playing_until = 0.0
        self._stop_listen = threading.Event()
        self._listen_thread = None
        self._move_seq = 0
        self._lock = threading.Lock()
        self.state = {"listen": "off", "error": "", "heard": [], "level": 0.0, "armed": False,
                      "mic": "", "speaker": "", "model": self._model_state(), "download": None,
                      "last_command": "", "robot": "", "headset": {"state": "checking"}}
        threading.Thread(target=self._player, name="voice-play", daemon=True).start()
        threading.Thread(target=self._battery_watch, name="voice-batt", daemon=True).start()
        threading.Thread(target=self._headset_watch, name="voice-headset", daemon=True).start()
        if self.cfg["listen"]:
            self.start_listening()

    # settings
    def _load(self):
        try:
            with open(SETTINGS) as f:
                return _clean(json.load(f))
        except (OSError, ValueError):
            return _clean({})

    def set(self, changes):
        new = _clean(dict(self.cfg, **changes))
        old = self.cfg
        self.cfg = new
        try:
            tmp = SETTINGS + ".tmp"
            with open(tmp, "w") as f:
                json.dump(new, f, indent=1)
            os.replace(tmp, SETTINGS)
        except OSError as e:
            self.log("voice: settings not saved: %s" % e)
        if new["listen"] and not old["listen"]:
            self.start_listening()
        elif not new["listen"] and old["listen"]:
            self.stop_listening()
        return new

    # ── output ───────────────────────────────────────────────────────────
    def _sink(self):
        if self.cfg["output"] != "default":
            devs = audio_devices()
            if devs:
                bt = [s for s in devs["sinks"] if s["bt"]]
                if bt:
                    return "pipewire:NODE=" + bt[0]["name"], bt[0]["desc"] or bt[0]["name"]
                if self.cfg["output"] == "bluetooth":
                    return None, "no Bluetooth headset connected"
        return "pipewire", "PipeWire default (jacks)"

    def sound(self, name):
        """the samples of a sound: sounds/<name>.wav if there is one, else the built-in"""
        p = os.path.join(SOUNDS_DIR, name + ".wav")
        if os.path.exists(p):
            try:
                return _read_wav(p)
            except Exception as e:
                self.log("voice: %s: %s" % (p, e))
        return self.sounds.get(name)

    def say(self, name, force=False):
        if not (self.cfg["sounds"] or force):
            return False
        x = self.sound(name)
        if x is None:
            return False
        try:
            self._q.put_nowait((name, x))
            return True
        except queue.Full:
            return False

    def _player(self):
        while True:
            name, x = self._q.get()
            if alsaaudio is None:
                continue
            dev, desc = self._sink()
            self.state["speaker"] = desc
            if dev is None:
                continue
            pcm_data = (np.clip(x * self.cfg["volume"], -1, 1) * 32000).astype("<i2")
            pcm_data = np.concatenate([pcm_data, np.zeros(int(0.15 * RATE), "<i2")])
            dur = len(pcm_data) / RATE
            self._playing_until = time.monotonic() + dur + 0.6
            try:
                pcm = alsaaudio.PCM(type=alsaaudio.PCM_PLAYBACK, mode=alsaaudio.PCM_NORMAL, device=dev,
                                    rate=RATE, channels=1, format=alsaaudio.PCM_FORMAT_S16_LE, periodsize=320)
                b = pcm_data.tobytes()
                step = 320 * 2
                for i in range(0, len(b), step):
                    pcm.write(b[i:i + step])
                try:
                    pcm.drain()
                except Exception:
                    time.sleep(0.1)
                pcm.close()
                self._playing_until = time.monotonic() + 0.4
            except Exception as e:
                self.state["error"] = "speaker: %s" % e
                self.log("voice: speaker %s: %s" % (dev, e))
                time.sleep(0.5)

    # ── robot moves ──────────────────────────────────────────────────────
    def _http(self, method, uri, body=None):
        try:
            # compact, like the web app's JSON.stringify: the sketch's json_get_str() looks
            # for "mode":"..." with no space after the colon
            st, _, txt = self.link.http(method, uri, json.dumps(body, separators=(",", ":"))
                                        if body is not None else "")
        except Exception as e:
            return 503, {"ok": False, "error": str(e)}
        try:
            j = json.loads(txt)
        except ValueError:
            j = {"text": txt}
        if not isinstance(j, dict):
            j = {"value": j}
        if st >= 300 and "ok" not in j:
            j["ok"] = False
        return st, j

    def _gait(self, mode):
        return self._http("POST", "/v1/robot/gait", {"mode": mode})

    def _joy(self, f, s, t):
        return self._http("POST", "/v1/robot/joy", {"f": f, "s": s, "t": t})

    def _awake(self):
        """stand the robot up first if it is lying down / resting (the app's power button does
        the same): a move sent to a resting robot is used up by the wake-up"""
        st, j = self._http("GET", "/v1/robot/power")
        if st != 200 or j.get("state") == "holding":
            return True
        self._http("POST", "/v1/robot/power", {"action": "wake"})
        t0 = time.monotonic()
        while time.monotonic() - t0 < 4.0:
            time.sleep(0.25)
            st, j = self._http("GET", "/v1/robot/power")
            if st == 200 and j.get("state") == "holding":
                time.sleep(0.3)
                return True
        return False

    def do(self, key, words):
        what, secs, snd = key
        said = " ".join(words)
        self.state["last_command"] = said
        self.say(snd)
        if what is None:
            self.log("voice: '%s'" % said)
            return
        if what == "photo":
            threading.Thread(target=self._photo, daemon=True).start()
            return
        if not self.cfg["moves"]:
            self.log("voice: '%s' (moves are off)" % said)
            self.state["robot"] = "moves are off in the settings"
            return
        with self._lock:
            self._move_seq += 1
            seq = self._move_seq
        threading.Thread(target=self._move, args=(what, secs, said, seq), daemon=True).start()

    def _move(self, what, secs, said, seq):
        if what == "stop":
            # everything that can move it: walking (MOVE stick), a move / trick, an RL policy
            self._joy(0, 0, 0)
            st, j = self._gait("none")
            pst, pj = self._http("POST", "/v1/policy", {"action": "stop"})
            self.log("voice: stop -> gait %s, policy %s" % (st, pst))
        elif what in ("rest", "wake"):
            st, j = self._http("POST", "/v1/robot/power", {"action": what})
        else:
            if not self._awake():
                self.state["robot"] = "the robot did not stand up"
            if what.startswith("joy:"):
                f, s_, t = (float(x) for x in what[4:].split(","))
                t_end = time.monotonic() + secs
                st, j = self._joy(f, s_, t)
                while True:
                    time.sleep(0.1)                 # the MOVE stick sends every 100 ms
                    if time.monotonic() >= t_end or self._move_seq != seq:
                        break                       # done, or "stop" / another command came
                    self._joy(f, s_, t)
                if self._move_seq == seq:           # nothing newer: stop walking
                    self._joy(0, 0, 0)
                    self._gait("none")
            else:
                st, j = self._gait(what)
        ok = st < 300 and j.get("ok", True) is not False
        reply = "ok" if ok else (j.get("error") or j.get("text") or "HTTP %s" % st)
        self.state["robot"] = "%s: %s" % (what.split(":")[0] if not what.startswith("joy:") else "walk", reply)
        self.log("voice: '%s' -> %s (%s)" % (said, what, reply))
        if not ok:
            self.say("confused")

    def _photo(self):
        try:
            import camera
            name = camera.take_photo(self.log)
            self.state["robot"] = "photo saved: %s" % name
        except Exception as e:
            self.state["robot"] = "photo: %s" % e
            self.log("voice: photo: %s" % e)
            self.say("confused")

    def on_web_gait(self, mode):
        """a move started from the web app (Quick actions, the move grid): a sound for it"""
        if not (self.cfg["sounds"] and self.cfg["action_sounds"]) or not mode or mode == "none":
            return
        if mode.startswith("backflip"):
            self.say("whee")
        elif mode in ("advance", "back", "left", "right", "turnL", "turnR", "step", "stanford") \
                or mode.startswith("look") or mode.startswith("move") or mode.startswith("height"):
            return                                  # walking and looking: no sound every time
        else:
            self.say("bark")

    def _headset_watch(self):
        """what the panel shows about the headset, every 3 s"""
        while True:
            d = audio_devices()
            if d is None:
                h = {"state": "no_pipewire"}
            elif not d["bt"]:
                h = {"state": "none"}
            else:
                dev = d["bt"][0]
                want_hfp = self.cfg["bt_mic"] and self.cfg["listen"]
                if not want_hfp and str(dev["profile"]).startswith("headset-head-unit") \
                        and time.monotonic() - getattr(self, "_a2dp_try", -99.0) > 30.0:
                    self._a2dp_try = time.monotonic()
                    ok, why = set_music_profile(dev)        # the sounds need music mode on this board
                    self.log("voice: %s -> music mode: %s" % (dev["name"], why if not ok else "ok"))
                    time.sleep(2.0)
                    d = audio_devices() or d
                    dev = (d["bt"] or [dev])[0]
                h = {"state": "connected", "name": dev["name"], "profile": dev["profile"],
                     "mic": any(x["bt"] for x in d["sources"]), "sound": any(x["bt"] for x in d["sinks"])}
            self.state["headset"] = h
            time.sleep(3.0)

    def _battery_watch(self):
        last = 0.0
        while True:
            time.sleep(60)
            if not (self.cfg["sounds"] and self.cfg["battery_sound"]):
                continue
            try:
                st, _, txt = self.link.http("GET", "/v1/robot/battery", "")
                j = json.loads(txt) if st == 200 else {}
            except Exception:
                continue
            if j.get("valid") and isinstance(j.get("percent"), (int, float)) and j["percent"] < 15 \
                    and time.monotonic() - last > 600:
                last = time.monotonic()
                self.log("voice: battery %s%%" % j["percent"])
                self.say("whine")

    # ── listening ────────────────────────────────────────────────────────
    @staticmethod
    def _model_path():
        return os.path.join(MODELS_DIR, MODEL_NAME)

    def _model_state(self):
        return "ready" if os.path.isdir(os.path.join(self._model_path(), "am")) else "missing"

    def _install_vosk(self, st):
        if _have("vosk"):
            return True
        st["step"] = "installing the speech engine (vosk)"
        os.makedirs(LIBS_DIR, exist_ok=True)
        tries = []
        if shutil.which("uv"):
            tries.append(["uv", "pip", "install", "--python", sys.executable, "--target", LIBS_DIR, "vosk"])
        tries.append([sys.executable, "-m", "pip", "install", "--target", LIBS_DIR, "vosk"])
        err = ""
        for cmd in tries:
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
                if r.returncode == 0:
                    if LIBS_DIR not in sys.path:
                        sys.path.append(LIBS_DIR)
                    import importlib
                    importlib.invalidate_caches()
                    if _have("vosk"):
                        self.log("voice: vosk installed")
                        return True
                err = (r.stderr or r.stdout).strip().splitlines()[-1:] or ["failed"]
                err = err[0][:200]
            except Exception as e:
                err = str(e)[:200]
        st["error"] = "could not install vosk: %s" % err
        self.log("voice: " + st["error"])
        return False

    def download_model(self):
        """set up listening: install vosk, download the speech model (once, ~45 MB)"""
        if self.state.get("download") and self.state["download"].get("busy"):
            return
        def run():
            st = {"busy": True, "done": 0, "total": 0, "error": "", "step": ""}
            self.state["download"] = st
            if not self._install_vosk(st):
                st["busy"] = False
                return
            self._unpack_dropped_zip()
            if self._model_state() == "ready":
                st["busy"] = False
                st["step"] = "ready"
                if self.cfg["listen"]:
                    self.stop_listening()
                    time.sleep(0.5)
                    self.start_listening()
                return
            st["step"] = "downloading the speech model"
            os.makedirs(MODELS_DIR, exist_ok=True)
            tmp = os.path.join(MODELS_DIR, MODEL_NAME + ".zip.part")
            try:
                with urllib.request.urlopen(MODEL_URL, timeout=30) as r, open(tmp, "wb") as f:
                    st["total"] = int(r.headers.get("Content-Length") or 0)
                    while True:
                        b = r.read(1 << 16)
                        if not b:
                            break
                        f.write(b)
                        st["done"] += len(b)
                with zipfile.ZipFile(tmp) as z:
                    z.extractall(MODELS_DIR)
                os.remove(tmp)
                self.state["model"] = self._model_state()
                st["step"] = "ready"
                self.log("voice: speech model ready")
                if self.cfg["listen"]:
                    self.stop_listening()
                    time.sleep(0.5)
                    self.start_listening()
            except Exception as e:
                st["error"] = "%s (put %s.zip from %s into %s yourself)" % (e, MODEL_NAME, MODEL_URL, MODELS_DIR)
                self.log("voice: model download: %s" % e)
                try:
                    os.remove(tmp)
                except OSError:
                    pass
            st["busy"] = False
        threading.Thread(target=run, daemon=True).start()

    def _unpack_dropped_zip(self):
        """a model zip copied into models/ by hand: unpack it"""
        z = os.path.join(MODELS_DIR, MODEL_NAME + ".zip")
        if self._model_state() != "ready" and os.path.exists(z):
            try:
                with zipfile.ZipFile(z) as zf:
                    zf.extractall(MODELS_DIR)
                os.remove(z)
            except Exception as e:
                self.log("voice: %s: %s" % (z, e))
        self.state["model"] = self._model_state()

    def start_listening(self):
        t = self._listen_thread
        if t and t.is_alive():
            if not self._stop_listen.is_set():
                return                                # already listening
            t.join(4.0)                               # still closing the microphone
        self._stop_listen.clear()
        self._listen_thread = threading.Thread(target=self._listen, name="voice-listen", daemon=True)
        self._listen_thread.start()

    def stop_listening(self):
        self._stop_listen.set()

    def grammar(self):
        words = set(WAKE_WORDS)
        for phrase, _ in COMMANDS:
            words.update(phrase)
        return sorted(words) + ["[unk]"]

    def parse(self, words):
        """the command in a list of words (longest phrase first), or None"""
        best = None
        for i in range(len(words)):
            for phrase, key in COMMANDS:
                if tuple(words[i:i + len(phrase)]) == phrase and (best is None or len(phrase) > best[0]):
                    best = (len(phrase), key, list(phrase))
            if best:
                return best[1], best[2]
        return None

    def heard(self, text):
        """one thing that was said (the recogniser's final result)"""
        words = [w for w in text.split() if w != "[unk]"]
        if not words:
            return
        h = self.state["heard"]
        h.append({"t": time.time(), "text": " ".join(words)})
        del h[:-8]
        wake = self.cfg["wake_word"]
        now = time.monotonic()
        if self.cfg["need_wake"]:
            if wake in words:
                rest = words[words.index(wake) + 1:]
                cmd = self.parse(rest)
                if cmd:
                    self.state["armed"] = False
                    self.do(cmd[0], cmd[1])
                else:
                    self.state["armed"] = now + 5.0      # "puppy" ... "sit"
                    self.say("chirp")
                return
            if self.state["armed"] and now < self.state["armed"]:
                cmd = self.parse(words)
                self.state["armed"] = False
                if cmd:
                    self.do(cmd[0], cmd[1])
                else:
                    self.say("confused")
            return
        cmd = self.parse(words)
        if cmd:
            self.do(cmd[0], cmd[1])

    _model = None
    _model_lock = threading.Lock()

    def model(self):
        """the Vosk model, loaded once (shared by listening and Hold to talk)"""
        with self._model_lock:
            if self._model is None:
                from vosk import Model, SetLogLevel
                SetLogLevel(-1)
                self._unpack_dropped_zip()
                if self._model_state() != "ready":
                    raise RuntimeError("the speech model is not downloaded yet (Set up speech)")
                RobotVoice._model = Model(self._model_path())
            return self._model

    def recognise(self, pcm16):
        """Hold to talk: what was said in one recording (16 kHz mono s16le), and the command run"""
        from vosk import KaldiRecognizer
        rec = KaldiRecognizer(self.model(), RATE, json.dumps(self.grammar()))
        step = RATE // 5 * 2
        for i in range(0, len(pcm16), step):
            rec.AcceptWaveform(pcm16[i:i + step])
        text = json.loads(rec.FinalResult()).get("text", "")
        words = [w for w in text.split() if w != "[unk]"]
        h = self.state["heard"]
        h.append({"t": time.time(), "text": " ".join(words) or "(nothing)"})
        del h[:-8]
        wake = self.cfg["wake_word"]
        if wake in words:                       # "puppy, sit" works too
            words = words[words.index(wake) + 1:]
        cmd = self.parse(words)
        if cmd:
            self.do(cmd[0], cmd[1])
        else:
            self.say("confused")
        return " ".join(words), (" ".join(cmd[1]) if cmd else "")

    def _mic(self):
        devs = audio_devices()
        if devs and not self.cfg["bt_mic"]:
            other = [x for x in devs["sources"] if not x["bt"] and "monitor" not in x["name"]]
            if other:
                return "pipewire:NODE=" + other[0]["name"], other[0]["desc"] or other[0]["name"]
            return None, ("no microphone on the board (the headset's mic does not reach Linux on the "
                          "UNO Q): use Hold to talk, or plug in a USB microphone")
        if devs:
            for d in devs["bt"]:
                ok, why = set_headset_profile(d)
                if not ok:
                    self.state["error"] = "headset: " + why
            devs = audio_devices() or devs
            bt = [s for s in devs["sources"] if s["bt"]]
            if bt:
                return "pipewire:NODE=" + bt[0]["name"], bt[0]["desc"] or bt[0]["name"]
            if devs["bt"] and self.cfg["output"] != "default":
                time.sleep(1.5)                       # the profile is switching: its input comes next
                devs = audio_devices() or devs
                bt = [s for s in devs["sources"] if s["bt"]]
                if bt:
                    return "pipewire:NODE=" + bt[0]["name"], bt[0]["desc"] or bt[0]["name"]
        return "pipewire", "PipeWire default (jack microphone)"

    def _listen(self):
        st = self.state
        st["listen"] = "starting"
        st["error"] = ""
        try:
            from vosk import KaldiRecognizer
        except Exception:
            st["listen"] = "error"
            st["error"] = "the speech engine is not set up yet (Set up speech)"
            self.log("voice: " + st["error"])
            return
        if alsaaudio is None:
            st["listen"] = "error"
            st["error"] = "no ALSA in the app container"
            return
        self._unpack_dropped_zip()
        if st["model"] != "ready":
            st["listen"] = "error"
            st["error"] = "the speech model is not downloaded yet"
            return
        try:
            model = self.model()
        except Exception as e:
            st["listen"] = "error"
            st["error"] = "speech model: %s" % e
            return
        grammar = json.dumps(self.grammar())
        while not self._stop_listen.is_set():
            dev, desc = self._mic()
            st["mic"] = desc if dev else ""
            if dev is None:
                st["listen"] = "error"
                st["error"] = desc
                self._stop_listen.wait(5.0)
                continue
            try:
                pcm = alsaaudio.PCM(type=alsaaudio.PCM_CAPTURE, mode=alsaaudio.PCM_NORMAL, device=dev,
                                    rate=RATE, channels=1, format=alsaaudio.PCM_FORMAT_S16_LE, periodsize=1600)
            except Exception as e:
                st["listen"] = "error"
                st["error"] = "microphone %s: %s" % (dev, e)
                self._stop_listen.wait(3.0)
                continue
            rec = KaldiRecognizer(model, RATE, grammar)
            st["listen"] = "on"
            st["error"] = ""
            self.log("voice: listening on %s" % desc)
            fails = 0
            try:
                while not self._stop_listen.is_set():
                    n, data = pcm.read()
                    if n <= 0:
                        fails += 1
                        if fails > 30:
                            raise RuntimeError("the microphone stopped (headset off?)")
                        time.sleep(0.01)
                        continue
                    fails = 0
                    x = np.frombuffer(data, "<i2")
                    st["level"] = round(float(np.sqrt(np.mean((x.astype(np.float32) / 32768.0) ** 2))), 4)
                    if time.monotonic() < self._playing_until:
                        rec.Reset()                   # its own bark is not a command
                        continue
                    if rec.AcceptWaveform(data):
                        text = json.loads(rec.Result()).get("text", "")
                        if text:
                            self.heard(text)
            except Exception as e:
                st["listen"] = "error"
                st["error"] = "microphone: %s" % e
                self.log("voice: %s" % e)
                self._stop_listen.wait(2.0)
            finally:
                try:
                    pcm.close()
                except Exception:
                    pass
        st["listen"] = "off"
        st["level"] = 0.0
        self.log("voice: not listening")

    def status(self):
        s = dict(self.state)
        s["model"] = self._model_state()
        s["armed"] = bool(s["armed"] and time.monotonic() < s["armed"])
        s["settings"] = self.cfg
        s["vosk"] = _have("vosk")
        s["alsa"] = alsaaudio is not None
        s["commands"] = [" ".join(p) for p, _ in COMMANDS]
        s["wake_words"] = WAKE_WORDS
        s["sound_names"] = SOUND_NAMES
        s["custom_sounds"] = sorted(f[:-4] for f in os.listdir(SOUNDS_DIR) if f.endswith(".wav")) \
            if os.path.isdir(SOUNDS_DIR) else []
        return s


def _have(mod):
    try:
        __import__(mod)
        return True
    except Exception:
        return False


def register(app, link, log):
    v = RobotVoice(link, log)

    @app.get("/v1/voice/status")
    async def voice_status():
        return JSONResponse(v.status(), headers={"Cache-Control": "no-store"})

    @app.get("/v1/voice/devices")
    async def voice_devices():
        import asyncio
        d = await asyncio.to_thread(audio_devices)
        return JSONResponse({"ok": d is not None, "devices": d,
                             "error": "" if d is not None else "PipeWire is not reachable from the app"},
                            headers={"Cache-Control": "no-store"})

    @app.post("/v1/voice/settings")
    async def voice_settings(request: Request):
        try:
            body = await request.json()
        except Exception:
            body = {}
        return JSONResponse({"ok": True, "settings": v.set(body if isinstance(body, dict) else {})})

    @app.get("/v1/voice/settings")
    async def voice_settings_get():
        return JSONResponse({"ok": True, "settings": v.cfg})

    @app.api_route("/v1/voice/say", methods=["GET", "POST"])
    async def voice_say(s: str = "bark"):
        return JSONResponse({"ok": v.say(s, force=True), "sound": s})

    @app.post("/v1/voice/model")
    async def voice_model():
        v.download_model()
        return JSONResponse({"ok": True})

    @app.post("/v1/voice/hfp")
    async def voice_hfp():
        import asyncio
        v.set({"bt_mic": True})                 # the headset watch keeps it in headset mode now
        d = await asyncio.to_thread(audio_devices)
        if not d or not d["bt"]:
            return JSONResponse({"ok": False, "error": "no Bluetooth headset connected to the board"})
        res = [dict(zip(("ok", "profile"), await asyncio.to_thread(set_headset_profile, dev)), name=dev["name"])
               for dev in d["bt"]]
        return JSONResponse({"ok": all(r["ok"] for r in res), "headsets": res})

    @app.post("/v1/voice/a2dp")
    async def voice_a2dp():
        """music mode: stops listening (the microphone needs headset mode)"""
        import asyncio
        if v.cfg["listen"] and v.cfg["bt_mic"]:
            v.set({"listen": False})
            await asyncio.sleep(0.8)
        v.set({"bt_mic": False})
        d = await asyncio.to_thread(audio_devices)
        if not d or not d["bt"]:
            return JSONResponse({"ok": False, "error": "no Bluetooth headset connected to the board"})
        res = [dict(zip(("ok", "profile"), await asyncio.to_thread(set_music_profile, dev)), name=dev["name"])
               for dev in d["bt"]]
        return JSONResponse({"ok": all(r["ok"] for r in res), "headsets": res})

    @app.post("/v1/voice/ptt")
    async def voice_ptt(request: Request):
        """Hold to talk: the phone's recording, 16 kHz mono s16le"""
        import asyncio
        body = await request.body()
        if len(body) < RATE // 5:
            return JSONResponse({"ok": False, "error": "too short"})
        try:
            text, cmd = await asyncio.to_thread(v.recognise, body[: RATE * 2 * 8])
        except Exception as e:
            return JSONResponse({"ok": False, "error": str(e)})
        return JSONResponse({"ok": True, "text": text, "command": cmd})

    @app.get("/v1/voice/test")
    async def voice_test(text: str = ""):
        """as if it had heard <text>: tests the commands without a microphone"""
        v.heard(re.sub(r"[^a-z ]", " ", text.lower()))
        return JSONResponse({"ok": True, "status": v.status()["last_command"]})

    @app.get("/v1/voice/ui.js")
    async def voice_ui():
        with open(os.path.join(HERE, "voice_ui.js"), "rb") as f:
            return Response(f.read(), media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    v.say("ready")
    return v
