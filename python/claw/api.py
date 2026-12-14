"""claw/api.py -- the ESP's skill, file, Lua and permission routes, on the UNO Q.

  /v1/skills/list | registry | status   GET
  /v1/skills/run {"skill","params"} | stop | upload?name=   POST
  /v1/fs/list?path= | read?path= | info   GET;   /v1/fs/write | delete   POST
  /v1/lua/run {"script"|"path","async"} | enqueue {"script"} | save | delete   POST
  /v1/lua/status | list | read?name=   GET
  /v1/agent/permissions   GET / POST {"allow_writes"};   /permissions/grant {"paths","ttl_s"}
  POST /v1/robot/gait {"mode": <a skill's provides_gait>} starts that skill (esp_api.GAIT_INTERCEPT)

Same paths, bodies and replies as main/network/http_server.cc, so the web app's
Store, Skills, Files and move grid work unchanged.
"""
import asyncio
import json
import queue
import threading

from fastapi import Request
from fastapi.responses import JSONResponse, Response

UPLOAD_MAX = 256 * 1024
FS_WRITE_MAX = 32 * 1024


def _json(obj, status=200):
    return JSONResponse(obj, status_code=status, headers={"Cache-Control": "no-store"})


def _text(text, status):
    return Response(text, status_code=status, media_type="text/plain")


async def _body_json(request):
    try:
        j = json.loads((await request.body()).decode("utf-8", "replace") or "{}")
        return j if isinstance(j, dict) else {}
    except ValueError:
        return {}


class LuaQueue:
    """POST /v1/lua/enqueue: deploy scripts run one after another, each as a /lua/_deploy_N.lua file
    (deleted when it has run), on their own thread -- the ESP's chat_ws Lua worker"""

    def __init__(self, ctx):
        self.ctx = ctx
        self.q = queue.Queue(maxsize=32)
        self.seq = 0
        threading.Thread(target=self._worker, name="lua-queue", daemon=True).start()

    def put(self, script):
        path = "/lua/_deploy_%d.lua" % self.seq
        self.seq += 1
        ok, why = self.ctx.fs.write(path, script)
        if not ok:
            return why or "write failed"
        try:
            self.q.put_nowait(path)
        except queue.Full:
            self.ctx.fs.delete(path)
            return "Lua worker unavailable"
        return None

    def _worker(self):
        while True:
            path = self.q.get()
            try:
                self.ctx.lua.run(path=path)
            except Exception as e:
                self.ctx.log("lua queue %s: %s" % (path, e))
            finally:
                self.ctx.fs.delete(path)


