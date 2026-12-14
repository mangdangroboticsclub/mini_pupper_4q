"""claw/tools.py -- the Local brain's robot tools (main/agent/robot_tools.cc).

The tool table (names, descriptions, the short "brief" the model is given, JSON
schemas) is tools_table.json, extracted verbatim from robot_tools.cc. Where a
tool runs:
  on the MCU (sketch/agent_tools.cpp, via claw/mcu_tool.py)
      robot_move (built-in movements, analog drive), robot_pose, robot_get_state,
      robot_set_config, display_*
  here (they need the installed skills, the robot's files)
      robot_discover_motion, robot_learn_intent, mpx_list_skills, mpx_skill_info,
      mpx_run_skill, mpx_skill_status, mpx_stop_skill, and robot_move's
      skill-provided movements; robot_get_state gets the skills' movements added
The intent cache (/agent/intent_cache.json in the robot's files, editable in
Files) keeps phrases the owner named and ones that worked before.
"""
import json
import os
import re
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TABLE = json.load(open(os.path.join(HERE, "tools_table.json"), encoding="utf-8"))
MCU_TOOLS = {"robot_move", "robot_pose", "robot_get_state", "robot_set_config", "display_show_text",
             "display_show_emotion", "display_clear", "display_draw", "display_set_colors",
             "display_set_brightness"}
INTENT_PATH = "/agent/intent_cache.json"
INTENT_TOOLS = ("robot_move", "robot_pose", "mpx_run_skill")
IGNORED = {"a", "an", "can", "could", "do", "does", "for", "go", "i", "just", "make", "me", "now", "please",
           "pupper", "robot", "the", "to", "want", "would", "you", "your"}
ALIASES = {"stanford": ["walk", "walking", "trot"], "advance": ["forward", "walk forward", "go forward"],
           "back": ["backward", "walk backward", "go back"], "left": ["strafe left"],
           "right": ["strafe right"], "none": ["stop", "halt", "stop moving", "stop walking"],
           "init": ["stand", "stand up", "neutral pose"], "step": ["march", "march in place"]}


def _dump(o):
    return json.dumps(o, ensure_ascii=False, separators=(",", ":"))


def search_text(text):
    out, space = [], True
    for ch in str(text or ""):
        if ord(ch) >= 0x80 or ch.isalnum():
            if space and out:
                out.append(" ")
            out.append(ch.lower() if ord(ch) < 0x80 else ch)
            space = False
        else:
            space = True
    return "".join(out)


def words(text):
    return [w for w in search_text(text).split(" ") if w]


def motion_match(query, names, keywords, description):
    qw = words(query)
    best = (0, "related")

    def consider(field, kind, exact):
        nonlocal best
        n = search_text(field)
        if not n:
            return
        if n == query:
            m = (exact, kind)
        else:
            fw = words(n)
            overlap = sum(1 for w in qw if w in fw)
            m = (min(40, 5 + overlap * 5), "related") if overlap else (0, "related")
        if m[0] > best[0]:
            best = m
    for n in names:
        consider(n, "name", 100)
    for k in keywords:
        consider(k, "keyword", 90)
    consider(description, "related", 40)
    return best


