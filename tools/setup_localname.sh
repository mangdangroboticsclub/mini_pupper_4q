#!/bin/bash
# setup_localname.sh -- idempotently set up MP4-xxxxxx.local on this board, plus port 80 -> 7000.
#
#   bash setup_localname.sh            set up whatever is missing/stale; do nothing if already active
#   bash setup_localname.sh --check    read-only check (exit 0 when fully configured and running)
#
# Runs as the arduino user and calls sudo only when a change is actually needed. Safe to re-run:
# when all files match and both services are enabled and active it prints "already" and exits without
# writing files, running apt, reloading/restarting systemd units, or touching iptables / avahi-daemon.
set -u

HERE=$(cd "$(dirname "$0")" && pwd)
APP=${APP:-${HOME:-/home/arduino}/ArduinoApps/mpx_unoq}
ETC=${ETC:-/etc}
USRSBIN=${USRSBIN:-/usr/local/sbin}

CHECK=0
case "${1:-}" in
    "") ;;
    --check) CHECK=1 ;;
    -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
    *) echo "unknown option: $1 (try --help)" >&2; exit 2 ;;
esac

TMPD=$(mktemp -d "${TMPDIR:-/tmp}/mpx_localname.XXXXXXXX") || exit 1
trap 'rm -rf "$TMPD"' EXIT

# Once chosen, keep /etc/mpx-mdns-name so the name never changes on later runs (even if Wi-Fi MAC changes).
STEM=""
if [ -s "$ETC/mpx-mdns-name" ]; then
    STEM=$(head -n 1 "$ETC/mpx-mdns-name" | tr -d ' \r\n')
fi
if [ -z "$STEM" ]; then
    MAC=${LOCALNAME_MAC:-}
    if [ -z "$MAC" ]; then
        DEV=$(ip route show default 2>/dev/null | awk '/^default/ {print $5; exit}')
        DEV=${DEV:-wlan0}
        [ -r "/sys/class/net/$DEV/address" ] && MAC=$(cat "/sys/class/net/$DEV/address")
    fi
    HEX=$(printf '%s' "$MAC" | tr -d ':\r\n ' | tr 'A-F' 'a-z')
    if [ "${#HEX}" -ge 6 ]; then HEX=${HEX: -6}; else HEX=""; fi
    case "$HEX" in *[!0-9a-f]*) HEX="" ;; esac
    if [ -z "$HEX" ]; then
        echo "local name: could not read a MAC address to derive MP4-xxxxxx" >&2
        exit 1
    fi
    STEM="mp4-$HEX"
fi
case "$STEM" in
    *[!a-z0-9-]*|-*|*-) echo "local name: bad stem in $ETC/mpx-mdns-name: $STEM" >&2; exit 1 ;;
esac

UPPER=$(printf '%s' "$STEM" | tr 'a-z' 'A-Z')
FQDN="$STEM.local"

printf '%s\n' "$STEM" > "$TMPD/name"
printf '%s\n' "$UPPER" > "$TMPD/mdns_name"
cp "$HERE/mpx_localname.py" "$TMPD/mpx-localname.py"
cp "$HERE/mpx-localname.service" "$TMPD/mpx-localname.service"
cp "$HERE/mpx_port80.py" "$TMPD/mpx-port80.py"
cp "$HERE/mpx-port80.service" "$TMPD/mpx-port80.service"
cat > "$TMPD/mpx-web.service" <<'XML'
<?xml version="1.0" standalone='no'?>
<!DOCTYPE service-group SYSTEM "avahi-service.dtd">
<service-group>
  <name>Mini Pupper 4Q</name>
  <service>
    <type>_http._tcp</type>
    <port>80</port>
  </service>
</service-group>
XML

active_ok() { systemctl is-active --quiet "$1" >/dev/null 2>&1; }
enabled_ok() { systemctl is-enabled --quiet "$1" >/dev/null 2>&1; }

