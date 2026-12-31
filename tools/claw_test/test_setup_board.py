"""tools/setup_board.sh on a pretend UNO Q: stand-ins for arduino-cli, arduino-app-cli, systemctl, sudo ... that keep
their state in files, so a new board, a second run, an update and the known failures can be played through."""
import os
import shutil
import stat
import subprocess

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))

STUBS = {
    "sudo": '[ "$1" = -v ] && exit 0; exec "$@"',
    "id": 'if [ "$1" = -u ]; then echo ${FAKE_UID:-1000}; else exec /usr/bin/id "$@"; fi',
    "sleep": "exit 0",
    "hostname": 'echo "172.17.0.1 192.168.1.50 fe80::1"',
    "apt-get": 'echo "apt $*" >> $S/log; touch $S/dnsmasq',
    "dnsmasq": "exit 0",
    "docker": "echo log",
    "avahi-publish-address": "exit 0",
    "crontab": 'if [ "$1" = -l ]; then [ -f $S/cron ] && cat $S/cron || { echo "no crontab" >&2; exit 1; }; else cat > $S/cron.n; mv $S/cron.n $S/cron; fi',
    "systemctl": '''echo "systemctl $*" >> $S/log
case "$1" in
  show) D=$ETC/systemd/system/arduino-router.service.d/zz-mpx-baud.conf
        C="/usr/bin/arduino-router --unix-port /var/run/arduino-router.sock --serial-port /dev/ttyHS1 --serial-baudrate 115200"
        [ -f $S/router_running ] && C=$(cat $S/router_running)
        echo "{ path=/usr/bin/arduino-router ; argv[]=$C ; ignore_errors=no ; start_time=[n/a] ; stop_time=[n/a] ; pid=0 ; code=(null) ; status=0/0 }" ;;
  restart) [ "$2" = arduino-router ] && sed -n 's/^ExecStart=\\(..*\\)/\\1/p' $ETC/systemd/system/arduino-router.service.d/zz-mpx-baud.conf > $S/router_running
           [ "$2" = mpx-wifi ] && touch $S/wifi ;;
  is-active) [ -f $S/wifi ] && echo active || echo inactive ;;
esac; exit 0''',
    "arduino-cli": '''echo "arduino-cli $* in $PWD" >> $S/log
case "$1 $2" in
  "core list") echo "ID             Installed Latest Name"; [ -f $S/core ] && echo "arduino:zephyr $(cat $S/core)    1.1.0  Arduino UNO Q Board" ;;
  "core install") echo "${3#*@}" > $S/core ;;
  "compile --upload") [ -f sketch.ino ] || exit 1; [ -f $S/build_fails ] && { echo "error: no space"; exit 1; }; touch $S/flashed ;;
esac; exit 0''',
    "arduino-app-cli": '''echo "app $*" >> $S/log
case "$2" in
  stop) rm -f $S/app ;;
  start) n=$(cat $S/refuse 2>/dev/null || echo 0)
         if [ "$n" -gt 0 ]; then echo $((n-1)) > $S/refuse; echo '[ERROR] App "Mini Pupper Uno Q" Is Running'; exit 1; fi
         touch $S/app; echo "started successfully" ;;
esac''',
    "curl": '''u="${@: -1}"
case "$u" in
  https://downloads*) [ ! -f $S/offline ] ;;
  */unoq/hello) [ -f $S/app ] || exit 7; [ -f $S/flashed ] && [ -f $S/router_running ] && echo '{"ok": true, "hello": {"fw": 6}}' || echo '{"ok": true, "hello": {}}' ;;
  */gateway/config) [ -f $S/app ] && echo '{"cloud": "x", "enrollment_state": "activated"}' ;;
  *:7000/) [ -f $S/app ] || exit 7 ;;
esac''',
}


