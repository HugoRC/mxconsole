# mxconsole — MX Creative Console for Omarchy

Use the Logitech **MX Creative Console** on Omarchy. Its nine LCD keys and its
dial follow the application in focus, so RapidRAW, digiKam and GIMP each get
their own undo, crop and zoom controls — and the keys say what they do,
because the labels are drawn on the keys themselves.

Two pieces, deliberately separate:

* **`mxconsole`** — a user daemon that owns the hardware (HID reports, LCD
  images, dial events) and injects the matching shortcuts.
* **`hugo.mxconsole`** — a Quattro shell plugin that puts the connection state
  and a profile switcher in the Omarchy bar.

The plugin never touches the device; it reads the daemon's status file. The
daemon never draws the bar; it writes a status file. Either half can restart
without taking the other down.

## Why not the existing drivers?

The upstream work at [logilinux](https://github.com/logilinux) is a hackathon
C++ library with a pybind11 SDK. It is a good specification — this project
ports its **report protocol and LCD packet framing byte for byte**, and
`tests/test_reference.py` compiles a transcription of its packet generator and
fails the build if the two ever disagree.

What it does not do is survive contact with a desktop. It needs `cmake`, a
privileged daemon, and it predates Omarchy's Quattro shell. This project is
pure Python (standard library only), installs as a user service, and speaks the
shell's own plugin contract.

## Install

```bash
./install.sh                      # daemon, CLI, user service, shell plugin
sudo ./enable-device-access.sh    # the one step that needs root
systemctl --user restart mxconsole
omarchy plugin enable hugo.mxconsole --section right
```

`install.sh` installed the daemon under `~/.local`, the systemd user unit, and
the plugin under `~/.config/omarchy/plugins/`. Pass `--no-udev` to skip the
privileged step.

`enable-device-access.sh` writes the udev rule that lets your logged-in user
open the keypad's `hidraw` node — needed because reads carry the button
reports and writes upload the LCD images. It uses `uaccess`, so access follows
the seat and is revoked on logout rather than being world-writable.

Requirements: `python3`, `imagemagick`, `wtype`.

```bash
omarchy pkg add python imagemagick wtype
```

## Using it

```bash
mxcc status          # what the daemon sees
mxcc profiles        # list profiles, * marks the active one
mxcc set rapidraw    # pin a profile by hand
mxcc set auto        # go back to following the focused window
mxcc reload          # re-read profile files after editing them
mxcc repaint         # reconnect the device and redraw every key
mxcc identify        # flash each key in turn, to check the mapping
mxcc inputs          # list input devices, to find the dialpad
mxcc check DIR       # validate a profile directory
```

## Profiles

A profile says which physical control runs which action, in one application.
The daemon picks the profile whose `match` block fits the focused window.

```json
{
  "id": "rapidraw",
  "name": "RapidRAW",
  "match": { "class": ["rapidraw", "com.rapidraw.rapidraw"] },
  "keys": {
    "1": { "label": "Undo", "shortcut": "ctrl+z" },
    "2": { "label": "Redo", "shortcut": "ctrl+y" }
  },
  "dial": {
    "cw":  { "shortcut": "ctrl+equal" },
    "ccw": { "shortcut": "ctrl+minus" },
    "press": { "shortcut": "space" }
  },
  "p1": { "label": "Presets", "shortcut": "p" },
  "p2": { "label": "Masks", "shortcut": "m" }
}
```

* `keys` are `"1"`–`"9"`, the numbers printed on the device.
* A binding has exactly one of `shortcut`, `command` or `text`.
* `command` is an argv array — never a shell string.
* `match.class` matches a whole dot-separated segment, so `"rapidraw"` hits
  both `rapidraw` and `com.rapidraw.rapidraw` but not `rapidrawplus`.
* `match.title` outranks `match.class`; a profile with no `match` at all is the
  catch-all.

### The dialpad half

The console is two devices, and they connect differently. The **keypad** is
USB-C. The **dialpad is wireless** — Bluetooth LE or a Logi Bolt receiver, on
two AAA batteries. It has no USB socket, which is why `mxcc status` says "not
connected" until you pair it.

Pair it with the Easy-Switch button on its back (hold three seconds), or plug
in a Bolt receiver, then check what the kernel called it:

```bash
mxcc inputs
```

A profile can bind all of it:

```json
{
  "dial": {
    "step": 12,
    "cw": { "shortcut": "ctrl+equal" },
    "ccw": { "shortcut": "ctrl+minus" },
    "press": { "shortcut": "space" }
  },
  "wheel": { "cw": { "shortcut": "right" }, "ccw": { "shortcut": "left" } },
  "buttons": {
    "top_left":     { "label": "Info",  "shortcut": "i" },
    "top_right":    { "label": "Masks", "shortcut": "m" },
    "bottom_left":  { "label": "Undo",  "shortcut": "ctrl+z" },
    "bottom_right": { "label": "Redo",  "shortcut": "ctrl+y" }
  }
}
```

`dial` is the big knob. `wheel` is the small roller — a **separate** control, so
it can do something else. `buttons` are the four round ones, named by their
position on the device. Any control you leave out simply does nothing.

### `step`, and why the dial needs it

The two rotary controls are physically different, and the defaults reflect it:

| Control | Feel | Steps per turn | Default `step` |
|---|---|---|---|
| Dial | smooth, no clicks | ~400 | **12** |
| Roller | detented, clicks | ~24 | **1** |

The dial is a smooth encoder: a single turn emits *hundreds* of steps, and one
step is roughly one degree. Firing one action per step made volume and zoom
jump straight to their limits, so `step` says how many device steps make one
action. Set `"step": 1` for maximum sensitivity, or raise it for a slower dial:

```json
"dial": { "step": 24, "cw": { "command": ["omarchy-audio-output-volume", "raise"] } }
```

The roller is clicky, so one click is already one deliberate action and its
default is 1. It takes a `step` too, if you want it coarser.

The device reports each movement **twice** — a coarse axis and 120 hi-res units
for the same step — so the daemon acts on the hi-res axis and ignores the
coarse echo once it knows the control reports both. Handling both fired every
single step twice.

### After the machine sleeps

Suspending or hibernating powers the USB bus down, so the keypad comes back as
a **new device** with a blank framebuffer and no memory of the diversion
reports that make the P buttons reach us. The daemon notices on its own and
puts the console back, so nothing needs pressing to wake it.

It cannot learn this from the device: a hidraw node whose USB device
re-enumerated elsewhere does not necessarily become readable, so a daemon
reading it would wait forever on a dead descriptor. Two clocks answer instead —
`CLOCK_BOOTTIME` keeps counting while the machine is asleep and
`CLOCK_MONOTONIC` does not, so the difference between how far each has moved is
exactly the sleep. The wall clock is deliberately not used, because NTP steps
it too and a clock correction is not a resume.

If the keys ever do come back dark, this forces the same recovery by hand:

```bash
mxcc repaint
```

### Switching workspaces on Omarchy

Compositor actions have to be **commands**, not shortcuts: synthetic key events
reach applications but do not trigger Hyprland's own global binds, so a
`"shortcut": "super+tab"` would do nothing. Omarchy Quattro also wraps
`hyprctl dispatch` in a Lua layer, so Hyprland's usual raw syntax fails:

```bash
# Wrong on Quattro — it is parsed as Lua and errors out:
hyprctl dispatch workspace 4

# Right — the dispatcher object the Lua config itself uses:
hyprctl dispatch 'hl.dsp.focus({ workspace = "m+1" })'
```

Which is what the bundled desktop profile does for the roller:

```json
"wheel": {
  "cw":  { "label": "Next desktop", "command": ["hyprctl", "dispatch", "hl.dsp.focus({ workspace = \"m+1\" })"] },
  "ccw": { "label": "Prev desktop", "command": ["hyprctl", "dispatch", "hl.dsp.focus({ workspace = \"m-1\" })"] }
}
```

The four buttons are mouse side buttons underneath (`BTN_SIDE`, `BTN_EXTRA`,
`BTN_FORWARD`, `BTN_BACK`), and the axes are the standard `REL_HWHEEL` /
`REL_WHEEL` families — both pinned against `linux/input-event-codes.h` by
`KernelHeaderTests`, because a mislabelled axis fails silently.

Yours go in `~/.config/mxconsole/profiles/` and override packaged ones by id.
`mxcc reload` picks up edits without a restart.

Shipped: `default` (Desktop & Media), `rapidraw`, `digikam`, `gimp`,
`rawtherapee`.

Every shortcut above matches the app's own documented default — RapidRAW's
`B` for before/after, digiKam's `Ctrl+Shift+A` for fit, RawTherapee's `Alt+f`
for zoom-to-fit and `Shift+F4` for the next image — so the profiles work on a
fresh install without rebinding anything.

`default` is the catch-all, so it applies wherever no app profile matches: it
drives media transport and volume through Omarchy's own commands
(`omarchy-shell media previous`, `omarchy-audio-output-volume raise`) rather
than a private player client, so it follows whatever is playing, and launches
the terminal, browser and file manager from the other keys.

## How it works

```
keypad 046d:c354 ──hidraw──┐
   buttons: 13 ff 02 00 .. │ codes 1-9, zero-terminated
   paging:  11 ff 0b 00 .. │ 0xa1 / 0xa2
   LCD:     14 ff 02 2b .. │ 4095-byte packets, JPEG per tile

dialpad 046d:bc00 ─evdev──┤ REL_HWHEEL / REL_HWHEEL_HI_RES
                          ▼
                    mxconsole daemon
                    ├─ Hyprland socket2 → focused class/title → profile
                    ├─ render face (ImageMagick) → upload to LCD
                    ├─ binding → wtype / exec
                    └─ status file + control socket
                          ▼
                    hugo.mxconsole (bar widget)
```

The daemon is one `select` loop over the device fds, the compositor's event
socket and its own control socket — no polling on one source while another has
data. The keypad's P1/P2 page buttons need a diversion report at startup, and
the decoder understands that the grid arrives as a *set* of held keys rather
than as press/release deltas.

## Layout

```
manifest.json          Quattro plugin manifest
BarWidget.qml          bar icon + profile panel
i18n/                  plugin strings (en, es)
daemon/mxconsole/      protocol, profiles, actions, render, device, daemon, cli
daemon/bin/            mxconsole-daemon, mxcc
profiles/              shipped profiles
systemd/               user unit
udev/                  access rule
tools/                 watch-keypad.py, a standalone report decoder
tests/                 suite, including the C++ parity check
```

## Tests

```bash
./tests/run
```

75 tests across five layers:

| File | What it pins down |
|---|---|
| `test_mxconsole.py` | report decoding, chord parsing, profile matching, geometry |
| `test_reference.py` | packet bytes **identical** to the upstream C++ driver, every key |
| `test_endtoend.py` | a raw HID report runs the binding the active profile assigns |
| `test_integration.py` | the daemon follows a Hyprland focus event and republishes |
| `KernelHeaderTests` | evdev axes and button codes read out of `linux/input-event-codes.h` |

`test_reference.py` compiles `tests/reference/mxcxx-reference.cpp` — a
transcription of logilinux's `generateImagePackets()` — and compares packet
count, headers and payload hash. That is what makes the Python port safe to
maintain: it fails the moment the two disagree.

## Troubleshooting

| Symptom | Cause |
|---|---|
| `permission denied` on hidraw | udev rule not applied; replug, or `sudo udevadm trigger` |
| Keys show nothing | daemon not running: `journalctl --user -u mxconsole -n 40` |
| Presses do nothing | `wtype` missing, or the app is not focused |
| Wrong profile | `mxcc status` shows the detected window class |

### Watching what the keys actually do

The daemon logs every report it reads and every binding it runs, so the
question "did my press arrive?" has an answer without guessing. It is DEBUG
level, so switch it on for the session:

```bash
systemctl --user edit mxconsole      # add -v to ExecStart
systemctl --user restart mxconsole
journalctl --user -u mxconsole -f
```

```
DEBUG keypad report: 13 ff 02 00 c2 01 01 00
DEBUG key #1 -> Previous (ran)
```

The first line is the raw HID report; the second says which profile resolved
it and that the action ran. Remove the override to go quiet again:

```bash
systemctl --user revert mxconsole
```

`tools/watch-keypad.py` decodes the same stream standalone, for when the
daemon is not the thing you want to debug. It reads the device itself, so stop
the daemon first if you want an unambiguous answer.

### Cost per key press

A press repaints **one key**, not the whole face. That matters: redrawing all
nine keys took ~205ms and eleven ImageMagick processes *before* the binding
ran, so a burst of presses left the daemon behind. One tile is ~1.4KB and,
after the first press of that key, comes straight from cache. `PressCostTests`
in `tests/test_endtoend.py` fails if the expensive path ever returns.

## Licence

MIT. Protocol knowledge derived from
[logilinux](https://github.com/logilinux/logilinux) (MIT).