def register(app, ctx):
    """ctx: fs, perms, registry, skills (SkillRunner), lua (LuaRunner), mcu_call, log"""
    fs, perms, registry, skills = ctx.fs, ctx.perms, ctx.registry, ctx.skills
    lq = LuaQueue(ctx)

    # ── skills ────────────────────────────────────────────────────────
    @app.get("/v1/skills/list")
    async def skills_list():
        out = [{"name": p.lstrip("/"), "size": fs.size(p)} for p in fs.list_files("/")
               if p.endswith(".wasm") or p.endswith(".mpxe")]
        return _json(out)

    @app.get("/v1/skills/registry")
    async def skills_registry():
        return _json(registry.to_json())

    @app.get("/v1/skills/status")
    async def skills_status():
        return _json(skills.status())

    @app.post("/v1/skills/stop")
    async def skills_stop():
        return _json({"ok": True, "stopping": skills.stop()})

    @app.post("/v1/skills/run")
    async def skills_run(request: Request):
        j = await _body_json(request)
        given = str(j.get("skill") or "")
        if not given:
            return _text("missing skill name", 400)
        path, name = skills.resolve(given)
        fail = await asyncio.to_thread(skills.start, path, name, str(j.get("params") or ""))
        if fail:
            status, why = fail
            if status == 404:
                return _json({"ok": False, "err": "skill not installed"}, 404)
            if status == 422:
                return _json({"ok": False, "err": why}, 422)
            return _json({"output": why}, status)
        return _json({"output": "started"})

    @app.post("/v1/skills/upload")
    async def skills_upload(request: Request):
        name = request.query_params.get("name") or "skill.wasm"
        data = await request.body()
        if not data or len(data) > UPLOAD_MAX:
            return _text("invalid size", 400)
        path = fs.norm(name)
        if path is None:
            return _text("invalid name", 400)
        ok, why = await asyncio.to_thread(fs.write, path, data)
        if not ok:
            return _write_failed(why)
        await asyncio.to_thread(registry.rescan)
        return _json({"ok": True, "path": path.lstrip("/")})

    # ── files ─────────────────────────────────────────────────────────
    def _write_failed(why):
        if why == "no room":
            total, used = fs.stats()
            return _text("storage full: %d KB free on the robot; delete something and try again"
                         % ((total - used) // 1024), 507)
        return _text(why or "write failed", 500)

    @app.get("/v1/fs/list")
    async def fs_list(request: Request):
        d = request.query_params.get("path") or "/"
        items = fs.list_dir(d) or []
        return _json({"f": [{"n": n, "s": s, "r": False} for n, isd, s in items if not isd],
                      "d": [n for n, isd, _ in items if isd]})

    @app.get("/v1/fs/read")
    async def fs_read(request: Request):
        p = request.query_params.get("path") or ""
        if not p:
            return _text("missing path", 400)
        data = fs.read(p)
        if data is None:
            return _text("file not found", 404)
        return _json({"ok": True, "p": p, "c": data.decode("utf-8", "replace")})

    @app.get("/v1/fs/info")
    async def fs_info():
        total, used = await asyncio.to_thread(fs.stats)
        free = max(0, total - used)
        pct = int((used * 100 + total // 2) // total) if total else 0
        warn = "storage_full" if free < 64 * 1024 else ("storage_low" if free < 512 * 1024 or pct >= 90 else None)
        return _json({"total": total, "used": used, "free": free, "used_pct": pct, "warning": warn})

    @app.post("/v1/fs/delete")
    async def fs_delete(request: Request):
        j = await _body_json(request)
        p = fs.norm(j.get("path") or "")
        if not j.get("path") or p is None:
            return _text("missing path", 400)
        if not j.get("sudo") is True and not p.lower().endswith((".wasm", ".mpxe", ".lua")):
            return _text("sudo required to delete this file", 403)
        if skills.running and skills.running_path == p:
            return _text("stop the skill before deleting it", 409)
        if not await asyncio.to_thread(fs.delete, p):
            return _text("delete failed", 500)
        await asyncio.to_thread(registry.rescan)
        return _json({"ok": True})

    @app.post("/v1/fs/write")
    async def fs_write(request: Request):
        raw = await request.body()
        if len(raw) > FS_WRITE_MAX:
            return _text("file too large", 413)
        try:
            j = json.loads(raw.decode("utf-8", "replace") or "{}")
        except ValueError:
            j = {}
        if not isinstance(j, dict) or not j.get("path") or "content" not in j:
            return _text("need 'path' and 'content' fields", 400)
        p = fs.norm(j["path"])
        if p is None:
            return _text("invalid path", 400)
        if not fs.exists(p):
            return _text("file not found", 404)
        ok, why = await asyncio.to_thread(fs.write, p, str(j["content"]))
        if not ok:
            return _write_failed(why)
        if p.endswith(".wasm") or p.endswith(".mpxe"):
            await asyncio.to_thread(registry.rescan)
        return _json({"ok": True, "p": p, "s": fs.size(p)})

    # ── Lua ───────────────────────────────────────────────────────────
    @app.post("/v1/lua/enqueue")
    async def lua_enqueue(request: Request):
        j = await _body_json(request)
        script = j.get("script")
        if not isinstance(script, str) or not script:
            return _text("need 'script' field", 400)
        why = await asyncio.to_thread(lq.put, script)
        if why == "no room":
            return _json({"ok": False, "error": "storage full: delete something on the robot"}, 507)
        if why:
            return _json({"ok": False, "error": why}, 503)
        return _json({"ok": True})

    @app.post("/v1/lua/run")
    async def lua_run(request: Request):
        j = await _body_json(request)
        script, path = j.get("script") or "", j.get("path") or ""
        if not script and not path:
            return _text("need 'script' or 'path' field", 400)
        if j.get("async") is True:
            if not ctx.lua.try_run_async(script or None, path or None):
                return _json({"ok": False, "error": "a Lua script is already running"}, 409)
            return _json({"ok": True, "started": True})
        ok, out = await asyncio.to_thread(ctx.lua.run, script or None, path or None)
        return _json({"ok": True, "output": out} if ok else {"ok": False, "error": out})

    @app.get("/v1/lua/status")
    async def lua_status():
        lu = ctx.lua
        j = {"running": lu.running}
        if lu.label:
            j["label"] = lu.label
        j.update(ok=lu.last_ok, output=lu.last_output)
        return _json(j)

    @app.get("/v1/lua/list")
    async def lua_list():
        return _json({"ok": True, "files": [p for p in fs.list_files("/lua")]})

    @app.post("/v1/lua/save")
    async def lua_save(request: Request):
        j = await _body_json(request)
        name = str(j.get("name") or "")
        if not name:
            return _text("missing 'name' field", 400)
        path = fs.norm("/lua/" + name)
        if path is None:
            return _json({"ok": False, "path": "/lua/" + name, "error": "invalid name"})
        ok, why = fs.write(path, str(j.get("code") or ""))
        return _json({"ok": True, "path": path} if ok else {"ok": False, "path": path, "error": why or "write failed"})

    @app.get("/v1/lua/read")
    async def lua_read(request: Request):
        name = request.query_params.get("name") or ""
        if not name:
            return _text("missing 'name' query param", 400)
        data = fs.read("/lua/" + name)
        if data is None:
            return _text("file not found", 404)
        return _json({"ok": True, "name": name, "code": data.decode("utf-8", "replace")})

    @app.post("/v1/lua/delete")
    async def lua_delete(request: Request):
        j = await _body_json(request)
        name = str(j.get("name") or "")
        if not name:
            return _text("missing 'name' field", 400)
        return _json({"ok": bool(fs.delete("/lua/" + name))})

    # ── permissions ───────────────────────────────────────────────────
    @app.get("/v1/agent/permissions")
    async def perms_get():
        return _json({"ok": True, "allow_writes": perms.allow_writes()})

    @app.post("/v1/agent/permissions")
    async def perms_post(request: Request):
        body = (await request.body()).decode("utf-8", "replace").replace(" ", "")
        on, off = '"allow_writes":true' in body, '"allow_writes":false' in body
        if on == off:
            return _text('expected {"allow_writes":true|false}', 400)
        if not perms.set_allow_writes(on):
            return _text("could not save the setting", 500)
        return _json({"ok": True, "allow_writes": perms.allow_writes()})

    @app.post("/v1/agent/permissions/grant")
    async def perms_grant(request: Request):
        raw = await request.body()
        if not raw or len(raw) >= 1024:
            return _text('expected {"paths":[...],"ttl_s":n} under 1 KB', 400)
        try:
            j = json.loads(raw)
        except ValueError:
            j = None
        paths = j.get("paths") if isinstance(j, dict) else None
        ttl = j.get("ttl_s", 120) if isinstance(j, dict) else 120
        n = perms.grant(paths, int(ttl) if isinstance(ttl, (int, float)) else 120) if isinstance(paths, list) else -1
        if n < 0:
            return _text('paths: up to 8 file paths on the robot (no ".."), ttl_s 1-300', 400)
        return _json({"ok": True, "granted": n})


def gait_intercept(ctx):
    """esp_api.GAIT_INTERCEPT: POST /v1/robot/gait with a skill's movement name starts the skill
    (http_server.cc: a built-in gait of that name wins)"""
    def intercept(mode):
        if not mode or ctx.registry.by_gait(mode) is None:
            return None
        try:
            from claw.mcu import SkillMcu
            if SkillMcu(ctx.mcu_call).call("is_gait", mode) == 1:
                return None
        except Exception:
            pass
        e = ctx.registry.by_gait(mode)
        fail = ctx.skills.start(e["file"], e["slug"], "")
        if fail:
            return 409, {"ok": False, "error": "a skill is already running"}
        return 200, {"ok": True, "mode": mode, "skill": e["slug"]}
    return intercept
