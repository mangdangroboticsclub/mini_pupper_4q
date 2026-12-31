"""tools/claw_test: python/claw against the real sketch/skill_host.cpp + agent_tools.cpp (a fake robot
underneath) and real WebAssembly skills. Run ./run.sh (Linux or WSL: g++, clang + wasm-ld, python3)."""
import ctypes
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
BUILD = os.path.join(HERE, "build")
PY = os.path.join(HERE, "..", "..", "python")
sys.path.insert(0, PY)
sys.path.insert(0, os.path.join(BUILD, "stub"))

import pytest  # noqa: E402

LIB = ctypes.CDLL(os.path.join(BUILD, "libemu.so"))
LIB.emu_init()


class Emu:
    """the MCU: sketch/skill_host.cpp + agent_tools.cpp over a fake robot (/tmp/emu)"""

    def __init__(self):
        self.calls = 0
        self.names = []

    def bridge(self, name, *args, timeout=5):
        self.calls += 1
        self.names.append(name)
        if name == "mp_sk":
            req = bytes(args[0])
            assert len(req) <= 176, "request over the Bridge limit: %d" % len(req)
            out = ctypes.create_string_buffer(512)
            n = LIB.emu_sk(req, len(req), out, 512)
            assert n <= 177, "reply over the Bridge limit: %d" % n
            return out.raw[:n]
        if name == "mp_tool_put":
            off, data = args
            data = bytes(data)
            assert len(data) <= 200
            return bool(LIB.emu_tool_put(off, data, len(data)))
        if name == "mp_tool":
            out = ctypes.create_string_buffer(512)
            LIB.emu_tool(args[0].encode(), out, 512)
            return out.value.decode()
        if name == "mp_tool_more":
            out = ctypes.create_string_buffer(256)
            n = LIB.emu_tool_more(args[0], out, 256)
            return out.raw[:n]
        raise RuntimeError("unknown bridge call %r" % (name,))

    def log(self):
        out = ctypes.create_string_buffer(1 << 20)
        LIB.emu_log(out, 1 << 20)
        return out.value.decode().splitlines()

    def running(self):
        return LIB.emu_hook_running()


@pytest.fixture
def emu():
    e = Emu()
    e.log()
    yield e


class Ident:
    robot_id = "MPX0TEST0000AB1"

    def __init__(self, key=b"k" * 32):
        self._key = key

    def robot_key(self):
        return self._key

    def robot_token(self):
        return self.robot_id + ".sig"

    def frame_id(self):
        return self.robot_id.encode()


class IdentMgr:
    def __init__(self, ident=None):
        self.ident = ident or Ident()
        self.chat_state = ""
        self.cloud_url = "http://cloud.invalid"
        self.state = "ready"
        self.error = ""

    def ensure(self):
        return self.ident

    def is_activated(self):
        return True

    def status(self):
        return {"ok": True, "robot_id": self.ident.robot_id}


class Settings(dict):
    saved = 0

    def save(self):
        Settings.saved += 1


@pytest.fixture
def wasm():
    return {k: open(os.path.join(BUILD, "%s.wasm" % k), "rb").read() for k in "abcde"}
