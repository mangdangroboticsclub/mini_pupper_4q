#!/bin/bash
# setup_bt_audio.sh -- a Bluetooth headset for the robot's sounds (README "Headset")
#
# Run on the board as the arduino user (it asks for the password where it needs root):
#   tools/setup_bt_audio.sh              set the board up, once
#   tools/setup_bt_audio.sh pair         list the headsets in pairing mode nearby
#   tools/setup_bt_audio.sh pair <addr>  pair, trust and connect one (headset in pairing mode)
#   tools/setup_bt_audio.sh status       what the board and the sound system see
#
# What "set up" does, and why (each found the hard way on the UNO Q):
#  1. WirePlumber (the sound system's manager) only gives Bluetooth audio to a user
#     with an active login seat; the board has no screen session: turn that off.
#  2. The HDMI login screen (lightdm) runs its own sound system, which grabs Bluetooth
#     first ("RegisterProfile ... NotPermitted"): Bluetooth off in that one.
#  3. App Lab turns the sound system off when the robot app stops (it owns "linger"):
#     the headset dropped at every app restart. Linger on, owned by us.
#  4. The headset reconnects to its favourite device (often the phone), not the robot:
#     the mpx-bt service connects the paired, trusted headset every 15 s.
# Headset mode (HFP, the headset's microphone) passes no audio on the UNO Q: the app
# keeps the headset in music mode (A2DP) and listens with the phone (Hold to talk).
set -euo pipefail

APP=$(cd "$(dirname "$0")/.." && pwd)
ME=$(id -un)
export XDG_RUNTIME_DIR=/run/user/$(id -u)
[ "$(id -u)" -ne 0 ] || { echo "run it as the arduino user, without sudo"; exit 1; }

wp_conf() {      # <dir> <file> <text>
    mkdir -p "$1" && printf '%s\n' "$3" > "$1/$2"
}

setup() {
    echo "1/4  Bluetooth audio for $ME without a screen session"
    wp_conf "$HOME/.config/wireplumber/wireplumber.conf.d" 51-mpx-bluetooth.conf \
'wireplumber.profiles = {
  main = {
    monitor.bluez.seat-monitoring = disabled
  }
}'
    echo "2/4  the HDMI login screen leaves Bluetooth alone"
    if getent passwd lightdm >/dev/null; then
        lh=$(getent passwd lightdm | cut -d: -f6)
        sudo mkdir -p "$lh/.config/wireplumber/wireplumber.conf.d"
        printf '%s\n' 'wireplumber.profiles = {
  main = {
    monitor.bluez = disabled
    monitor.bluez-midi = disabled
  }
}' | sudo tee "$lh/.config/wireplumber/wireplumber.conf.d/51-no-bluetooth.conf" >/dev/null
        sudo chown -R lightdm: "$lh/.config"
        lu=$(id -u lightdm)
        [ -d "/run/user/$lu" ] && sudo -u lightdm env XDG_RUNTIME_DIR="/run/user/$lu" \
            systemctl --user restart wireplumber 2>/dev/null || true
    else
        echo "     (no lightdm on this board)"
    fi
    echo "3/4  the sound system keeps running when the robot app stops"
    sudo loginctl enable-linger "$ME"
    sudo touch "/var/lib/systemd/linger/$ME"      # ours now: App Lab leaves it on
    systemctl --user restart wireplumber || true
    echo "4/4  the robot reconnects the paired headset (mpx-bt service)"
    mkdir -p "$HOME/.config/systemd/user"
    sed "s#/home/arduino/ArduinoApps/mpx_unoq#$APP#g" "$APP/tools/mpx-bt.service" \
        > "$HOME/.config/systemd/user/mpx-bt.service"
    systemctl --user daemon-reload
    systemctl --user enable --now mpx-bt >/dev/null 2>&1
    systemctl --user restart mpx-bt
    echo
    echo "Done. Pair a headset once: put it in pairing mode, then"
    echo "    $0 pair"
}

pair() {
    local addr=${1:-}
    if [ -z "$addr" ]; then
        echo "Looking for 15 s (headset in pairing mode) ..."
        bluetoothctl --timeout 15 scan on >/dev/null 2>&1 || true
        for d in $(bluetoothctl devices | awk '/^Device/ {print $2}'); do
            info=$(bluetoothctl info "$d")
            echo "$info" | grep -qE "Icon: audio-|UUID: Audio Sink" || continue
            echo "  $d  $(echo "$info" | sed -n 's/^[[:space:]]*Name: //p')"
        done
        echo "Then: $0 pair <address>"
        return
    fi
    echo "Pairing $addr (headset in pairing mode) ..."
    # an agent, so the key is kept (bonded): one-shot "bluetoothctl pair" may not keep it
    { echo "agent NoInputNoOutput"; echo "default-agent"; echo "pairable on"
      echo "remove $addr"; sleep 2; echo "scan on"; sleep 12
      echo "pair $addr"; sleep 8; echo "trust $addr"; echo "connect $addr"; sleep 6
      echo "quit"; } | bluetoothctl >/dev/null 2>&1 || true
    info=$(bluetoothctl info "$addr" 2>/dev/null || true)
    if echo "$info" | grep -q "Bonded: yes" && echo "$info" | grep -q "Trusted: yes"; then
        echo "Paired and trusted: the robot keeps it connected."
        echo "$info" | grep -E "Name:|Connected:" | sed 's/^[[:space:]]*/  /'
    else
        echo "Not paired (Bonded/Trusted missing). Put the headset in pairing mode and try again."
        echo "$info" | grep -E "Paired|Bonded|Trusted|Connected" | sed 's/^[[:space:]]*/  /'
        exit 1
    fi
}

status() {
    echo "== Bluetooth headsets (paired)"
    for d in $(bluetoothctl devices | awk '/^Device/ {print $2}'); do
        info=$(bluetoothctl info "$d")
        echo "$info" | grep -qE "Icon: audio-|UUID: Audio Sink" || continue
        echo "  $d $(echo "$info" | sed -n 's/^[[:space:]]*Name: //p'):" \
             $(echo "$info" | grep -E "Bonded|Trusted|Connected" | tr -d '\t' | tr '\n' ' ')
    done
    echo "== Sound system"
    wpctl status 2>/dev/null | sed -n '/^Audio/,/Filters/p' || echo "  not reachable"
    echo "== Reconnect service"
    journalctl --user -u mpx-bt -n 3 --no-pager -o cat 2>/dev/null | sed 's/^/  /'
}

case "${1:-}" in
"") setup ;;
pair) pair "${2:-}" ;;
status) status ;;
*) sed -n '2,10p' "$0"; exit 2 ;;
esac