class Board:
    def __init__(self, tmp):
        self.home, self.s, self.etc, self.bin = (str(tmp / n) for n in ("home", "state", "etc", "bin"))
        self.usr_sbin = str(tmp / "usr_local_sbin")
        os.makedirs(self.usr_sbin, exist_ok=True)
        for d in (self.home, self.s, self.etc, self.bin):
            os.makedirs(d)
        for name, body in STUBS.items():
            p = os.path.join(self.bin, name)
            with open(p, "w") as f:
                f.write("#!/bin/bash\n" + body + "\n")
            os.chmod(p, 0o755)
        self.repo = os.path.join(self.home, "mini_pupper_4q")
        for d in ("python", "web/dist", "sketch"):
            os.makedirs(os.path.join(self.repo, d))
        os.makedirs(os.path.join(self.repo, "tools"))
        for n in ("setup_board.sh", "mpx_start.sh", "mpx-wifi.service", "mpx_wifi.py", "setup_localname.sh", "mpx_localname.py", "mpx_port80.py", "mpx-localname.service", "mpx-port80.service"):
            shutil.copy(os.path.join(REPO, "tools", n), os.path.join(self.repo, "tools", n))
        self.put(self.repo, "python/main.py", "new")
        self.put(self.repo, "web/dist/index.html", "web")
        self.put(self.repo, "sketch/sketch.ino", "sketch")
        self.put(self.repo, "app.yaml", "name: x")
        self.app = os.path.join(self.home, "ArduinoApps", "mpx_unoq")
        self.mcu = os.path.join(self.home, "mpx_mcu")

    @staticmethod
    def put(root, rel, text=""):
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text)

    def state(self, name, text=""):
        self.put(self.s, name, text)

    def read(self, *p):
        with open(os.path.join(*p)) as f:
            return f.read()

    def log(self):
        p = os.path.join(self.s, "log")
        return self.read(p) if os.path.exists(p) else ""

    def run(self, *args, script=None, **env):
        e = {"PATH": self.bin + ":/usr/bin:/bin", "HOME": self.home, "S": self.s, "ETC": self.etc, "USRSBIN": self.usr_sbin,
             "LOCALNAME_MAC": "14:b5:cd:f5:66:e7", "TMPDIR": self.s, "WAIT": "0", **env}
        r = subprocess.run(["bash", script or os.path.join(self.repo, "tools", "setup_board.sh"), *args], env=e,
                           capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
        return r.returncode, r.stdout + r.stderr


@pytest.fixture
def board(tmp_path):
    return Board(tmp_path)


def test_new_board(board):
    board.state("core", "0.51.0")                          # as a UNO Q arrives
    rc, out = board.run()
    assert rc == 0, out
    assert "http://192.168.1.50:7000" in out and "no calibration" in out
    conf = board.read(board.etc, "systemd/system/arduino-router.service.d/zz-mpx-baud.conf")
    assert conf.endswith("ExecStart=\nExecStart=/usr/bin/arduino-router --unix-port /var/run/arduino-router.sock "
                         "--serial-port /dev/ttyHS1 --serial-baudrate 460800\n")
    assert board.read(board.s, "core").strip() == "1.1.0"
    assert board.read(board.mcu, "sketch/sketch.ino") == "sketch" and board.read(board.app, "python/main.py") == "new"
    assert board.read(board.app, "web/dist/index.html") == "web"
    assert not os.path.exists(os.path.join(board.app, "sketch"))
    assert board.read(board.s, "cron").count("@reboot") == 1
    assert os.stat(os.path.join(board.home, "mpx_start.sh")).st_mode & stat.S_IXUSR
    assert board.app + "/tools/mpx_wifi.py" in board.read(board.etc, "systemd/system/mpx-wifi.service")
    assert "in %s/sketch" % board.mcu in board.log()
    rc, out = board.run("--check")
    assert rc == 0 and "All good" in out, out


def test_again_and_update_keep_the_robots_own_files(board):
    board.state("cron", "0 3 * * * backup\n")
    assert board.run()[0] == 0
    board.put(board.app, "nvs.json", "calibration")
    board.put(board.app, ".identity/identity.json", "key")
    board.put(board.app, "fs/skill.lua", "bought")
    board.put(board.app, "assets/old.js", "stale")
    board.put(board.mcu, "sketch/old_file.cpp", "gone from the repository")
    board.put(board.repo, "python/main.py", "newer")
    open(os.path.join(board.s, "log"), "w").close()
    rc, out = board.run()
    assert rc == 0, out
    assert [board.read(board.app, f) for f in ("nvs.json", ".identity/identity.json", "fs/skill.lua")] == ["calibration", "key", "bought"]
    assert board.read(board.app, "python/main.py") == "newer" and "no calibration" not in out
    assert not os.path.exists(os.path.join(board.app, "assets"))
    assert not os.path.exists(os.path.join(board.mcu, "sketch/old_file.cpp"))
    assert board.read(board.s, "cron") == "0 3 * * * backup\n@reboot %s/mpx_start.sh > %s/app_autostart.log 2>&1\n" % (board.home, board.home)
    assert "restart arduino-router" not in board.log() and "core install" not in board.log()   # done already: left alone


def test_is_running_refusal_is_retried(board):
    board.state("refuse", "2")
    rc, out = board.run()
    assert rc == 0 and out.count("Is Running") == 2, out


def test_newer_core_is_kept(board):
    board.state("core", "1.10.0")
    assert board.run()[0] == 0 and board.read(board.s, "core") == "1.10.0"


def test_failures_stop_with_the_reason(board):
    assert "without sudo" in board.run(FAKE_UID="0")[1]
    board.state("offline")
    rc, out = board.run()
    assert rc == 1 and "no internet" in out and board.log() == ""      # nothing changed yet
    os.remove(os.path.join(board.s, "offline"))
    board.state("build_fails")
    rc, out = board.run()
    assert rc == 1 and "build or the flash failed" in out and "Done" not in out
    os.remove(os.path.join(board.bin, "arduino-cli"))
    assert "not on your PC" in board.run()[1]


def test_check_changes_nothing_and_says_what_to_do(board):
    before = sorted(os.listdir(board.home))
    rc, out = board.run("--check")
    assert rc == 1 and "All good" not in out
    for w in ("Linux is starting", "core arduino:zephyr is missing", "no sketch", "no app", "web app is stopped", "power-on", "Wi-Fi helper"):
        assert w in out, w
    assert sorted(os.listdir(board.home)) == before and not os.path.exists(os.path.join(board.etc, "systemd"))
    assert "restart" not in board.log() and "install" not in board.log()


def test_run_from_the_app_folder(board):
    """files copied with scp instead of git clone: the script is in the app folder, the sketch already in place"""
    assert board.run()[0] == 0
    script = os.path.join(board.app, "tools", "setup_board.sh")
    rc, out = board.run(script=script)
    assert rc == 0, out
    assert board.read(board.mcu, "sketch/sketch.ino") == "sketch"


def test_sketch_folder_in_the_app_is_moved_away(board):
    board.put(board.app, "sketch/sketch.ino", "old")
    rc, out = board.run()
    assert rc == 0 and not os.path.exists(os.path.join(board.app, "sketch")), out
    assert board.read(board.mcu, "sketch.from_app/sketch.ino") == "old"


def test_no_wifi_and_options(board):
    rc, out = board.run("--no-wifi")
    assert rc == 0 and not os.path.exists(os.path.join(board.etc, "systemd/system/mpx-wifi.service"))
    assert board.run("--nope")[0] == 2
    rc, out = board.run("--help")
    assert rc == 0 and "git clone" in out and "set -u" not in out


# ── local name MP4-xxxxxx.local: set up once, skipped when already active ──
def test_localname_set_up_once_and_skipped_on_second_setup(board):
    rc, out = board.run()
    assert rc == 0, out
    assert board.read(board.etc, "mpx-mdns-name").strip() == "mp4-f566e7"
    assert board.read(board.app, ".mdns_name").strip() == "MP4-F566E7"
    assert "mp4-f566e7.local" in out and "set up" in out
    log1 = board.log()
    assert "restart mpx-localname.service" in log1 and "restart mpx-port80.service" in log1

    # Second setup run: localname helper must not restart or reinstall anything.
    open(os.path.join(board.s, "log"), "w").close()
    rc, out = board.run()
    assert rc == 0, out
    log2 = board.log()
    assert "already set up and running (nothing changed)" in out
    bad_local = [l for l in log2.splitlines() if any(s in l for s in ("mpx-localname", "mpx-port80")) and not l.startswith("systemctl is-")]
    assert bad_local == [] and "apt " not in log2

    rc, out = board.run("--check")
    assert rc == 0 and "All good" in out


def test_localname_standalone_does_zero_mutations_on_repeat(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    sdir = tmp_path / "state"
    sdir.mkdir()

    stubs = {
        "sudo": 'exec "$@"',
        "avahi-publish-address": "exit 0",
        "apt-get": 'echo "apt $*" >> "$S/calls"; exit 0',
        "systemctl": r"""
echo "systemctl $*" >> "$S/calls"
for last in "$@"; do :; done
case "$1" in
  is-enabled) [ -f "$S/enabled_$last" ] && exit 0 || exit 1 ;;
  is-active) [ -f "$S/active_$last" ] && exit 0 || exit 1 ;;
  enable) touch "$S/enabled_$last" ;;
  restart) touch "$S/active_$2" ;;
esac
exit 0
""",
    }
    for name, body in stubs.items():
        f = bin_dir / name
        f.write_text("#!/bin/bash\n" + body + "\n")
        f.chmod(0o755)

    etc, usrsbin, app = (tmp_path / n for n in ("etc", "usr", "app"))
    for d in (etc, usrsbin, app, app / "tools"):
        d.mkdir(exist_ok=True, parents=True)

    import shutil
    src_tools = os.path.join(REPO, "tools")
    for n in ("setup_localname.sh", "mpx_localname.py", "mpx_port80.py", "mpx-localname.service", "mpx-port80.service"):
        shutil.copy(os.path.join(src_tools, n), app / "tools" / n)

    env = {
        "PATH": str(bin_dir) + ":/usr/bin:/bin", "HOME": str(tmp_path), "S": str(sdir),
        "ETC": str(etc), "USRSBIN": str(usrsbin), "APP": str(app),
        "LOCALNAME_MAC": "14:b5:cd:f5:66:e7", "TMPDIR": str(tmp_path),
    }
    script = str(app / "tools" / "setup_localname.sh")

    r1 = subprocess.run(["bash", script], env=env, capture_output=True, text=True, timeout=20)
    assert r1.returncode == 0, r1.stdout + r1.stderr
    (sdir / "calls").write_text("")

    r2 = subprocess.run(["bash", script], env=env, capture_output=True, text=True, timeout=20)
    assert r2.returncode == 0 and "already set up" in r2.stdout
    lines2 = (sdir / "calls").read_text().splitlines()
    mutating = [l for l in lines2 if any(k in l for k in ("restart", "enable ", "daemon-reload", "stop", "start")) or l.startswith(("apt", "install"))]
    assert mutating == [], lines2

    # Inactive service gets restarted while the already-active sibling is left alone.
    (sdir / "active_mpx-localname.service").unlink()
    (sdir / "calls").write_text("")
    r3 = subprocess.run(["bash", script], env=env, capture_output=True, text=True, timeout=20)
    assert r3.returncode == 0
    lines3 = (sdir / "calls").read_text().splitlines()
    assert "systemctl restart mpx-localname.service" in lines3
    assert "systemctl restart mpx-port80.service" not in lines3

    # Stem from /etc/mpx-mdns-name is reused even if MAC later changes.
    env2 = dict(env, LOCALNAME_MAC="14:b5:cd:f5:99:99")
    subprocess.run(["bash", script], env=env2, check=True, capture_output=True)
    assert (etc / "mpx-mdns-name").read_text().strip() == "mp4-f566e7"
