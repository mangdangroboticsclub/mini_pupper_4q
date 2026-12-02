"""pylibs.py -- Python packages the app installs on demand, into .pylibs/ in the app folder

The speech engine (vosk, voice.py) and the face engine (onnxruntime, face_track.py)
are installed from the web app the first time they are needed, not by
requirements.txt: App Lab refuses to start the whole robot app when an install
there fails (no network, a slow mirror). .pylibs/ stays on the board.
"""
import importlib
import os
import shutil
import subprocess
import sys

LIBS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".pylibs")
if os.path.isdir(LIBS_DIR) and LIBS_DIR not in sys.path:
    sys.path.append(LIBS_DIR)


def have(module):
    try:
        importlib.import_module(module)
        return True
    except Exception:
        return False


def install(package, module, log=None):
    """pip-install <package> into .pylibs/ unless <module> imports already: (ok, error)"""
    if have(module):
        return True, ""
    os.makedirs(LIBS_DIR, exist_ok=True)
    tries = []
    if shutil.which("uv"):
        tries.append(["uv", "pip", "install", "--python", sys.executable, "--target", LIBS_DIR, package])
    tries.append([sys.executable, "-m", "pip", "install", "--target", LIBS_DIR, package])
    err = "failed"
    for cmd in tries:
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
            if r.returncode == 0:
                if LIBS_DIR not in sys.path:
                    sys.path.append(LIBS_DIR)
                importlib.invalidate_caches()
                if have(module):
                    if log:
                        log("installed %s" % package)
                    return True, ""
            lines = (r.stderr or r.stdout).strip().splitlines()
            err = lines[-1][:200] if lines else "failed"
        except Exception as e:
            err = str(e)[:200]
    if log:
        log("could not install %s: %s" % (package, err))
    return False, "could not install %s: %s" % (package, err)
