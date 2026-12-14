"""claw/llm.py -- the Local brain's model: OpenAI-compatible or Anthropic-compatible chat with tools.

ESP-Claw's two backends (claw_llm_backend_openai_compatible.c, ..._anthropic.c):
  openai_compatible     POST <base_url>/chat/completions, Authorization: Bearer <key>
                        ("mangdang" mode: the MangDang gateway, the key is the robot token)
  anthropic_compatible  POST <base_url>/messages, x-api-key + anthropic-version
Messages are kept in the OpenAI shape here and converted for Anthropic.
"""
import json
import urllib.error
import urllib.request

TIMEOUT_S = 120
MAX_TOKENS = 8192
ANTHROPIC_VERSION = "2023-06-01"


class LlmError(Exception):
    pass


class Reply:
    def __init__(self, text="", tool_calls=None, reasoning="", raw=None, message=None):
        self.text = text or ""
        self.tool_calls = tool_calls or []       # [{"id", "name", "arguments"(json text)}]
        self.reasoning = reasoning or ""
        self.raw = raw
        # the model's own assistant message, to send back unchanged with the tool results
        # (ESP-Claw's raw_message_json): Gemini behind the gateway puts a thought_signature
        # in each tool call (extra_content) and refuses the next round without it
        self.message = message


def _post(url, body, headers, timeout):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    for k, v in headers.items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        raise LlmError("the model answered HTTP %d %s" % (e.code, detail))
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise LlmError("cannot reach the model: %s" % getattr(e, "reason", e))
    except ValueError:
        raise LlmError("the model's answer was not JSON")


def _join(base, path):
    return base.rstrip("/") + path


class Llm:
    def __init__(self, backend, base_url, model, api_key, auth_type="bearer",
                 max_tokens_field="max_tokens", post=_post):
        self.backend = backend
        self.base_url = base_url
        self.model = model
        self.api_key = api_key
        self.auth_type = auth_type or "bearer"
        self.max_tokens_field = max_tokens_field or "max_tokens"
        self.post = post

    def chat(self, system, messages, tools):
        """tools: [{"name","description","parameters"}] -> Reply"""
        if self.backend == "anthropic_compatible":
            return self._anthropic(system, messages, tools)
        return self._openai(system, messages, tools)

    # ── OpenAI-compatible ────────────────────────────────────────────
    def _openai(self, system, messages, tools):
        body = {"model": self.model,
                "messages": [{"role": "system", "content": system}] + messages,
                self.max_tokens_field: MAX_TOKENS}
        if tools:
            body["tools"] = [{"type": "function", "function": {
                "name": t["name"], "description": t["description"], "parameters": t["parameters"]}} for t in tools]
        headers = {}
        if self.auth_type == "bearer" and self.api_key:
            headers["Authorization"] = "Bearer " + self.api_key
        elif self.auth_type == "api-key" and self.api_key:
            headers["api-key"] = self.api_key
        j = self.post(_join(self.base_url, "/chat/completions"), body, headers, TIMEOUT_S)
        try:
            msg = j["choices"][0]["message"]
        except (KeyError, IndexError, TypeError):
            err = j.get("error") if isinstance(j, dict) else None
            raise LlmError("the model sent no message%s" % (": %s" % err if err else ""))
        calls = []
        echo = dict(msg)
        echo["role"] = "assistant"
        raw_calls = []
        for i, tc in enumerate(msg.get("tool_calls") or []):
            tc = dict(tc) if isinstance(tc, dict) else {}
            fn = dict(tc.get("function") or {})
            args = fn.get("arguments")
            if not isinstance(args, str):
                args = json.dumps(args or {})
                fn["arguments"] = args
            tc["id"] = tc.get("id") or "call_%d" % i      # the tool results answer this id
            tc.setdefault("type", "function")
            tc["function"] = fn
            raw_calls.append(tc)
            calls.append({"id": tc["id"], "name": fn.get("name") or "", "arguments": args})
        if raw_calls:
            echo["tool_calls"] = raw_calls
        content = msg.get("content")
        if isinstance(content, list):
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
        return Reply(content or "", calls, msg.get("reasoning_content") or "", j, echo)

    # ── Anthropic-compatible ─────────────────────────────────────────
    def _anthropic(self, system, messages, tools):
        conv = []
        for m in messages:
            role = m["role"]
            if role == "tool":
                block = {"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": m.get("content") or ""}
                if conv and conv[-1]["role"] == "user" and isinstance(conv[-1]["content"], list):
                    conv[-1]["content"].append(block)
                else:
                    conv.append({"role": "user", "content": [block]})
            elif role == "assistant" and m.get("tool_calls"):
                blocks = [{"type": "text", "text": m["content"]}] if m.get("content") else []
                for tc in m["tool_calls"]:
                    try:
                        inp = json.loads(tc["function"]["arguments"] or "{}")
                    except ValueError:
                        inp = {}
                    blocks.append({"type": "tool_use", "id": tc["id"], "name": tc["function"]["name"], "input": inp})
                conv.append({"role": "assistant", "content": blocks})
            else:
                conv.append({"role": role, "content": m.get("content") or ""})
        body = {"model": self.model, "system": system, "messages": conv, "max_tokens": MAX_TOKENS}
        if tools:
            body["tools"] = [{"name": t["name"], "description": t["description"],
                              "input_schema": t["parameters"]} for t in tools]
        headers = {"anthropic-version": ANTHROPIC_VERSION}
        if self.api_key:
            headers["x-api-key"] = self.api_key
        j = self.post(_join(self.base_url, "/messages"), body, headers, TIMEOUT_S)
        if not isinstance(j, dict) or not isinstance(j.get("content"), list):
            raise LlmError("the model sent no message")
        text, calls = "", []
        for b in j["content"]:
            if b.get("type") == "text":
                text += b.get("text", "")
            elif b.get("type") == "tool_use":
                calls.append({"id": b.get("id"), "name": b.get("name"), "arguments": json.dumps(b.get("input") or {})})
        return Reply(text, calls, "", j)
