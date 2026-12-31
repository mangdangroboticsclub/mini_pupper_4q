#!/bin/bash
# setup_board.sh -- everything a new Arduino UNO Q needs to be a Mini Pupper 4Q, in one go. Run it ON THE BOARD:
#
#   git clone --depth 1 https://github.com/mangdangroboticsclub/mini_pupper_4q.git ~/mini_pupper_4q
#   bash ~/mini_pupper_4q/tools/setup_board.sh
#
# To update later:  cd ~/mini_pupper_4q && git pull && bash tools/setup_board.sh
# What is wrong?    bash ~/mini_pupper_4q/tools/setup_board.sh --check      (changes nothing)
#
#   --check     only look, and say how to fix what is missing
#   --no-wifi   leave the robot's own network (MPX-Dog-XXXXXX) and the app's Wi-Fi page out
#   --yes       do not wait for Enter
#
# It can be run again at any time: what is done already is left alone, and the robot's own files (calibration,
# settings, photos, skills, its cloud key) are never touched. The steps by hand: docs/GUIDE.md "Install".
set -u

CORE=arduino:zephyr
CORE_MIN=1.1.0               # older ones do not know this sketch's options (sketch/sketch.yaml pins the exact one)
BAUD=460800
HOME_DIR=${HOME:-/home/arduino}
APP=$HOME_DIR/ArduinoApps/mpx_unoq
MCU=$HOME_DIR/mpx_mcu
ETC=${ETC:-/etc}             # (tests use another one)
USRSBIN=${USRSBIN:-/usr/local/sbin}
SRC=$(cd "$(dirname "$0")/.." && pwd)
HELLO=http://127.0.0.1:7000/unoq/hello
WAIT=${WAIT:-1}              # (tests: 0 = no waiting)

CHECK=0 WIFI=1 YES=0
for a in "$@"; do
    case $a in
        --check) CHECK=1 ;;
        --no-wifi) WIFI=0 ;;
        --yes|-y) YES=1 ;;
        -h|--help) sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "unknown option: $a (try --help)"; exit 2 ;;
    esac
done

if [ -t 1 ]; then B=$'\e[1m' G=$'\e[32m' R=$'\e[31m' Y=$'\e[33m' N=$'\e[0m'; else B='' G='' R='' Y='' N=''; fi
step() { printf '\n%s[%s] %s%s\n' "$B" "$1" "$2" "$N"; }
ok()   { printf '  %sok%s    %s\n' "$G" "$N" "$1"; }
note() { printf '  %snote%s  %s\n' "$Y" "$N" "$1"; }
bad()  { printf '  %sFIX%s   %s\n' "$R" "$N" "$1"; FOUND=$((FOUND + 1)); }
die()  { printf '\n%sStopped:%s %s\n' "$R" "$N" "$1"; exit 1; }
nap()  { [ "$WAIT" = 0 ] || sleep "$1"; }
FOUND=0

