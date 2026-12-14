"""claw/fs.py -- the robot's own files, as the ESP's LittleFS had them.

The ESP keeps skills (/moonwalk.mpxe), Lua scripts (/lua/...), the agent's data
(/agent/...) and anything a skill or script writes in one LittleFS partition, and
every route and binding names files by their path in it ("/x.wasm"). Here that
partition is the folder fs/ in the app folder; a path never leaves it.
"""
import os
import shutil
import threading

QUOTA = 64 * 1024 * 1024          # what /v1/fs/info reports as the partition size


class FsError(Exception):
    pass


class RobotFS:
    def __init__(self, base_dir, quota=QUOTA):
        self.root = os.path.realpath(os.path.join(base_dir, "fs"))
        self.quota = quota
        self.lock = threading.RLock()
        os.makedirs(self.root, exist_ok=True)

    # ── paths ─────────────────────────────────────────────────────────
    @staticmethod
    def norm(path):
        """'x.wasm', '/fs/x.wasm', '/x.wasm' -> '/x.wasm'; None if it tries to leave"""
        p = str(path or "").replace("\\", "/").strip()
        if p.startswith("/fs/"):
            p = p[3:]
        if not p.startswith("/"):
            p = "/" + p
        parts = [s for s in p.split("/") if s not in ("", ".")]
        if any(s == ".." for s in parts) or any("\x00" in s for s in parts):
            return None
        return "/" + "/".join(parts)

    def real(self, path):
        p = self.norm(path)
        if p is None:
            raise FsError("invalid path")
        full = os.path.realpath(os.path.join(self.root, p.lstrip("/")))
        if full != self.root and not full.startswith(self.root + os.sep):
            raise FsError("invalid path")
        return full

    # ── files ─────────────────────────────────────────────────────────
    def exists(self, path):
        try:
            return os.path.isfile(self.real(path))
        except FsError:
            return False

    def is_dir(self, path):
        try:
            return os.path.isdir(self.real(path))
        except FsError:
            return False

    def read(self, path):
        """bytes, or None"""
        try:
            with open(self.real(path), "rb") as f:
                return f.read()
        except (OSError, FsError):
            return None

    def size(self, path):
        try:
            return os.path.getsize(self.real(path))
        except (OSError, FsError):
            return 0

    def used(self):
        n = 0
        for d, _, files in os.walk(self.root):
            for f in files:
                try:
                    n += os.path.getsize(os.path.join(d, f))
                except OSError:
                    pass
        return n

    def stats(self):
        """(total, used) bytes"""
        used = self.used()
        try:
            free_disk = shutil.disk_usage(self.root).free
        except OSError:
            free_disk = 0
        return min(self.quota, used + free_disk), used

    def write(self, path, data):
        """(True, None) or (False, why); why "no room" when the quota is full"""
        if isinstance(data, str):
            data = data.encode("utf-8")
        data = bytes(data)
        try:
            full = self.real(path)
        except FsError as e:
            return False, str(e)
        with self.lock:
            old = os.path.getsize(full) if os.path.isfile(full) else 0
            total, used = self.stats()
            if used - old + len(data) > total:
                return False, "no room"
            try:
                os.makedirs(os.path.dirname(full), exist_ok=True)
                tmp = full + ".part"
                with open(tmp, "wb") as f:
                    f.write(data)
                os.replace(tmp, full)
                return True, None
            except OSError as e:
                return False, str(e)

    def delete(self, path):
        try:
            full = self.real(path)
        except FsError:
            return False
        with self.lock:
            try:
                if os.path.isdir(full):
                    os.rmdir(full)
                else:
                    os.remove(full)
                return True
            except OSError:
                return False

    def list_dir(self, path="/"):
        """[(name, is_dir, size)] or None when there is no such folder"""
        try:
            full = self.real(path)
        except FsError:
            return None
        if not os.path.isdir(full):
            return None
        out = []
        for name in sorted(os.listdir(full)):
            if name.endswith(".part"):
                continue
            p = os.path.join(full, name)
            d = os.path.isdir(p)
            out.append((name, d, 0 if d else os.path.getsize(p)))
        return out

    def list_files(self, path="/"):
        """every file under path, as robot paths ('/lua/a.lua')"""
        try:
            full = self.real(path)
        except FsError:
            return []
        out = []
        for d, _, files in os.walk(full):
            for f in files:
                if f.endswith(".part"):
                    continue
                rel = os.path.relpath(os.path.join(d, f), self.root).replace(os.sep, "/")
                out.append("/" + rel)
        return sorted(out)
