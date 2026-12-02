#!/bin/bash
# setup_camera.sh -- the IMX219 camera on the UNO Media Carrier's CAMERA0 (README "Camera")
#
# First enable the camera the official way (once):
#     sudo arduino-linux-config     -> UNO Media Carrier, IMX219 on CSI0, 2 lanes
# Then `cam -l` lists imx219, but every capture fails with ENXIO
# (dmesg: "imx219 0-0010: Error writing reg 0x0100: -6"): the sensor is held in
# reset / unpowered while it streams. This patches the board's device tree:
#   * the sensor (CSI0, i2c address 0x10): no reset-gpios
#     (its reset line is on the carrier's I/O expander and is released too late);
#   * its power switch cam-pwr-csi0: regulator-always-on + regulator-boot-on.
# arduino-linux-config writes the device tree again, so run this again after it.
#
#   tools/setup_camera.sh            patch (keeps a backup), then power the board off and on
#   tools/setup_camera.sh --check    say whether the device tree has the fix
#   tools/setup_camera.sh --restore  put the device tree from before the patch back
#
# DTB=<file> works on another file (a copy, for a test).
set -euo pipefail

DTB=${DTB:-/boot/efi/dtb/qcom/qrb2210-arduino-imola.dtb}
SENSOR=/soc@0/cci@5c1b000/i2c-bus@0/sensor@10
POWER=/cam-pwr-csi0
SUDO=""; [ "$(id -u)" -eq 0 ] || SUDO=sudo
[ -w "$DTB" ] && SUDO=""

need_tools() {
    command -v fdtget >/dev/null && command -v fdtput >/dev/null && \
        command -v dtc >/dev/null && command -v fdtoverlay >/dev/null && return
    echo "installing the device-tree tools (device-tree-compiler)"
    sudo apt-get install -y device-tree-compiler
}
has_prop() { fdtget -p "$1" "$2" 2>/dev/null | grep -qx "$3"; }
fixed() {
    ! has_prop "$1" "$SENSOR" reset-gpios && has_prop "$1" "$POWER" regulator-always-on \
        && has_prop "$1" "$POWER" regulator-boot-on
}

need_tools
[ -f "$DTB" ] || { echo "no $DTB: is this an UNO Q?"; exit 1; }
if ! fdtget -p "$DTB" "$SENSOR" >/dev/null 2>&1 || ! fdtget -p "$DTB" "$POWER" >/dev/null 2>&1; then
    echo "The camera is not enabled in $DTB."
    echo "Run: sudo arduino-linux-config   (UNO Media Carrier, IMX219 on CSI0), then this again."
    exit 1
fi

case "${1:-}" in
--check)
    if fixed "$DTB"; then echo "camera fix: in place ($DTB)"; exit 0; fi
    echo "camera fix: missing ($DTB)"; exit 1 ;;
--restore)
    [ -f "$DTB.orig" ] || { echo "no backup $DTB.orig"; exit 1; }
    $SUDO cp "$DTB.orig" "$DTB"
    echo "restored $DTB from $DTB.orig: power the board off and on"
    exit 0 ;;
"") ;;
*) sed -n '2,20p' "$0"; exit 2 ;;
esac

if fixed "$DTB"; then
    echo "camera fix: already in place ($DTB)"
    exit 0
fi

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cp "$DTB" "$work/in.dtb"
# 1. the sensor: no reset line
has_prop "$work/in.dtb" "$SENSOR" reset-gpios && fdtput -d "$work/in.dtb" "$SENSOR" reset-gpios
# 2. its power switch: on from boot, always (two empty properties: an overlay sets those)
cat > "$work/power.dts" <<EOF
/dts-v1/;
/plugin/;
&{$POWER} {
	regulator-always-on;
	regulator-boot-on;
};
EOF
dtc -q -I dts -O dtb -o "$work/power.dtbo" "$work/power.dts"
fdtoverlay -i "$work/in.dtb" -o "$work/out.dtb" "$work/power.dtbo"
fixed "$work/out.dtb" || { echo "the patch did not take: $DTB not changed"; exit 1; }

# backups: .orig is the first device tree ever patched (--restore), the dated one this run's
[ -f "$DTB.orig" ] || $SUDO cp "$DTB" "$DTB.orig"
$SUDO cp "$DTB" "$DTB.bak-$(date +%Y%m%d-%H%M%S)"
$SUDO cp "$work/out.dtb" "$DTB"
sync
echo "camera fix: done ($DTB; backup $DTB.orig)"
echo "Now power the board off and on (unplug it: a reboot can keep the sensor's bad state),"
echo "then: cam -l   and   cam -c1 -C5   should list imx219 and capture 5 frames."