all_ok() {
    command -v avahi-publish-address >/dev/null 2>&1 || return 1
    [ -f "$ETC/mpx-mdns-name" ] && cmp -s "$TMPD/name" "$ETC/mpx-mdns-name" || return 1
    [ -f "$APP/.mdns_name" ] && cmp -s "$TMPD/mdns_name" "$APP/.mdns_name" || return 1
    cmp -s "$TMPD/mpx-localname.py" "$USRSBIN/mpx-localname.py" 2>/dev/null || return 1
    cmp -s "$TMPD/mpx-localname.service" "$ETC/systemd/system/mpx-localname.service" 2>/dev/null || return 1
    cmp -s "$TMPD/mpx-port80.py" "$USRSBIN/mpx-port80.py" 2>/dev/null || return 1
    cmp -s "$TMPD/mpx-port80.service" "$ETC/systemd/system/mpx-port80.service" 2>/dev/null || return 1
    cmp -s "$TMPD/mpx-web.service" "$ETC/avahi/services/mpx-web.service" 2>/dev/null || return 1
    enabled_ok mpx-localname.service || return 1
    enabled_ok mpx-port80.service || return 1
    active_ok mpx-localname.service || return 1
    active_ok mpx-port80.service || return 1
    return 0
}

if [ "$CHECK" = 1 ]; then
    if all_ok; then
        echo "$FQDN configured and running"
        exit 0
    fi
    echo "$FQDN not fully set up (run setup_localname.sh)"
    exit 1
fi

if all_ok; then
    echo "local name: $FQDN already set up and running (nothing changed)"
    exit 0
fi

# ── apply only what is missing or differs ──
sudo mkdir -p "$USRSBIN" "$ETC/systemd/system" "$ETC/avahi/services" || exit 1

if ! command -v avahi-publish-address >/dev/null 2>&1; then
    sudo apt-get install -y avahi-utils || { echo "local name: could not install avahi-utils" >&2; exit 1; }
fi

UNITS_CHANGED=0
LOCAL_CHANGED=0
PORT_CHANGED=0

put_root() { # mode staged_file target: sets CHANGED=0/1, returns non-zero only if install failed
    CHANGED=0
    if [ -f "$3" ] && cmp -s "$2" "$3"; then
        return 0
    fi
    sudo install -m "$1" "$2" "$3" || return 1
    CHANGED=1
}

put_root 644 "$TMPD/name" "$ETC/mpx-mdns-name" || exit 1; [ "$CHANGED" = 1 ] && LOCAL_CHANGED=1
put_root 755 "$TMPD/mpx-localname.py" "$USRSBIN/mpx-localname.py" || exit 1; [ "$CHANGED" = 1 ] && LOCAL_CHANGED=1
put_root 644 "$TMPD/mpx-localname.service" "$ETC/systemd/system/mpx-localname.service" || exit 1
if [ "$CHANGED" = 1 ]; then LOCAL_CHANGED=1; UNITS_CHANGED=1; fi
put_root 755 "$TMPD/mpx-port80.py" "$USRSBIN/mpx-port80.py" || exit 1; [ "$CHANGED" = 1 ] && PORT_CHANGED=1
put_root 644 "$TMPD/mpx-port80.service" "$ETC/systemd/system/mpx-port80.service" || exit 1
if [ "$CHANGED" = 1 ]; then PORT_CHANGED=1; UNITS_CHANGED=1; fi
# (Avahi watches /etc/avahi/services itself: do not restart avahi-daemon.)
put_root 644 "$TMPD/mpx-web.service" "$ETC/avahi/services/mpx-web.service" || exit 1

# .mdns_name lives in the app folder (owned by the arduino user); mcu_link.py picks it up within 3 s.
if [ -d "$APP" ] && { [ ! -f "$APP/.mdns_name" ] || ! cmp -s "$TMPD/mdns_name" "$APP/.mdns_name"; }; then
    cp "$TMPD/mdns_name" "$APP/.mdns_name" || true
fi

if [ "$UNITS_CHANGED" = 1 ]; then
    sudo systemctl daemon-reload || exit 1
fi

for svc in mpx-localname.service mpx-port80.service; do
    enabled_ok "$svc" || sudo systemctl enable "$svc" >/dev/null 2>&1 || exit 1
done

if [ "$LOCAL_CHANGED" = 1 ] || ! active_ok mpx-localname.service; then
    sudo systemctl restart mpx-localname.service || { echo "local name: mpx-localname failed to start" >&2; exit 1; }
fi
if [ "$PORT_CHANGED" = 1 ] || ! active_ok mpx-port80.service; then
    sudo systemctl restart mpx-port80.service || { echo "local name: mpx-port80 failed to start" >&2; exit 1; }
fi

echo "local name: $FQDN set up -> http://$UPPER.local (also :7000)"
