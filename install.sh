#!/bin/bash
# Install the MX Creative Console support for Omarchy.
#
# Two independent things get installed:
#
#   1. the daemon (`mxconsole`) and its CLI (`mxcc`) under ~/.local, plus a
#      systemd user unit that runs it with the graphical session;
#   2. the Omarchy shell plugin (`hugorc.mxconsole`) that puts the state and the
#      profile switcher in the bar.
#
# The udev rule is the only step that needs root, because it changes access to
# /dev/hidraw*. Everything else stays in the user's home.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_ID="hugorc.mxconsole"
PLUGIN_DIR="$HOME/.config/omarchy/plugins/$PLUGIN_ID"
LIB_DIR="$HOME/.local/lib/mxconsole"
BIN_DIR="$HOME/.local/bin"
CONFIG_DIR="$HOME/.config/mxconsole/profiles"
ICONS_DIR="$HOME/.config/mxconsole/icons"

say() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33mwarning:\033[0m %s\n' "$*" >&2; }

# ------------------------------------------------------------------ checks

missing=()
command -v python3 >/dev/null || missing+=("python3")
command -v magick >/dev/null || command -v convert >/dev/null || missing+=("imagemagick")
command -v wtype >/dev/null || missing+=("wtype")
if ((${#missing[@]})); then
  warn "missing: ${missing[*]}"
  echo "   install with: omarchy pkg add ${missing[*]}"
  echo "   (wtype is what sends the key chords; without it bindings cannot fire)"
fi

if ! command -v omarchy-shell >/dev/null; then
  warn "omarchy-shell not found; is this an Omarchy machine?"
fi

# ------------------------------------------------------------------- daemon

say "installing the daemon into $LIB_DIR"
mkdir -p "$LIB_DIR" "$BIN_DIR" "$CONFIG_DIR" "$ICONS_DIR"
rm -rf "$LIB_DIR/mxconsole" "$LIB_DIR/profiles"
# Copy the package without bytecode caches: they are interpreter-version
# specific and stale ones in an install are pure confusion.
(cd "$REPO/daemon" && tar --exclude='__pycache__' --exclude='*.pyc' -cf - mxconsole) \
  | (cd "$LIB_DIR" && tar -xf -)

# Refresh the built-in profiles but never touch the user's own (they live in
# ~/.config/mxconsole/profiles).
mkdir -p "$LIB_DIR/profiles"
for profile in "$REPO"/profiles/*.json; do
  cp "$profile" "$LIB_DIR/profiles/$(basename "$profile")"
done

# The entry points import from the copy under ~/.local/lib; they add that
# parent to sys.path themselves, so no PYTHONPATH is needed.
install -m 0755 "$REPO/daemon/bin/mxconsole-daemon" "$BIN_DIR/mxconsole-daemon"
install -m 0755 "$REPO/daemon/bin/mxcc" "$BIN_DIR/mxcc"

say "installing the systemd user unit"
mkdir -p "$HOME/.config/systemd/user"
install -m 0644 "$REPO/systemd/mxconsole.service" "$HOME/.config/systemd/user/mxconsole.service"
systemctl --user daemon-reload

# ------------------------------------------------------------------- plugin

say "installing the shell plugin into $PLUGIN_DIR"
mkdir -p "$PLUGIN_DIR"
install -m 0644 "$REPO/manifest.json" "$PLUGIN_DIR/manifest.json"
install -m 0644 "$REPO/BarWidget.qml" "$PLUGIN_DIR/BarWidget.qml"
if [[ -f "$REPO/ActionsRing.qml" ]]; then
  install -m 0644 "$REPO/ActionsRing.qml" "$PLUGIN_DIR/ActionsRing.qml"
fi
if [[ -d "$REPO/i18n" ]]; then
  mkdir -p "$PLUGIN_DIR/i18n"
  cp -r "$REPO/i18n/." "$PLUGIN_DIR/i18n/" 2>/dev/null || true
fi

if ! omarchy-plugin-validate "$PLUGIN_DIR"; then
  warn "the plugin did not validate; the shell will refuse to load it"
fi

# ------------------------------------------------------------------ theme hook

if [[ -f "$REPO/hooks/theme-set-mxconsole" ]]; then
  say "installing Omarchy theme-set hook"
  HOOK_DIR="$HOME/.config/omarchy/hooks/theme-set.d"
  mkdir -p "$HOOK_DIR"
  install -m 0755 "$REPO/hooks/theme-set-mxconsole" "$HOOK_DIR/mxconsole"
fi

# --------------------------------------------------------------------- udev

# Root is only needed for the device-access rule. `--no-udev` lets the rest be
# installed and tested on a machine where the rule is managed elsewhere.
if [[ "${1:-}" == "--no-udev" ]]; then
  warn "skipping the udev rule (--no-udev); device access will stay root-only"
else
  say "installing the udev rule (needs your password)"
  RULE_SRC="$REPO/udev/70-mxcreativeconsole.rules"
  RULE_DST="/etc/udev/rules.d/70-mxcreativeconsole.rules"
  if [[ -f "$RULE_DST" ]] && cmp -s "$RULE_SRC" "$RULE_DST"; then
    say "udev rule already installed"
  else
    pkexec install -m 0644 "$RULE_SRC" "$RULE_DST"
    pkexec udevadm control --reload-rules
    pkexec udevadm trigger --subsystem-match=hidraw --subsystem-match=input
    say "udev rule installed; replug the console if it was already attached"
  fi
fi

# ------------------------------------------------------------------- finish

say "starting the daemon"
systemctl --user enable --now mxconsole.service || warn "could not start mxconsole.service"

cat <<EOF

Done.

  mxcc status              see what the daemon sees
  mxcc profiles            list profiles
  mxcc set rapidraw        pin a profile by hand
  mxcc set auto            let the focused window choose again
  mxcc check <dir>         validate a profile directory

Put your own profiles in:
  $CONFIG_DIR

Then enable the bar widget:
  omarchy plugin enable $PLUGIN_ID --section right

If the keys stay blank, it is almost always one thing: the daemon needs write
access to the keypad's hidraw node. Check with:
  journalctl --user -u mxconsole -n 40 --no-pager
EOF
