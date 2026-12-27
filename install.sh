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

# ------------------------------------------------------------------ helpers

die() { printf '\033[1;31merror:\033[0m %s\n' "$*" >&2; exit 1; }

# Verify that a target directory (or its nearest existing ancestor) is a real
# directory owned by the current user and never a symlink.
verify_owned_dir() {
  local target="$1"
  if [[ -L "$target" ]]; then
    die "refusing to install into symlink: $target"
  fi
  if [[ -e "$target" ]]; then
    [[ -d "$target" ]] || die "expected directory, found non-directory: $target"
    [[ -O "$target" ]] || die "refusing to modify directory not owned by $(id -un): $target"
  fi
  local parent
  parent="$(dirname "$target")"
  if [[ -L "$parent" ]]; then
    die "refusing to install under symlinked parent: $parent"
  fi
  if [[ -e "$parent" && ! -O "$parent" ]]; then
    die "refusing to create under directory not owned by $(id -un): $parent"
  fi
}

STAGE_ROOT=""
STAGE_PLUGIN=""
TX_COMMITTED=0
TX_SEP=$'\x1f'
TX_ENTRIES=()

rollback_transaction() {
  local i entry dst bak
  for (( i=${#TX_ENTRIES[@]}-1; i>=0; i-- )); do
    entry="${TX_ENTRIES[$i]:-}"
    [[ -n "$entry" && "$entry" == *"$TX_SEP"* ]] || continue
    dst="${entry%%"$TX_SEP"*}"
    bak="${entry#*"$TX_SEP"}"
    [[ -n "$dst" ]] || continue
    if [[ -n "$bak" ]]; then
      # Only replace $dst if the backup was actually moved aside; if the
      # first mv never happened, leave the original $dst intact.
      if [[ -e "$bak" ]]; then
        rm -rf "$dst" 2>/dev/null || true
        mv "$bak" "$dst" 2>/dev/null || true
      fi
    else
      rm -rf "$dst" 2>/dev/null || true
    fi
  done
  systemctl --user daemon-reload 2>/dev/null || true
}

commit_transaction() {
  TX_COMMITTED=1
  local entry bak
  for entry in "${TX_ENTRIES[@]}"; do
    [[ "$entry" == *"$TX_SEP"* ]] || continue
    bak="${entry#*"$TX_SEP"}"
    if [[ -n "$bak" && -e "$bak" ]]; then
      rm -rf "$bak"
    fi
  done
  TX_ENTRIES=()
}

cleanup_staging() {
  if (( TX_COMMITTED == 0 && ${#TX_ENTRIES[@]} > 0 )); then
    warn "installation interrupted before completion; rolling back previous components"
    rollback_transaction
  fi
  if [[ -n "${STAGE_ROOT:-}" && -d "$STAGE_ROOT" ]]; then
    rm -rf "$STAGE_ROOT"
  fi
  if [[ -n "${STAGE_PLUGIN:-}" && -d "$STAGE_PLUGIN" ]]; then
    rm -rf "$STAGE_PLUGIN"
  fi
}
trap cleanup_staging EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# Atomically move a staged file or directory $src into $dst, recording the
# destination+backup pair in a single array append *before* moving the existing
# component aside so an exit or signal never sees a half-registered entry.
swap_path() {
  local src="$1"
  local dst="$2"
  local parent backup=""
  parent="$(dirname "$dst")"
  verify_owned_dir "$parent"
  if [[ -L "$dst" ]]; then
    die "refusing to overwrite symlink: $dst"
  fi
  if [[ -e "$dst" ]]; then
    [[ -O "$dst" ]] || die "refusing to modify path not owned by $(id -un): $dst"
    backup="$(mktemp -u "$parent/.prev.$(basename "$dst").XXXXXX")"
  fi
  # Single atomic append so set -u can never observe a mismatched pair.
  TX_ENTRIES+=("${dst}${TX_SEP}${backup}")
  if [[ -n "$backup" ]]; then
    mv "$dst" "$backup"
  fi
  if ! mv "$src" "$dst"; then
    die "failed to activate staged path: $dst"
  fi
}

install_tx_file() {
  local mode="$1"
  local src="$2"
  local dst="$3"
  local parent tmp
  parent="$(dirname "$dst")"
  verify_owned_dir "$parent"
  mkdir -p "$parent"
  tmp="$(mktemp "$parent/.stage.$(basename "$dst").XXXXXX")"
  install -m "$mode" "$src" "$tmp"
  swap_path "$tmp" "$dst"
}

# ------------------------------------------------------------------- daemon

say "staging and validating daemon before installing into $LIB_DIR"
verify_owned_dir "$LIB_DIR"
verify_owned_dir "$BIN_DIR"
verify_owned_dir "$CONFIG_DIR"
verify_owned_dir "$ICONS_DIR"
mkdir -p "$LIB_DIR" "$BIN_DIR" "$CONFIG_DIR" "$ICONS_DIR"

STAGE_ROOT="$(mktemp -d "$LIB_DIR/.stage.XXXXXX")"
chmod 0700 "$STAGE_ROOT"

# Copy the package without bytecode caches into staging first.
(cd "$REPO/daemon" && tar --exclude='__pycache__' --exclude='*.pyc' -cf - mxconsole) \
  | (cd "$STAGE_ROOT" && tar -xf -)

mkdir -p "$STAGE_ROOT/profiles"
for profile in "$REPO"/profiles/*.json; do
  cp "$profile" "$STAGE_ROOT/profiles/$(basename "$profile")"
done

# Validate the staged daemon package & profiles before touching the active install.
if ! PYTHONPATH="$STAGE_ROOT" python3 -m mxconsole.cli check "$STAGE_ROOT/profiles" >/dev/null; then
  die "staged profile validation failed; active installation was left untouched"
fi

# ------------------------------------------------------------------- plugin

PLUGINS_ROOT="$HOME/.config/omarchy/plugins"
verify_owned_dir "$PLUGINS_ROOT"
verify_owned_dir "$PLUGIN_DIR"
mkdir -p "$PLUGINS_ROOT"

STAGE_PLUGIN="$(mktemp -d "$PLUGINS_ROOT/.stage-${PLUGIN_ID}.XXXXXX")"
chmod 0700 "$STAGE_PLUGIN"

install -m 0644 "$REPO/manifest.json" "$STAGE_PLUGIN/manifest.json"
install -m 0644 "$REPO/BarWidget.qml" "$STAGE_PLUGIN/BarWidget.qml"
if [[ -f "$REPO/ActionsRing.qml" ]]; then
  install -m 0644 "$REPO/ActionsRing.qml" "$STAGE_PLUGIN/ActionsRing.qml"
fi
if [[ -d "$REPO/i18n" ]]; then
  mkdir -p "$STAGE_PLUGIN/i18n"
  cp -r "$REPO/i18n/." "$STAGE_PLUGIN/i18n/" 2>/dev/null || true
fi

if command -v omarchy-plugin-validate >/dev/null; then
  if ! omarchy-plugin-validate "$STAGE_PLUGIN"; then
    die "staged plugin failed validation; active installation was left untouched"
  fi
else
  warn "omarchy-plugin-validate not found; skipping plugin schema validation"
fi

# Everything staged and validated cleanly — activate all components inside one
# transaction; previous copies are kept until every swap completes cleanly.
say "installing the daemon into $LIB_DIR"
swap_path "$STAGE_ROOT/mxconsole" "$LIB_DIR/mxconsole"
swap_path "$STAGE_ROOT/profiles" "$LIB_DIR/profiles"

# The entry points import from the copy under ~/.local/lib; they add that
# parent to sys.path themselves, so no PYTHONPATH is needed.
install_tx_file 0755 "$REPO/daemon/bin/mxconsole-daemon" "$BIN_DIR/mxconsole-daemon"
install_tx_file 0755 "$REPO/daemon/bin/mxcc" "$BIN_DIR/mxcc"

say "installing the systemd user unit"
verify_owned_dir "$HOME/.config/systemd/user"
mkdir -p "$HOME/.config/systemd/user"
install_tx_file 0644 "$REPO/systemd/mxconsole.service" "$HOME/.config/systemd/user/mxconsole.service"

say "installing the shell plugin into $PLUGIN_DIR"
chmod 0755 "$STAGE_PLUGIN"
swap_path "$STAGE_PLUGIN" "$PLUGIN_DIR"

# ------------------------------------------------------------------ theme hook

if [[ -f "$REPO/hooks/theme-set-mxconsole" ]]; then
  say "installing Omarchy theme-set hook"
  HOOK_DIR="$HOME/.config/omarchy/hooks/theme-set.d"
  verify_owned_dir "$HOOK_DIR"
  mkdir -p "$HOOK_DIR"
  install_tx_file 0755 "$REPO/hooks/theme-set-mxconsole" "$HOOK_DIR/mxconsole"
fi

# Reload systemd user units while rollback backups are still intact; only
# commit and discard .prev backups once every component and reload succeed.
systemctl --user daemon-reload
commit_transaction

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