class IntentCache:
    def __init__(self, fs, enabled):
        self.fs = fs
        self.enabled = enabled            # () -> bool
        self.lock = threading.Lock()

    def _load(self):
        raw = self.fs.read(INTENT_PATH)
        try:
            j = json.loads(raw.decode("utf-8")) if raw else None
        except (ValueError, UnicodeDecodeError):
            j = None
        if not isinstance(j, dict) or not isinstance(j.get("intents"), list):
            j = {"version": 1, "_help": "Each intent has phrase, tool, args, uses and last_used. Use robot_move "
                 "with args {movement: name}, or mpx_run_skill with args {skill: /file.wasm}. uses and last_used "
                 "are maintained automatically.", "intents": []}
        return j

    def _save(self, j):
        self.fs.write(INTENT_PATH, json.dumps(j, ensure_ascii=False, indent=1))

    @staticmethod
    def key(text):
        return " ".join(w for w in words(text) if w not in IGNORED)

    def lookup(self, text):
        if not self.enabled():
            return None
        k = self.key(text)
        if not k:
            return None
        with self.lock:
            hits = [e for e in self._load()["intents"]
                    if isinstance(e, dict) and e.get("tool") in INTENT_TOOLS and isinstance(e.get("args"), dict)
                    and self.key(e.get("phrase", "")) == k]
        return hits[0] if len(hits) == 1 else None

    def save(self, phrase, tool, args, explicit=False):
        if not explicit and not self.enabled():
            return "disabled"
        if not phrase or len(phrase) > 80 or tool not in INTENT_TOOLS or not isinstance(args, dict):
            return "invalid"
        with self.lock:
            j = self._load()
            k = self.key(phrase)
            found = next((e for e in j["intents"] if isinstance(e, dict) and self.key(e.get("phrase", "")) == k), None)
            if found is None:
                found = {"uses": 0}
                j["intents"].append(found)
            found.update(phrase=phrase.strip(), tool=tool, args=args, last_used=int(time.time()))
            j["intents"] = j["intents"][-64:]
            self._save(j)
        return None

    def note_use(self, phrase):
        with self.lock:
            j = self._load()
            for e in j["intents"]:
                if isinstance(e, dict) and e.get("phrase") == phrase:
                    e["uses"] = int(e.get("uses") or 0) + 1
                    e["last_used"] = int(time.time())
            self._save(j)

    def hints(self, tool):
        if not self.enabled():
            return ""
        with self.lock:
            items = [e for e in self._load()["intents"] if isinstance(e, dict) and e.get("tool") == tool]
        items.sort(key=lambda e: e.get("last_used") or 0, reverse=True)
        return "\n".join("- \"%s\" -> %s" % (e.get("phrase"), _dump(e.get("args"))) for e in items[:4])