# ── what the board says ─────────────────────────────────────────────────
core_version() { arduino-cli core list 2>/dev/null | awk -v c="$CORE" '$1 == c { print $2 }'; }
at_least()     { [ -n "$1" ] && [ "$(printf '%s\n%s\n' "$2" "$1" | sort -V | head -1)" = "$2" ]; }
router_cmd()   { systemctl show arduino-router -p ExecStart --value 2>/dev/null | sed -n 's/.*argv\[\]=\([^;]*[^; ]\) *;.*/\1/p' | tail -1; }
router_ok()    { router_cmd | grep -Eq -- "--serial-baudrate[ =]$BAUD( |\$)"; }
robot_ok()     { curl -s -m 4 "$HELLO" 2>/dev/null | grep -q '"fw"'; }
web_ok()       { curl -s -m 4 -o /dev/null http://127.0.0.1:7000/ 2>/dev/null; }
board_ip()     { hostname -I 2>/dev/null | tr ' ' '\n' | grep -E '^[0-9]+\.' | grep -Ev '^(172\.(1[6-9]|2[0-9]|3[01])|127)\.' | head -1; }
internet()     { curl -s -m 8 -o /dev/null https://downloads.arduino.cc/ 2>/dev/null; }

# ── --check ─────────────────────────────────────────────────────────────
check() {
    echo "${B}Mini Pupper 4Q: checking this board (nothing is changed)${N}"
    local v ip st
    if router_ok; then ok "Bridge speed $BAUD"; else
        bad "Bridge speed is not $BAUD: the screen stays on \"Linux is starting\". Run setup_board.sh"; fi
    v=$(core_version)
    if at_least "$v" "$CORE_MIN"; then ok "Arduino core $CORE $v"; else
        bad "Arduino core $CORE is ${v:-missing}, it needs $CORE_MIN or newer. Run setup_board.sh"; fi
    if [ -f "$MCU/sketch/sketch.ino" ]; then ok "sketch in $MCU/sketch"; else bad "no sketch in $MCU/sketch. Run setup_board.sh"; fi
    if [ -d "$APP/sketch" ]; then bad "$APP/sketch should not be there (App Lab would try to build it): delete that folder"; fi
    if [ -f "$APP/python/main.py" ]; then ok "app in $APP"; else bad "no app in $APP. Run setup_board.sh"; fi
    if web_ok; then
        ok "web app answers"
        if robot_ok; then ok "the microcontroller answers"; else
            bad "the microcontroller does not answer: flash it again (cd $MCU/sketch && arduino-cli compile --upload .)"; fi
        st=$(curl -s -m 4 http://127.0.0.1:7000/v1/gateway/config 2>/dev/null | sed -n 's/.*"enrollment_state": *"\([a-z_]*\)".*/\1/p')
        case $st in
            activated) ok "registered with the cloud (the Store works)" ;;
            '') : ;;
            *) note "cloud registration: $st (the Store cannot sell to this robot yet; it needs internet)" ;;
        esac
    else
        bad "the web app is stopped: arduino-app-cli app start $APP   (why it stopped: docker logs --tail 40 mpx_unoq-main-1)"
    fi
    if crontab -l 2>/dev/null | grep -q mpx_start; then ok "starts by itself at power-on"; else bad "does not start at power-on. Run setup_board.sh"; fi
    if [ "$(systemctl is-active mpx-wifi 2>/dev/null)" = active ]; then ok "Wi-Fi helper"; else
        bad "the Wi-Fi helper is not running: no address on the screen without Wi-Fi, no MPX-Dog network. Run setup_board.sh"; fi
    if [ -f "$APP/tools/setup_localname.sh" ]; then
        APP="$APP" ETC="$ETC" USRSBIN="${USRSBIN:-/usr/local/sbin}" bash "$APP/tools/setup_localname.sh" --check >/dev/null 2>&1 && ok "local name (MP4-xxxxxx.local)" || note "local name not active (IP address works; run bash $APP/tools/setup_localname.sh)"
    fi
    if internet; then ok "internet"; else note "no internet (needed for the setup, the Store and the chat; not for walking)"; fi
    ip=$(board_ip)
    [ -n "$ip" ] && echo && echo "  Web app: ${B}http://$ip:7000${N}"
    echo
    if [ "$FOUND" -eq 0 ]; then echo "${G}All good.${N}"; else echo "${R}$FOUND to fix.${N} More: docs/TROUBLESHOOTING.md"; fi
    [ "$FOUND" -eq 0 ]
}

# ── the setup ───────────────────────────────────────────────────────────
[ "$(id -u)" -ne 0 ] || die "run it as the arduino user, without sudo (it asks for the password when it needs it)"
for t in arduino-cli arduino-app-cli systemctl curl; do
    command -v "$t" >/dev/null || die "$t is not here. Run this on the UNO Q itself (ssh arduino@<board IP>), not on your PC"
done
if [ "$CHECK" = 1 ]; then check; exit; fi

[ -f "$SRC/python/main.py" ] || die "$SRC is not the whole repository: git clone it on the board (see the top of this file)"
[ -f "$SRC/sketch/sketch.ino" ] || [ -f "$MCU/sketch/sketch.ino" ] || die "no sketch folder in $SRC: git clone the whole repository on the board"
internet || die "the board has no internet: connect it to a Wi-Fi with internet first (Arduino App Lab, or: sudo nmtui)"

cat <<TXT
${B}Mini Pupper 4Q: setting up this board${N} (10 to 20 minutes the first time)

  1. Close Arduino App Lab on your PC: it holds on to the board.
  2. Put the robot on a stand, legs free: they move when it starts.
TXT
if [ "$YES" = 0 ] && [ -t 0 ]; then read -r -p "  Then press Enter. " _; fi
sudo -v || die "this needs the board's password (typing shows nothing: that is normal)"

