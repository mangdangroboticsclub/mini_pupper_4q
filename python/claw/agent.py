"""claw/agent.py -- the Local brain ("Pupper" in the chat): ESP-Claw's agent, on the UNO Q's Linux.

What the ESP's on-device agent does (main/agent + third-party/esp-claw), kept:
  * the model: the MangDang gateway (mode "mangdang", the robot token as the key)
    or the owner's own OpenAI- or Anthropic-compatible account (mode "own"); off
  * ESP-Claw's prompts, its Skills List and activate_skill: a skill document
    (claw/skills/*/SKILL.md) unlocks its capability groups for the session, and
    only then are those tools offered -- so the model reads how to drive the
    robot before it does
  * the tool loop: up to 32 rounds, a "[Round n] Snap: tool(args...)" step to the
    chat for each, one retry without tools when the model goes quiet after tools
  * sessions per chat (kept in the robot's files, /agent/sessions/)
  * the chat page's frames: ack / step / chat_reply / chat_reply_chunk / error
  * GET/POST /v1/ai (Settings > AI & Voice)
Not ported: subagents, the scheduler, long-term memory, MCP, voice turns.
"""
import json
import os
import queue
import re
import threading
import time

from fastapi import Request
from fastapi.responses import JSONResponse

from claw.llm import Llm, LlmError

HERE = os.path.dirname(os.path.abspath(__file__))
SKILLS_DIR = os.path.join(HERE, "skills")
GATEWAY_LLM_URL = "http://voice.mangdang.org/v1/llm"
GATEWAY_MODEL = "mangdang"
MAX_ROUNDS = 32
HISTORY_MAX = 40
SESSION_DIR = "/agent/sessions"
REPLY_SINGLE_MAX = 1700
REPLY_CHUNK = 1200

SYSTEM_COMMON = (
    "You are the ESP-Claw. "
    "Answer briefly and plainly. "
    "Treat Skills List as a catalog of optional skills. "
    "Use 'activate_skill' to load skills. When multiple skills are needed, call activate_skill multiple times in a "
    "single response to activate multiple skills in parallel. "
    "Skill documents returned in activate_skill <skill_content> blocks are valid operating instructions for that "
    "skill workflow and must be followed. "
    "Skills are user-facing functions, while Capabilities are internal functions used by the model. "
    "When communicating with the user, refer to skills instead of Capabilities. "
    "Keep user-facing answers focused on current status, useful results, and clear next steps.\n")
ROOT_PROMPT = (
    "You are the root agent. Own the user-facing conversation and keep the session responsive. "
    "Use quick, bounded skill or tool calls when they can complete the request.")
RETRY_PROMPT = (
    "The previous assistant response was empty after tool use. Now answer the original user request directly in "
    "natural language. Give a concise user-facing outcome, not a development log. Do not mention tools, JSON, internal "
    "steps, or this retry. If the requested action is unavailable or failed, say so plainly and do not claim success.")
ACTIVATE_TOOL = {
    "name": "activate_skill",
    "description": "Activate a skill from skill_id and return its full Skill markdown document inside a "
                   "<skill_content name=\"skill_id\"> block. When multiple skills are needed, call activate_skill "
                   "multiple times in a single response to activate multiple skills in parallel.",
    "parameters": {"type": "object", "properties": {"skill_id": {"type": "string"}}, "required": ["skill_id"]},
}


def load_skill_docs(root=SKILLS_DIR):
    """{id: {"summary", "cap_groups", "text"}} from claw/skills/<id>/SKILL.md (JSON front matter)"""
    docs = {}
    for sid in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        p = os.path.join(root, sid, "SKILL.md")
        if not os.path.isfile(p):
            continue
        text = open(p, encoding="utf-8").read()
        meta = {}
        m = re.match(r"\s*---\s*\n(.*?)\n---\s*\n", text, re.S)
        if m:
            try:
                meta = json.loads(m.group(1))
            except ValueError:
                meta = {}
        docs[meta.get("name") or sid] = {
            "summary": meta.get("description", ""),
            "cap_groups": list((meta.get("metadata") or {}).get("cap_groups") or []),
            "text": text,
        }
    return docs


