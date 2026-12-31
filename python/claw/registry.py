"""claw/registry.py -- what the installed skills say about themselves (main/wasm/registry.cc).

`mpx-cli build` puts the skill's manifest in a custom WebAssembly section named
"mpx" (JSON): slug, title, description, tags/aliases/triggers, provides_gait,
abi, autorun, behaviour, on. Every .wasm / .mpxe in the robot's files is
indexed (encrypted ones are decrypted for it and the plaintext dropped); timeout_ms overrides the watchdog (0 = unlimited, behaviour=true legacy default); a file
that does not authenticate or is not WebAssembly stays listed as invalid so it
can still be deleted. GET /v1/skills/registry is to_json(), the same JSON.
"""
import json
import threading

from claw import mpxe

DEFAULT_TIMEOUT_MS = 60000


def _leb(buf, i, end):
    v, shift = 0, 0
    while i < end:
        b = buf[i]
        i += 1
        v |= (b & 0x7F) << shift
        if not b & 0x80:
            return v, i
        shift += 7
        if shift > 28:
            break
    raise ValueError("bad leb128")


def valid_module(wasm):
    if len(wasm) < 8 or wasm[:8] != b"\0asm\1\0\0\0":
        return False
    i = 8
    try:
        while i < len(wasm):
            i += 1
            size, i = _leb(wasm, i, len(wasm))
            if size > len(wasm) - i:
                return False
            i += size
    except ValueError:
        return False
    return True


def mpx_section(wasm):
    """the bytes of the custom section "mpx", or None"""
    if len(wasm) < 8 or wasm[:4] != b"\0asm":
        return None
    i = 8
    try:
        while i < len(wasm):
            sid = wasm[i]
            i += 1
            size, i = _leb(wasm, i, len(wasm))
            end = i + size
            if end > len(wasm):
                return None
            if sid == 0:
                n, j = _leb(wasm, i, end)
                if n == 3 and wasm[j:j + 3] == b"mpx":
                    return bytes(wasm[j + 3:end])
            i = end
    except ValueError:
        return None
    return None


def _text(s, n):
    s = str(s or "").replace("\n", " ").replace("\r", " ").replace("\t", " ")
    b = s.encode("utf-8")
    if len(b) <= n:
        return s
    return b[:n].decode("utf-8", "ignore")


def parse_manifest(wasm, e):
    body = mpx_section(wasm)
    if not body:
        return False
    try:
        m = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return False
    if not isinstance(m, dict):
        return False
    s = lambda k: m.get(k) if isinstance(m.get(k), str) else ""
    e["slug"] = s("slug") or e["slug"]
    e["title"] = _text(s("title") or s("name"), 80)
    e["version"] = _text(s("version"), 32)
    e["description"] = _text(s("description") or s("summary") or s("desc") or s("readme"), 240)
    e["provides_gait"] = s("provides_gait")
    kw = []
    for key in ("tags", "aliases", "triggers"):
        for item in m.get(key) or []:
            if isinstance(item, str) and item and len(kw) < 12:
                t = _text(item, 48)
                if t not in kw:
                    kw.append(t)
    e["keywords"] = kw
    if isinstance(m.get("abi"), (int, float)) and not isinstance(m.get("abi"), bool) and m["abi"] >= 0:
        e["abi"] = int(m["abi"])
    e["autorun"] = m.get("autorun") is True
    e["behaviour"] = m.get("behaviour") is True
    e["timeout_ms"] = 0 if e["behaviour"] else DEFAULT_TIMEOUT_MS
    t = m.get("timeout_ms")
    if isinstance(t, (int, float)) and not isinstance(t, bool) and 0 <= t <= 2147483647:
        e["timeout_ms"] = int(t)
    e["on"] = [x for x in (m.get("on") or []) if isinstance(x, str)]
    return True


def is_skill_file(name):
    return name.endswith(".wasm") or name.endswith(".mpxe")


class Registry:
    def __init__(self, fs, key_source, log=None):
        """key_source() -> (robot_key, robot_id) or (None, None)"""
        self.fs = fs
        self.key_source = key_source
        self.log = log or (lambda m: None)
        self._entries = []
        self._lock = threading.Lock()
        self._rescan_lock = threading.Lock()

    def load_plain(self, path, data=None):
        """the WebAssembly of an installed skill (decrypted), or raises mpxe.MpxeError / ValueError"""
        data = self.fs.read(path) if data is None else data
        if not data:
            raise ValueError("skill is empty or unreadable")
        if path.endswith(".mpxe"):
            key, rid = self.key_source()
            return mpxe.decrypt(data, key, rid)
        return data

    def rescan(self):
        with self._rescan_lock:
            nxt = []
            for path in self.fs.list_files("/"):
                if not is_skill_file(path) or path.startswith("/www/"):
                    continue
                slug = path[1:-5]
                e = {"file": path, "slug": slug, "title": slug, "version": "",
                     "description": "Runs the installed WebAssembly program '%s'." % slug,
                     "keywords": [], "abi": 0, "provides_gait": "", "autorun": False,
                     "behaviour": False, "timeout_ms": DEFAULT_TIMEOUT_MS, "valid": True, "error": "", "on": []}
                try:
                    plain = self.load_plain(path)
                    if not valid_module(plain):
                        e["valid"] = False
                        e["error"] = ("decrypted payload is not valid WebAssembly" if path.endswith(".mpxe")
                                      else "invalid WebAssembly module")
                    else:
                        parse_manifest(plain, e)
                except mpxe.MpxeError as ex:
                    e["valid"] = False
                    e["error"] = "encrypted skill failed authentication"
                    self.log("skills: cannot index %s: %s" % (path, ex))
                except ValueError as ex:
                    e["valid"] = False
                    e["error"] = str(ex)
                if not e["slug"]:
                    e["slug"] = slug
                if not e["title"]:
                    e["title"] = e["slug"]
                if not e["description"]:
                    e["description"] = ("Performs the installed movement '%s'." % e["provides_gait"]
                                        if e["provides_gait"] else
                                        "Runs the installed WebAssembly program '%s'." % e["slug"])
                nxt.append(e)
            with self._lock:
                self._entries = nxt
            self.log("skills: %d installed" % len(nxt))

    def all(self):
        with self._lock:
            return [dict(e) for e in self._entries]

    def _unique(self, pred):
        found = None
        for e in self.all():
            if not e["valid"] or not pred(e):
                continue
            if found:
                return None
            found = e
        return found

    def by_gait(self, name):
        return self._unique(lambda e: name and e["provides_gait"] == name) if name else None

    def by_slug(self, slug):
        return self._unique(lambda e: e["slug"] == slug) if slug else None

    def by_file(self, path):
        for e in self.all():
            if e["file"] == path:
                return e
        return None

    def to_json(self):
        keys = ("slug", "file", "title", "version", "description", "keywords", "abi", "provides_gait",
                "autorun", "behaviour", "timeout_ms", "valid", "error", "on")
        from claw.sandbox import ABI_VERSION
        out = []
        for e in self.all():
            d = {k: e[k] for k in keys}
            d["compatible"] = e["abi"] <= 0 or e["abi"] <= ABI_VERSION
            out.append(d)
        return {"abi_version": ABI_VERSION, "skills": out}
