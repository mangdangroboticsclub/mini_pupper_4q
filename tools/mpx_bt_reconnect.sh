#!/bin/sh
# mpx_bt_reconnect.sh -- keep the robot's Bluetooth headset connected (tools/mpx-bt.service)
#
# A headset that is switched on reconnects to the device it likes best (often
# the phone), not to the robot. Every 15 s this connects every paired, trusted
# device that plays audio ("Audio Sink") and is not connected. A headset that
# is off just fails the attempt (a few seconds), nothing else happens.
#
# Runs as the arduino user (systemd --user, kept running by linger), like PipeWire.
# Pair a headset once with tools in the README ("Headset"); trust it, and it is
# reconnected from then on. `bluetoothctl untrust <address>` stops it.
# The log (journalctl --user -u mpx-bt) says what it found and each new reason
# a connect failed, once.

PERIOD=15
last=""
say() {                      # each message once, until it changes
    [ "$1" = "$last" ] && return
    last="$1"
    echo "$1"
}
echo "watching for paired, trusted headsets every ${PERIOD}s"
while true; do
    devs=$(bluetoothctl devices 2>/dev/null | awk '/^Device/ {print $2}')
    found=0
    for dev in $devs; do
        info=$(bluetoothctl info "$dev" 2>/dev/null)
        # a headset: plays audio (Audio Sink), or says it is one (Icon: audio-*)
        echo "$info" | grep -qE "UUID: Audio Sink|Icon: audio-" || continue
        # saved on the board: some BlueZ versions say "Paired: no" for a bonded device that is off
        echo "$info" | grep -qE "Paired: yes|Bonded: yes" || continue
        echo "$info" | grep -q "Trusted: yes" || continue
        found=1
        name=$(echo "$info" | sed -n 's/^[[:space:]]*Name: //p')
        if echo "$info" | grep -q "Connected: yes"; then
            say "$name ($dev) is connected"
            continue
        fi
        out=$(timeout 20 bluetoothctl connect "$dev" 2>&1)
        if echo "$out" | grep -q "Connection successful"; then
            last=""
            echo "connected $name ($dev)"
        else
            why=$(echo "$out" | grep -E "Failed|Error|not available" | tail -1)
            say "$name ($dev) not connected (off, or busy elsewhere): ${why:-no answer}"
        fi
    done
    [ "$found" = 1 ] || say "no paired + trusted headset found (bluetoothctl pair/trust it once)"
    sleep $PERIOD
done