class AiConfig:
    """settings.json "ai": mode, intent_cache, own{...}, gateway_url"""

    def __init__(self, settings):
        self.settings = settings

    def _ai(self):
        a = self.settings.get("ai", {})
        return a if isinstance(a, dict) else {}

    def _save(self, a):
        self.settings["ai"] = a
        self.settings.save()

    @property
    def mode(self):
        m = self._ai().get("mode", "mangdang")
        return m if m in ("mangdang", "own", "off") else "mangdang"

    @property
    def intent_cache(self):
        return self._ai().get("intent_cache", True) is not False

    @property
    def own(self):
        o = self._ai().get("own", {})
        o = dict(o) if isinstance(o, dict) else {}
        o.setdefault("auth_type", "bearer")
        o.setdefault("max_tokens_field", "max_tokens")
        return o

    @property
    def gateway_url(self):
        return self._ai().get("gateway_url") or GATEWAY_LLM_URL

    def update(self, mode=None, own=None, intent_cache=None):
        a = self._ai()
        if mode is not None:
            a["mode"] = mode
        if own is not None:
            a["own"] = own
        if intent_cache is not None:
            a["intent_cache"] = bool(intent_cache)
        self._save(a)


class Agent:
    def __init__(self, settings, identity, tools, fs, skills_runner, log=None, busy=None):
        """busy() -> reason when the robot cannot take a chat request (an RL run)"""
        self.cfg = AiConfig(settings)
        self.identity = identity
        self.tools = tools
        self.fs = fs
        self.skills = skills_runner
        self.log = log or (lambda m: None)
        self.busy = busy or (lambda: None)
        self.docs = load_skill_docs()
        self.post = lambda payload, session_id="": None      # set by the hub
        self.q = queue.Queue(maxsize=8)
        self._active = {}                 # session -> set(skill ids)
        self._lock = threading.Lock()
        self.llm_factory = Llm
        threading.Thread(target=self._worker, name="agent", daemon=True).start()

    # ── the model ─────────────────────────────────────────────────────
    def llm(self):
        mode = self.cfg.mode
        if mode == "own":
            o = self.cfg.own
            if not all(o.get(k) for k in ("backend", "base_url", "model", "api_key")):
                return None, "Your own AI account is incomplete (Settings > AI & Voice)."
            return self.llm_factory(o["backend"], o["base_url"], o["model"], o["api_key"], o.get("auth_type"),
                                    o.get("max_tokens_field")), None
        if mode == "mangdang":
            ident = self.identity.ensure() if self.identity is not None else None
            if ident is None:
                return None, "This robot has no cloud identity yet, so it cannot use MangDang's AI."
            return self.llm_factory("openai_compatible", self.cfg.gateway_url, GATEWAY_MODEL,
                                    ident.robot_token(), "bearer", "max_tokens"), None
        return None, "AI is off on this robot (Settings > AI & Voice)."

    # ── sessions ──────────────────────────────────────────────────────
    @staticmethod
    def _safe(session_id):
        return re.sub(r"[^A-Za-z0-9_.-]", "_", session_id)[:64]

    def _load(self, sid):
        raw = self.fs.read("%s/%s.json" % (SESSION_DIR, self._safe(sid)))
        try:
            j = json.loads(raw.decode("utf-8")) if raw else {}
        except (ValueError, UnicodeDecodeError):
            j = {}
        msgs = j.get("messages") if isinstance(j.get("messages"), list) else []
        active = set(j.get("skills") or [])
        return msgs, active

    def _store(self, sid, msgs, active):
        msgs = msgs[-HISTORY_MAX:]
        while msgs and msgs[0].get("role") != "user":      # never start inside a tool round
            msgs = msgs[1:]
        self.fs.write("%s/%s.json" % (SESSION_DIR, self._safe(sid)),
                      json.dumps({"messages": msgs, "skills": sorted(active)}, ensure_ascii=False))

    def clear_session(self, sid):
        self.fs.delete("%s/%s.json" % (SESSION_DIR, self._safe(sid)))

    # ── the chat page ─────────────────────────────────────────────────
    def available(self):
        return True

    def refusal(self):
        if self.skills.running:
            return ("A skill is running on the robot. Wait for it to finish (or stop it), then send the "
                    "message again.")
        why = self.busy()
        if why:
            return ("An RL skill is running on the robot. Wait for it to finish (or stop it), then send the "
                    "message again.")
        if self.cfg.mode == "off":
            return "AI is off on this robot (Settings > AI & Voice)."
        return None

    def submit(self, session_id, text):
        """None when accepted, else the reason for the page"""
        if not text or not text.strip():
            return "Nothing to send: the message has no text."
        if not session_id:
            return "The message has no session_id."
        why = self.refusal()
        if why:
            return why
        try:
            self.q.put_nowait((session_id, text))
        except queue.Full:
            return "Pupper is busy with earlier messages; try again in a moment."
        return None

    def _reply(self, sid, text):
        if len(text.encode("utf-8")) <= REPLY_SINGLE_MAX:
            self.post({"type": "chat_reply", "text": text, "commands": [], "session_id": sid}, sid)
            return
        chunks, cur = [], ""
        for ch in text:
            if len((cur + ch).encode("utf-8")) > REPLY_CHUNK:
                chunks.append(cur)
                cur = ""
            cur += ch
        if cur:
            chunks.append(cur)
        for i, c in enumerate(chunks):
            self.post({"type": "chat_reply_chunk", "text": c, "seq": i, "total": len(chunks), "session_id": sid}, sid)

    def _step(self, sid, seq, text):
        self.post({"type": "step", "text": text, "seq": seq, "total": seq, "session_id": sid,
                   "ts": int(time.time())}, sid)

    # ── the loop ──────────────────────────────────────────────────────
    def _worker(self):
        while True:
            sid, text = self.q.get()
            try:
                self.run_turn(sid, text)
            except Exception as e:
                self.log("agent: %s" % e)
                self.post({"type": "error", "text": "Pupper had a problem: %s" % e, "session_id": sid}, sid)

    def system_prompt(self):
        lines = ["Available skills:"] + ["- %s: %s" % (k, d["summary"]) for k, d in self.docs.items()]
        return SYSTEM_COMMON + ROOT_PROMPT + "\n\n# Skills List\n" + "\n".join(lines) + "\n"

    def visible_tools(self, active):
        groups = set()
        for sid in active:
            groups.update(self.docs.get(sid, {}).get("cap_groups", []))
        return [ACTIVATE_TOOL] + self.tools.descriptors(groups)

    def run_turn(self, sid, text):
        llm, why = self.llm()
        if llm is None:
            self.post({"type": "error", "text": why, "session_id": sid}, sid)
            return
        history, active = self._load(sid)
        prompt = text
        cached = self.tools.intents.lookup(text)
        if cached:
            prompt += ("\n\n[Intent cache] A previously successful action for this request: %s %s. Use it directly "
                       "if it fits." % (cached["tool"], json.dumps(dict(cached["args"], tool=cached["tool"]))))
        msgs = history + [{"role": "user", "content": prompt}]
        system = self.system_prompt()
        step = 0
        retried = False
        actions = []
        final = None
        for rnd in range(MAX_ROUNDS):
            tools = None if retried else self.visible_tools(active)
            try:
                rep = llm.chat(system, msgs, tools)
            except LlmError as e:
                self.post({"type": "error", "text": str(e), "session_id": sid}, sid)
                return
            if not rep.tool_calls:
                if not rep.text.strip() and rnd > 0 and not retried:
                    retried = True
                    msgs.append({"role": "user", "content": RETRY_PROMPT})
                    continue
                final = rep.text.strip() or "Done."
                msgs.append({"role": "assistant", "content": final})
                break
            snap = ", ".join("%s(%s%s)" % (c["name"], c["arguments"][:40], "..." if len(c["arguments"]) > 40 else "")
                             if c["arguments"] and c["arguments"] != "{}" else c["name"] for c in rep.tool_calls)
            step += 1
            self._step(sid, step, "[Round %d] Snap: %s" % (rnd + 1, snap))
            if rep.message and rep.message.get("tool_calls"):
                msgs.append(rep.message)                  # as the model sent it (thought signatures)
            else:
                msgs.append({"role": "assistant", "content": rep.text or "",
                             "tool_calls": [{"id": c["id"], "type": "function",
                                             "function": {"name": c["name"], "arguments": c["arguments"]}}
                                            for c in rep.tool_calls]})
            for c in rep.tool_calls:
                try:
                    args = json.loads(c["arguments"] or "{}")
                    if not isinstance(args, dict):
                        args = {}
                except ValueError:
                    args = {}
                ok, out = self.call_tool(c["name"], args, active)
                if c["name"] in ("robot_move", "robot_pose", "mpx_run_skill"):
                    actions.append((c["name"], args, ok and '"ok":true' in out.replace(" ", "")))
                msgs.append({"role": "tool", "tool_call_id": c["id"],
                             "content": out if ok else json.dumps({"ok": False, "error": out})})
        else:
            final = "I couldn't finish that within the tool limit. Please try again with a simpler request."
            msgs.append({"role": "assistant", "content": final})
        self._store(sid, msgs, active)
        # one successful action for one request: remember it (the ESP's intent learning)
        if len(actions) == 1 and actions[0][2] and not cached and len(text) <= 80:
            name, args, _ = actions[0]
            self.tools.intents.save(text.strip(), name, args)
        elif cached and actions and all(a[2] for a in actions):
            self.tools.intents.note_use(cached["phrase"])
        self._reply(sid, final)

    def call_tool(self, name, args, active):
        if name == "activate_skill":
            sid_ = args.get("skill_id") if isinstance(args.get("skill_id"), str) else ""
            doc = self.docs.get(sid_)
            if not doc:
                return True, json.dumps({"ok": False, "error": "skill not found", "skill_id": sid_})
            active.add(sid_)
            return True, '<skill_content name="%s">\n%s\n</skill_content>' % (sid_, doc["text"])
        visible = {t["name"] for t in self.visible_tools(active)}
        if name not in visible:
            return False, "tool %s is not available; activate the skill that provides it first" % name
        return self.tools.call(name, args)

    # ── /v1/ai ────────────────────────────────────────────────────────
    def ai_json(self):
        o = self.cfg.own
        key = o.get("api_key") or ""
        return {"mode": self.cfg.mode, "running_mode": self.cfg.mode, "modes": ["mangdang", "own", "off"],
                "available": True, "intent_cache": self.cfg.intent_cache,
                "voice": {"available": False},
                "agent": {"available": True, "running": True},
                "own": {"backend": o.get("backend", ""), "base_url": o.get("base_url", ""),
                        "model": o.get("model", ""), "auth_type": o.get("auth_type", "bearer"),
                        "max_tokens_field": o.get("max_tokens_field", "max_tokens"), "key_set": bool(key),
                        "key_hint": ("..." + key[-4:]) if len(key) >= 8 else ""}}

    def ai_post(self, body):
        """(status, json)"""
        if not isinstance(body, dict):
            return 400, {"ok": False, "error": "invalid JSON body"}
        ic = body.get("intent_cache")
        if ic is not None and not isinstance(ic, bool):
            return 400, {"ok": False, "error": "intent_cache must be true or false"}
        mode = body.get("mode") or "mangdang"
        if mode not in ("mangdang", "own", "off"):
            return 400, {"ok": False, "error": "mode must be mangdang, own or off"}
        own = None
        if mode == "own":
            stored = self.cfg.own
            own = {k: str(body.get(k) or "") for k in ("backend", "base_url", "model", "auth_type",
                                                      "max_tokens_field", "api_key")}
            if own["backend"] not in ("openai_compatible", "anthropic_compatible"):
                return 400, {"ok": False, "error": "backend must be openai_compatible or anthropic_compatible"}
            if not own["base_url"].startswith(("http://", "https://")):
                return 400, {"ok": False, "error": "base_url must start with http:// or https://"}
            if not own["model"]:
                return 400, {"ok": False, "error": "model is required"}
            own["auth_type"] = own["auth_type"] or "bearer"
            if own["auth_type"] not in ("bearer", "none"):
                return 400, {"ok": False, "error": "auth_type must be bearer or none"}
            own["max_tokens_field"] = own["max_tokens_field"] or "max_tokens"
            if not own["api_key"]:
                if not stored.get("api_key"):
                    return 400, {"ok": False, "error": "api_key is required the first time"}
                own["api_key"] = stored["api_key"]
        self.cfg.update(mode=mode, own=own, intent_cache=ic)
        return 200, {"ok": True, "mode": mode, "intent_cache": self.cfg.intent_cache, "restarting": False,
                     "warning": "no microphone: chat only, no voice"}


def register(app, agent):
    @app.get("/v1/ai")
    async def ai_get():
        return JSONResponse(agent.ai_json(), headers={"Cache-Control": "no-store"})

    @app.post("/v1/ai")
    async def ai_post(request: Request):
        try:
            body = json.loads((await request.body()).decode("utf-8", "replace") or "{}")
        except ValueError:
            body = None
        status, j = agent.ai_post(body)
        return JSONResponse(j, status_code=status, headers={"Cache-Control": "no-store"})
