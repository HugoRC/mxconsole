#!/bin/bash
# Install the udev rule that lets your user drive the console without root.
# Run with sudo from a terminal:   sudo ./enable-device-access.sh
#
# Separate from install.sh because it is the only step that needs root, and it
# is worth re-running on its own when the console is plugged into another port
# or another machine.
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "run this with sudo:  sudo $0" >&2
  exit 1
fi

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RULE_SRC="$REPO/udev/70-mxcreativeconsole.rules"
RULE_DST="/etc/udev/rules.d/70-mxcreativeconsole.rules"

install -m 0644 "$RULE_SRC" "$RULE_DST"
udevadm control --reload-rules
udevadm trigger --subsystem-match=hidraw --subsystem-match=input

echo "installed $RULE_DST"
echo
echo "current access:"
for node in /dev/hidraw*; do
  [[ -e "$node" ]] || continue
  name=$(cat "/sys/class/hidraw/$(basename "$node")/device/uevent" 2>/dev/null | sed -n 's/^HID_NAME=//p')
  [[ "$name" == *"MX Creative"* ]] && ls -l "$node"
done

echo
echo "If the nodes still show root-only access, replug the console or log out"
echo "and back in, then restart the daemon:"
echo "  systemctl --user restart mxconsole"