# (what needs the password comes first: a long build would outlast it)
step 1/7 "Bridge between Linux and the microcontroller at $BAUD baud"
if router_ok; then ok "already"; else
    cmd=$(router_cmd)
    case $cmd in /*) ;; *) die "could not read arduino-router's command (systemctl cat arduino-router)" ;; esac
    # its own options, with only the speed changed
    cmd=$(printf '%s' "$cmd" | sed -E 's/ --serial-baudrate[ =][0-9]+//')
    sudo mkdir -p "$ETC/systemd/system/arduino-router.service.d"
    printf '# tools/setup_board.sh: the robot needs a faster Bridge\n[Service]\nExecStart=\nExecStart=%s --serial-baudrate %s\n' "$cmd" "$BAUD" |
        sudo tee "$ETC/systemd/system/arduino-router.service.d/zz-mpx-baud.conf" >/dev/null || die "could not write the router's setting"
    sudo systemctl daemon-reload && sudo systemctl restart arduino-router || die "arduino-router did not restart: journalctl -u arduino-router -n 30"
    router_ok || die "arduino-router did not take the new speed: systemctl cat arduino-router"
    ok "set"
fi

step 2/7 "Copying the robot's files"
mkdir -p "$MCU" "$APP"
if [ -f "$SRC/sketch/sketch.ino" ] && [ "$SRC/sketch" != "$MCU/sketch" ]; then
    # a fresh folder: a file that is gone from the repository must not stay in the build
    rm -rf "$MCU/sketch.new" && cp -R "$SRC/sketch" "$MCU/sketch.new" || die "could not copy the sketch (disk space: df -h)"
    rm -rf "$MCU/sketch.prev"
    [ -d "$MCU/sketch" ] && mv "$MCU/sketch" "$MCU/sketch.prev"
    mv "$MCU/sketch.new" "$MCU/sketch"
fi
if [ "$SRC" != "$APP" ]; then
    cp -R "$SRC/python" "$SRC/tools" "$SRC/app.yaml" "$APP/" || die "could not copy the app (disk space: df -h)"
    # The Svelte build lives in web/dist (built on a PC: cd web && npm ci && npm run build). Replace it cleanly
    # and remove the old root assets/ folder from before the frontend was separated.
    [ -f "$SRC/web/dist/index.html" ] || die "no built web app in $SRC/web/dist (build it on a PC first: cd web && npm ci && npm run build)"
    rm -rf "$APP/web/dist" "$APP/assets"
    mkdir -p "$APP/web"
    cp -R "$SRC/web/dist" "$APP/web/" || die "could not copy the web app (disk space: df -h)"
fi
if [ -d "$APP/sketch" ]; then
    rm -rf "$MCU/sketch.from_app" && mv "$APP/sketch" "$MCU/sketch.from_app"
    note "moved $APP/sketch away: App Lab cannot build this sketch"
fi
ok "sketch in $MCU/sketch, app in $APP"
[ -f "$APP/nvs.json" ] || note "no calibration on this board yet: do it in the web app, Settings -> Calibration, before the robot walks"

step 3/7 "Starting by itself at power-on"
cp "$APP/tools/mpx_start.sh" "$HOME_DIR/mpx_start.sh" && chmod +x "$HOME_DIR/mpx_start.sh"
if crontab -l 2>/dev/null | grep -q mpx_start; then ok "already"; else
    { crontab -l 2>/dev/null; echo "@reboot $HOME_DIR/mpx_start.sh > $HOME_DIR/app_autostart.log 2>&1"; } | crontab - || die "could not write the crontab"
    ok "set"
fi

step 4/7 "Wi-Fi helper and local name (the MPX-Dog network, the Wi-Fi page, MP4-xxxxxx.local)"
if [ "$WIFI" = 0 ]; then note "left out (--no-wifi)"; else
    command -v dnsmasq >/dev/null || [ -x /usr/sbin/dnsmasq ] || sudo apt-get install -y dnsmasq-base || note "dnsmasq-base did not install: the robot cannot open its own network"
    sed "s#/home/arduino/ArduinoApps/mpx_unoq#$APP#g" "$APP/tools/mpx-wifi.service" | sudo tee "$ETC/systemd/system/mpx-wifi.service" >/dev/null &&
        sudo systemctl daemon-reload && sudo systemctl enable mpx-wifi >/dev/null 2>&1 && sudo systemctl restart mpx-wifi || die "the Wi-Fi helper did not start: journalctl -u mpx-wifi -n 30"
    ok "running"
fi
# Idempotent: already configured and active -> does nothing (no restart, no apt, no re-publish).
APP="$APP" ETC="$ETC" USRSBIN="$USRSBIN" bash "$APP/tools/setup_localname.sh" || note "local name helper failed (the IP address still works)"

step 5/7 "Arduino core $CORE"
v=$(core_version)
if at_least "$v" "$CORE_MIN"; then ok "$v"; else
    echo "  installed: ${v:-none}. Installing $CORE_MIN (a few hundred MB)"
    arduino-cli core update-index && arduino-cli core install "$CORE@$CORE_MIN" || die "the core did not install (internet? disk space: df -h)"
    ok "$CORE_MIN"
fi

step 6/7 "Building and flashing the microcontroller (several minutes the first time)"
arduino-app-cli app stop "$APP" >/dev/null 2>&1
(cd "$MCU/sketch" && arduino-cli compile --upload .) || die "the build or the flash failed: the lines above say why (docs/TROUBLESHOOTING.md)"
ok "flashed"

step 7/7 "Starting the robot app (the first time it downloads its Python packages)"
# "app restart" can stop the app and then refuse with "Is Running": stop, wait, start, and look for ourselves
up=0
for try in 1 2 3; do
    arduino-app-cli app stop "$APP" >/dev/null 2>&1
    nap 8
    arduino-app-cli app start "$APP"
    for _ in $(seq 1 60); do
        if robot_ok; then up=1; break; fi
        nap 3
    done
    [ "$up" = 1 ] && break
    [ "$try" -lt 3 ] && note "no answer yet, starting it again"
done
[ "$up" = 1 ] || { check; die "the app started but the robot does not answer. Send the output of: docker logs --tail 40 mpx_unoq-main-1"; }
ok "the robot answers"

ip=$(board_ip)
[ -n "$ip" ] || ip="<the address on the robot screen>"
cat <<TXT

${G}${B}Done.${N} Open  ${B}http://$ip:7000${N}  on your phone or PC.

  New robot: Settings -> Calibration first, still on the stand.
  Something odd later: bash $APP/tools/setup_board.sh --check
TXT