class Tools:
    def __init__(self, link, registry, skills, fs, intent_enabled, log=None):
        self.link = link                  # claw.mcu_tool.ToolLink
        self.registry = registry
        self.skills = skills
        self.fs = fs
        self.intents = IntentCache(fs, intent_enabled)
        self.log = log or (lambda m: None)
        self._gaits = (0.0, [], [])
        self.by_name = {t["name"]: t for t in TABLE}

    # ── the table ─────────────────────────────────────────────────────
    def names(self):
        return [t["name"] for t in TABLE]

    def descriptors(self, groups):
        """the tools of these capability groups, as the model sees them"""
        out = []
        for t in TABLE:
            if t["group"] not in groups:
                continue
            desc = t["brief"] or t["description"]
            if t["name"] in INTENT_TOOLS:
                h = self.intents.hints(t["name"])
                if h:
                    desc += ("\nLearned intent shortcuts from successful earlier runs. When the user's request "
                             "matches a phrase, invoke this tool directly with its exact arguments; do not repeat "
                             "discovery. If rejected, use normal discovery:\n" + h)
            out.append({"name": t["name"], "description": desc, "parameters": t["schema"]})
        return out

    # ── calling ───────────────────────────────────────────────────────
    def call(self, name, args):
        """(ok, text): ok False is a tool error (the model is told it failed)"""
        name = name[5:] if name.startswith("self.") else name
        if name not in self.by_name:
            return False, "unknown tool"
        fn = getattr(self, "t_" + name, None)
        try:
            if fn is not None:
                return fn(args or {})
            return self.mcu(name, args or {})
        except Exception as e:
            self.log("tool %s: %s" % (name, e))
            return False, "Error: %s" % e

    def mcu(self, name, args):
        ok, text = self.link.run(name, args)
        if not ok:
            return False, "Error: " + text
        try:
            j = json.loads(text)
        except ValueError:
            return True, text
        if isinstance(j, dict) and "error_text" in j and len(j) == 1:
            return False, j["error_text"]
        return True, text

    def gaits(self):
        """(built-in movement names, continuous ones), from the sketch, kept a minute"""
        t, names, cont = self._gaits
        if time.monotonic() - t > 60 or not names:
            j = self.link.json("gait_names")
            if j.get("names"):
                self._gaits = (time.monotonic(), list(j["names"]), list(j.get("continuous") or []))
        return self._gaits[1], self._gaits[2]

    def skill_movements(self):
        builtin = set(self.gaits()[0])
        out = []
        for e in self.registry.all():
            g = e["provides_gait"]
            if e["valid"] and g and g not in builtin:
                u = self.registry.by_gait(g)
                if u and u["file"] == e["file"]:
                    out.append(g)
        return out

    def invoke_for(self, e):
        if not e["valid"]:
            return None
        g = e["provides_gait"]
        u = self.registry.by_gait(g) if g else None
        if g and g not in self.gaits()[0] and u and u["file"] == e["file"]:
            return {"tool": "robot_move", "movement": g}
        return {"tool": "mpx_run_skill", "skill": e["file"]}

    # ── robot_* ───────────────────────────────────────────────────────
    def t_robot_discover_motion(self, a):
        requested = a.get("query") if isinstance(a.get("query"), str) and a.get("query") else None
        if not requested:
            return False, "Error: 'query' is required; pass the requested motion or posture."
        raw = words(requested)
        negated = any(w in raw for w in ("not", "no", "never", "dont", "don"))
        compound = any(w in raw for w in ("and", "then", "plus", "or"))
        if negated or compound or len(requested) > 120:
            return True, _dump({"ok": True, "available": False, "status": "invalid_request", "next":
                                "This is a negated request. Do not execute or discover a substitute motion." if negated else
                                "The request contains multiple or alternative motions. Ask the user to choose one motion "
                                "before discovery." if compound else
                                "The query is too long. Pass one short motion name or posture."})
        cached = self.intents.lookup(requested)
        if cached:
            inv = dict(cached["args"])
            inv["tool"] = cached["tool"]
            return True, _dump({"ok": True, "query": requested, "status": "confirmed", "available": True,
                                "cached": True, "matches": [{"source": "intent_cache", "name": cached["phrase"],
                                                             "match": "name", "selected": True, "invoke": inv}],
                                "next": "Execute only the selected cached invoke object exactly. Do not repeat "
                                        "discovery or change gait configuration."})
        qw = []
        for w in raw:
            if w not in IGNORED and w not in qw:
                qw.append(w)
        query = " ".join(qw)
        if not query:
            return False, "Error: 'query' must contain a motion name or description."
        results = []
        for name in self.gaits()[0]:
            score, kind = motion_match(query, [name] + ALIASES.get(name, []), [], "")
            if score:
                results.append((score, {"source": "built_in", "name": name, "match": kind,
                                        "invoke": {"tool": "robot_move", "movement": name}}))
        for e in self.registry.all():
            if not e["valid"]:
                continue
            names = [e["slug"], e["title"]] + ([e["provides_gait"]] if e["provides_gait"] else [])
            score, kind = motion_match(query, names, e["keywords"], e["description"])
            if score:
                item = {"source": "skill", "id": e["slug"], "file": e["file"], "title": e["title"]}
                if e["description"]:
                    item["description"] = e["description"]
                item["match"] = kind
                inv = self.invoke_for(e)
                if inv:
                    item["invoke"] = inv
                results.append((score, item))
        results.sort(key=lambda r: -r[0])
        best = next((s for s, it in results if it["match"] != "related"), 0)
        top = [it for s, it in results if it["match"] != "related" and s == best]
        builtin = [it for it in top if it["source"] == "built_in"]
        skills = [it for it in top if it["source"] == "skill"] if not builtin else []
        selected = builtin[-1] if builtin else (skills[-1] if skills else None)
        available = bool(selected) and (len(builtin) == 1 or (not builtin and len(skills) == 1))
        ambiguous = len(builtin) > 1 or (not builtin and len(skills) > 1)
        matches = []
        for _, it in results[:5]:
            if available and it is selected:
                it["selected"] = True
            matches.append(it)
        o = {"ok": True, "query": requested, "normalized_query": query,
             "status": "confirmed" if available else "ambiguous" if ambiguous else
             "unavailable" if not results else "related_only", "available": available, "matches": matches,
             "next": "Execute only the selected match's invoke object exactly. Do not also change gait configuration."
             if available else "Multiple motions match equally. Ask the user to choose; do not execute any match."
             if ambiguous else "No exact action is confirmed. Describe a related match only as an option, never as "
             "the requested action; do not execute it without explicit user confirmation." if results else
             "Tell the user the requested motion is unavailable. Do not perform or suggest a different motion unless "
             "the user explicitly asks for alternatives. Never imitate a named motion with robot_set_config or "
             "robot_pose."}
        if available and selected["source"] == "skill":
            o["user_response"] = ("Describe the selected skill positively: 'There is a skill called {title} that does "
                                  "{action}.' Use its title and description. Do not mention or imply that no built-in "
                                  "movement exists.")
        return True, _dump(o)

    def t_robot_move(self, a):
        movement = a.get("movement") if isinstance(a.get("movement"), str) and a.get("movement") else None
        ok, text = self.mcu("robot_move", a)
        if not ok or not movement:
            return ok, text
        try:
            j = json.loads(text)
        except ValueError:
            return ok, text
        if j.get("builtin") is not False:
            return True, text
        # not a built-in: a skill may provide this movement (http_server.cc skill_start_for_movement)
        fail = self.skills.start_movement(movement)
        o = {"ok": fail is None, "movement": movement}
        if fail:
            why = fail[1]
            o["error"] = why
            if fail[0] == 404:
                o["error_code"] = "movement_unavailable"
                o["user_response"] = ("Say that the requested movement is not available on this robot. Do not perform "
                                      "or suggest a different motion unless the user explicitly asks for alternatives.")
                o["available_movements"] = [n for n in self.gaits()[0] if n != "none"] + self.skill_movements()
            else:
                o["user_response"] = ("Tell the user that the requested movement could not start. Do not claim that "
                                      "it ran or substitute another motion.")
        else:
            e = self.registry.by_gait(movement)
            o.update(skill=e["slug"] if e else movement, status="running", running=True, finished=False,
                     user_response="Say that the requested skill-backed movement has started. Do not claim that it "
                                   "has finished.")
        return True, _dump(o)

    def t_robot_get_state(self, a):
        ok, text = self.mcu("robot_get_state", a)
        if not ok:
            return ok, text
        try:
            j = json.loads(text)
            if isinstance(j.get("movements"), list):
                j["movements"] += [m for m in self.skill_movements() if m not in j["movements"]]
            return True, _dump(j)
        except ValueError:
            return True, text

    def t_robot_learn_intent(self, a):
        phrase = a.get("phrase") if isinstance(a.get("phrase"), str) else ""
        tool = a.get("tool") if isinstance(a.get("tool"), str) else ""
        args = a.get("args")
        err = self.intents.save(phrase, tool, args, explicit=True)
        if err:
            return True, _dump({"ok": False, "error": err, "user_response":
                                "Say that the alias needs a short phrase and valid motion, pose, or installed-skill "
                                "arguments."})
        return True, _dump({"ok": True, "phrase": phrase, "tool": tool, "args": args, "user_response":
                            "Confirm briefly that the custom action name was saved. The mapping is editable in Files."})

    # ── mpx_* (installed WebAssembly skills) ──────────────────────────
    def _lookup(self, skill):
        path = skill if skill.startswith("/") else "/" + skill
        e = self.registry.by_file(path)
        if e:
            return e, False
        hits = [x for x in self.registry.all() if x["slug"] == skill]
        if len(hits) > 1:
            return None, True
        return (hits[0] if hits else None), False

    def _skill_json(self, e, full):
        s = {"id": e["slug"]}
        if not full:
            s["name"] = e["slug"]
        s.update(file=e["file"].lstrip("/"), title=e["title"])
        if full:
            s["description"] = e["description"]
        s.update(keywords=e["keywords"], kind="movement" if e["provides_gait"] else "program", runnable=e["valid"])
        if not e["valid"]:
            s["error"] = e["error"]
        s.update(abi=e["abi"], autorun=e["autorun"], behaviour=e["behaviour"])
        if e["provides_gait"]:
            s["provides_movement"] = e["provides_gait"]
        inv = self.invoke_for(e)
        if inv:
            s["invoke"] = inv
        return s

    def t_mpx_list_skills(self, a):
        return True, _dump({"ok": True, "safe_mode": False,
                            "running": self.skills.running_name or None,
                            "skills": [self._skill_json(e, False) for e in self.registry.all()]})

    def t_mpx_skill_info(self, a):
        skill = a.get("skill") if isinstance(a.get("skill"), str) and a.get("skill") else None
        if not skill:
            return False, "Error: 'skill' is required. Use an exact id or file from mpx_list_skills."
        e, amb = self._lookup(skill)
        if not e:
            return True, _dump({"ok": False, "error": "skill_ambiguous" if amb else "skill_not_installed",
                                "skill": skill, "user_response":
                                "The skill id is ambiguous. Use the exact file from mpx_list_skills." if amb else
                                "Say that the requested skill is not installed. Do not invent a filename or substitute "
                                "another skill."})
        o = {"ok": True}
        o.update(self._skill_json(e, True))
        return True, _dump(o)

    def t_mpx_run_skill(self, a):
        skill = a.get("skill") if isinstance(a.get("skill"), str) and a.get("skill") else None
        if not skill:
            return False, "Error: 'skill' is required. Call mpx_list_skills and use an exact installed id or file."
        e, amb = self._lookup(skill)
        if not e or not e["valid"]:
            err = "skill_ambiguous" if amb else ("skill_unavailable" if e else "skill_not_installed")
            return True, _dump({"ok": False, "error": err, "skill": skill, "user_response":
                                "The skill id is ambiguous. Use the exact file from mpx_list_skills." if amb else
                                "Say that the installed skill is unavailable or invalid. Do not invent a filename, run a "
                                "different skill, or suggest a substitute unless explicitly asked." if e else
                                "Say that the requested skill is not installed. Do not invent a filename, run a "
                                "different skill, or suggest a substitute unless explicitly asked.",
                                "next": "Ask for clarification or use the exact file from mpx_list_skills." if amb else
                                "Report the failure naturally. Do not claim success, retry another skill, or perform a "
                                "substitute motion."})
        params = a.get("params") if isinstance(a.get("params"), str) else ""
        fail = self.skills.start(e["file"], e["slug"], params)
        if fail:
            o = {"ok": False, "status": "failed_to_start", "skill": skill, "error": fail[1], "running": False,
                 "finished": False, "user_response": "Tell the user that the requested skill could not start. Do not "
                 "claim it ran or substitute another skill unless alternatives were requested."}
            if self.skills.running:
                o["active_skill"] = self.skills.running_name
            return True, _dump(o)
        return True, _dump({"ok": True, "status": "running", "skill": e["slug"], "started": e["slug"],
                            "running": True, "finished": False, "async": True,
                            "user_response": "Say that the requested skill has started. It is ongoing, not failed; do "
                                             "not claim that it has finished.",
                            "next": "No further tool call is required to start it. Use mpx_skill_status only when "
                                    "completion state is needed; do not start a substitute."})

    def t_mpx_skill_status(self, a):
        sk = self.skills
        running = sk.running
        code = sk.last_result
        stopped = not running and code >= 0 and sk.last_stopped
        succeeded = not running and not stopped and code == 0
        status = "running" if running else "stopped" if stopped else "succeeded" if succeeded else \
            "failed" if code >= 0 else "idle"
        o = {"ok": True, "status": status, "running": running, "finished": not running and code >= 0,
             "succeeded": succeeded}
        name = sk.running_name if running else sk.last_name
        if name:
            o["skill"] = name
        if not running and code >= 0:
            o["result_code"] = code
            o["user_response"] = ("Say that the skill finished successfully." if succeeded else
                                  "Say that the skill was stopped." if stopped else
                                  "Say that the skill failed; do not claim it is still running or succeeded.")
        elif running:
            o["user_response"] = "Say that the skill is still running. Do not describe it as failed or finished."
        return True, _dump(o)

    def t_mpx_stop_skill(self, a):
        return True, _dump({"ok": True, "was_running": self.skills.stop()})


def tool_result_ok(name, text):
    """did a motion tool succeed (for learning a phrase)?"""
    try:
        j = json.loads(text)
    except ValueError:
        return False
    return isinstance(j, dict) and j.get("ok") is True


_ = re  # (kept for callers that import tools.re)
