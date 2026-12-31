"""mpx_localname.py -- publishes MP4-xxxxxx.local -> this board's LAN IPv4 with avahi-publish-address.

Runs as one persistent systemd service. Starts ONE `avahi-publish-address` child and leaves it running:
it only restarts the child when the name or IP changes or the child exits. Never restarts avahi-daemon.
"""
import os
import signal
import subprocess
import time
from pathlib import Path

NAME_FILE = os.environ.get("MPX_MDNS_NAME_FILE", "/etc/mpx-mdns-name")
CHECK_S = 5.0


def board_ip(out):
    """first non-Docker, non-loopback, non-link-local IPv4 from `hostname -I` output"""
    for a in str(out or "").split():
        parts = a.split(".")
        if len(parts) != 4 or not all(p.isdigit() and 0 <= int(p) <= 255 for p in parts):
            continue
        if a.startswith("127.") or a.startswith("169.254."):
            continue
        if int(parts[0]) == 172 and 16 <= int(parts[1]) <= 31:
            continue
        return a
    return ""


class Publisher:
    def __init__(self, spawn=None):
        self.proc = None
        self.key = None          # (stem, ip) currently being published
        self._spawn = spawn or self._default_spawn

    @staticmethod
    def _default_spawn(stem, ip):
        return subprocess.Popen(
            ["avahi-publish-address", "-a", "-R", "-f", stem + ".local", ip],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

    def ensure(self, stem, ip):
        """returns True only when a new child was started; does nothing when already publishing stem.ip"""
        alive = self.proc is not None and self.proc.poll() is None
        if not stem or not ip:
            self._close()
            return False
        if alive and self.key == (stem, ip):
            return False
        self._close()
        self.proc = self._spawn(stem, ip)
        self.key = (stem, ip)
        return True

    def close(self):
        self._close()

    def _close(self):
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except Exception:
                self.proc.kill()
                try:
                    self.proc.wait(timeout=2)
                except Exception:
                    pass
        self.proc = None
        self.key = None


def main():
    pub = Publisher()

    def stop_signal(_signum, _frame):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop_signal)
    signal.signal(signal.SIGINT, stop_signal)
    try:
        while True:
            try:
                stem = Path(NAME_FILE).read_text().strip().split()[0]
            except (OSError, IndexError):
                stem = ""
            try:
                out = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=5).stdout
            except (OSError, subprocess.SubprocessError):
                out = ""
            pub.ensure(stem, board_ip(out))
            time.sleep(CHECK_S)
    finally:
        pub.close()


if __name__ == "__main__":
    main()
