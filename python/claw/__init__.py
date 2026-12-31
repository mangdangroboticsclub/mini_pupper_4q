"""claw -- firmware-dev's skills, Lua and Local brain, on the UNO Q's Linux side.

  fs.py        the robot's files (the ESP's LittleFS): fs/ in the app folder
  perms.py     asking the owner before a file is written or deleted
  mpxe.py      encrypted marketplace skills, registry.py what installed skills declare
  sandbox.py   running a WebAssembly skill (ABI v10) in wasmtime
  mcu.py       its robot calls, batched to sketch/skill_host.cpp
  lua_rt.py    the robot's Lua (Store deploy scripts, .lua moves, the agent)
  api.py       /v1/skills, /v1/fs, /v1/lua, /v1/agent/permissions
  hub.py       the chat page's socket for both brains
  agent.py     the Local brain (ESP-Claw), tools.py its tools, llm.py its model,
  rl_upload.py `mpx rl upload` / the Store's RL skills: the uploaded walk "custom"
  mcu_tool.py  the robot tools that run in sketch/agent_tools.cpp

setup() builds all of it and adds the routes; main.py calls it.
"""
import os
import threading
import time
import wave


class Ctx:
    pass


def _bridge_call(name, *args, timeout=5):
    from arduino.app_utils import Bridge
    return Bridge.call(name, *args, timeout=timeout)


def setup(app, settings, identity, hub, log, base_dir, busy=None, voice_getter=None, policies=None, link=None, rl_running=None):
    """returns the Ctx (fs, perms, registry, skills, lua, tools, agent, rl)"""
    from claw.fs import RobotFS
    from claw.perms import Permissions
    from claw.registry import Registry
    from claw.sandbox import SkillRunner
    from claw.lua_rt import LuaRunner
    from claw.mcu_tool import ToolLink
    from claw.tools import Tools
    from claw.agent import Agent
    from claw import api, agent as agent_mod
    from claw.rl_upload import RlUpload

    ctx = Ctx()
    ctx.log = log
    ctx.mcu_call = lambda req: _bridge_call("mp_sk", bytes(req), timeout=3)
    ctx.fs = RobotFS(base_dir)
    ctx.perms = Permissions(settings, log)
    if hub is not None:
        ctx.perms.post = hub.post
        ctx.perms.clients = hub.clients

    def key_source():
        ident = identity.ensure() if identity is not None else None
        return (ident.robot_key(), ident.robot_id) if ident is not None else (None, None)

    ctx.registry = Registry(ctx.fs, key_source, log)
    ctx.skills = SkillRunner(ctx.fs, ctx.registry, ctx.mcu_call, ctx.perms, log, busy=busy, rl_running=rl_running,
                             audio_play=(lambda path: audio_play(voice_getter, path)) if voice_getter else None)
    ctx.lua = LuaRunner(ctx.fs, ctx.perms, ctx.mcu_call, log, skills=ctx.skills, registry=ctx.registry)
    ctx.tools = Tools(ToolLink(lambda n, *a: _bridge_call(n, *a, timeout=5)), ctx.registry, ctx.skills, ctx.fs,
                      lambda: ctx.agent.cfg.intent_cache, log)
    ctx.agent = Agent(settings, identity, ctx.tools, ctx.fs, ctx.skills, log, busy=busy)
    ctx.lua.tools = ctx.tools
    if hub is not None:
        ctx.agent.post = hub.post
        hub.agent = ctx.agent
        hub.perms = ctx.perms

    ctx.rl = RlUpload(ctx.fs, policies, lambda n, *a: _bridge_call(n, *a, timeout=5),
                      link.http if link is not None else (lambda *a: (503, "", "{}")), log, busy=busy)

    api.register(app, ctx)
    agent_mod.register(app, ctx.agent)

    # the registry reads every skill (decrypting .mpxe needs the identity, which needs the sketch):
    # index once now, and again when the identity first answers
    def first_scan():
        ctx.registry.rescan()
        for _ in range(60):
            if busy is not None and busy():          # never during an RL run (the Bridge is its)
                time.sleep(5)
                continue
            k, _ = key_source()
            if k is not None:
                if any(e["file"].endswith(".mpxe") and not e["valid"] for e in ctx.registry.all()):
                    ctx.registry.rescan()
                return
            time.sleep(5)
    threading.Thread(target=first_scan, name="skills-scan", daemon=True).start()
    log("claw: skills, Lua and the Local brain ready (robot files in %s)" % ctx.fs.root)
    return ctx


def audio_play(voice_getter, path):
    """mpx_audio_play_file: a WAV from the robot's files through voice.py's speaker; blocks until it ends"""
    v = voice_getter() if voice_getter else None
    if v is None or not hasattr(v, "_q"):
        return False
    try:
        import numpy as np
        from voice import RATE
        with wave.open(path, "rb") as w:
            ch, width, rate, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
            raw = w.readframes(min(n, rate * 120))
        if width != 2:
            return False
        x = np.frombuffer(raw, "<i2").astype(np.float32) / 32768.0
        if ch > 1:
            x = x.reshape(-1, ch).mean(axis=1)
        if rate != RATE and len(x):
            t = np.arange(0, len(x) * RATE / rate) * rate / RATE
            x = np.interp(t, np.arange(len(x)), x).astype(np.float32)
        v._q.put_nowait(("skill", x))
        time.sleep(len(x) / RATE + 0.2)
        return True
    except Exception:
        return False
