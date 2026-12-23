"""web_speed.py -- the web app's own files (assets/: m.js, the 3D model, the CSS ...) sent compressed and revalidated.

The app is about 1.5 MB of files (m.js 570 KB, the 3D library 460 KB, ...) and its service worker asks for them again
on every visit. Served here, each file goes out gzip-compressed (about a quarter of the size) with an ETag, and a
visit that already has it gets "304 Not Modified" (a few bytes) instead of the file. The compressed copy is made once
and kept until the file changes.

A plain ASGI middleware: only GET / HEAD of an existing file in assets/ is answered here. Everything else (the API,
the camera stream, the page itself with its added scripts, websockets) goes on to the app untouched.
"""
import gzip
import hashlib
import os
import threading

TYPES = {".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css", ".json": "application/json",
         ".svg": "image/svg+xml", ".html": "text/html; charset=utf-8", ".webmanifest": "application/manifest+json"}
SKIP = {"sw.js", "index.html"}       # the service worker as is; the page: camera.py adds the scripts to it


class FileCache:
    def __init__(self, root):
        self.root = os.path.realpath(root)
        self._lock = threading.Lock()
        self._files = {}

    def path(self, url_path):
        rel = url_path.lstrip("/")
        if not rel or os.path.basename(rel) in SKIP or os.path.splitext(rel)[1].lower() not in TYPES:
            return None
        full = os.path.realpath(os.path.join(self.root, rel))
        if not full.startswith(self.root + os.sep) or not os.path.isfile(full):
            return None
        return full

    def get(self, full):
        """(raw, gzipped, etag), made again when the file changed"""
        st = os.stat(full)
        stamp = (st.st_mtime_ns, st.st_size)
        with self._lock:
            hit = self._files.get(full)
            if hit and hit[0] == stamp:
                return hit[1:]
        with open(full, "rb") as f:
            raw = f.read()
        gz = gzip.compress(raw, 6, mtime=0)
        etag = '"%s"' % hashlib.sha1(raw).hexdigest()[:20]
        with self._lock:
            self._files[full] = (stamp, raw, gz, etag)
        return raw, gz, etag


class WebSpeed:
    def __init__(self, app, assets_dir):
        self.app = app
        self.cache = FileCache(assets_dir)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("method") in ("GET", "HEAD"):
            path = scope.get("path", "")
            full = None if path.startswith(("/v1/", "/unoq/")) else self.cache.path(path)
            if full:
                await self._file(scope, send, full)
                return
        await self.app(scope, receive, send)

    async def _file(self, scope, send, full):
        raw, gz, etag = self.cache.get(full)
        req = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        headers = [(b"etag", etag.encode()), (b"cache-control", b"no-cache"), (b"vary", b"Accept-Encoding")]
        if etag in [t.strip() for t in req.get("if-none-match", "").split(",")]:
            await send({"type": "http.response.start", "status": 304, "headers": headers})
            await send({"type": "http.response.body", "body": b""})
            return
        body = raw
        if "gzip" in req.get("accept-encoding", ""):
            body = gz
            headers.append((b"content-encoding", b"gzip"))
        ctype = TYPES[os.path.splitext(full)[1].lower()]
        headers += [(b"content-type", ctype.encode()), (b"content-length", str(len(body)).encode())]
        await send({"type": "http.response.start", "status": 200, "headers": headers})
        await send({"type": "http.response.body", "body": body if scope["method"] == "GET" else b""})


def install(app, assets_dir):
    app.add_middleware(WebSpeed, assets_dir=assets_dir)
