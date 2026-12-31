# MX Creative Console for Omarchy (`hugorc.mxconsole`)

> 🇬🇧 English · 🇪🇸 [Documentación en Español](docs/README.es.md)

![MX Creative Console for Omarchy](preview.png)

Native Linux & [Omarchy](https://omarchy.org) support for the **Logitech MX Creative Console** — both the USB-C **Keypad** (9 LCD keys + P1/P2) and the wireless **Dialpad** (smooth dial, clicky roller, and 4 round buttons).

Built to match **Logi Options+** on Linux and go beyond it with Omarchy-native features: live theme syncing, live LCD telemetry widgets, nested **Actions Ring 2.0**, **Hold-and-Turn** dial clutch, **19 ready-to-use profiles** (including **9 smart browser-tab profiles**), a full **visual Studio editor** right inside the Omarchy bar, and **automatic English & Spanish localization**.

Pure Python (standard library only) user daemon + native Quickshell QML bar plugin. No privileged daemon, no Electron bloat, no C++ build toolchain required.

---

## Features

### Hardware & Input Engine
* **Full Keypad + Dialpad support**: USB-C Keypad (`046d:c354`, `hidraw` LCD JPEG uploads + button/P1/P2 reports) and wireless Bluetooth LE / Logi Bolt Dialpad (`evdev` with exclusive `EVIOCGRAB` so raw scroll events never double-fire).
* **Pure-Python `/dev/uinput` VirtualKeyboard & VirtualWheel**:
  * Emits real Linux evdev keycodes matching your active Hyprland keyboard layout (`es` and `us` auto-detected), fixing WebKitGTK/Tauri apps (such as RapidRAW) where `wtype` mis-maps keycodes.
  * Emits smooth hi-res scroll wheel events and automatically repositions the pointer away from browser sidebars when scrolling web pages.
* **HID++ 4.5 LCD Brightness & Auto-Dim**: hardware brightness slider (`0–100%`) with automatic dimming on session lock and instant wake.
* **Dialpad BLE Battery Readout**: displays live battery percentage in the bar panel and CLI.
* **Velocity Dial Acceleration (`accel`)**: slow turns give pixel-precise control; fast turns accelerate smoothly through long timelines or pages.
* **Automatic Suspend/Resume Recovery**: detects sleep via `CLOCK_BOOTTIME` vs `CLOCK_MONOTONIC` and automatically re-initializes the Keypad USB interface and repaints all 9 LCD keys on wake.

### Logi Options+ Parity & Omarchy Exclusives
* **Automatic Window & Smart Browser-Tab Switching**: follows Hyprland's `activewindow`, `activewindowv2`, and `windowtitlev2` IPC events so switching apps — or even switching tabs / navigating inside SPAs like X, Gemini, YouTube, or WordPress — updates your console instantaneously.
* **Actions Ring 2.0 (`ring` + nested sub-menus)**: native Quickshell radial overlay spawned at the cursor, supporting nested sub-rings and controllable with mouse, keyboard, or **one-handed via the Dialpad**.
* **Hold-and-Turn Dial Clutch (`hold_dial`)**: hold a Dialpad button while turning the dial to temporarily switch to another dial layer (e.g., Zoom) and snap right back to Scroll when released.
* **Multi-Toggle Keys (`cycle`)**: cycle 2–8 sequential states on a single LCD key with live per-state labels, icons, colors, and progress dots.
* **Live LCD Telemetry Widgets (`widget`)**: dynamic gauges and readouts drawn directly on `118×118` LCD tiles:
  * `dial_mode` (active dial mode indicator)
  * `volume` (live PipeWire volume bar & mute state)
  * `brightness` (live LCD brightness gauge)
  * `pomodoro` (interactive 25:00 focus countdown)
  * `system` (live CPU & RAM monitor from `/proc`, zero subprocesses)
  * `clock` (live time & localized date)
  * `superwhisper` (live voice dictation status & trigger)
* **Omarchy Live Theme & Auto App Icons**:
  * Automatically reads `~/.local/state/omarchy/current/theme/colors.toml` and repaints the physical LCD whenever you switch Omarchy themes (via a `theme-set.d` hook).
  * Supports `app:<name>` full-color desktop icon extraction from `/usr/share/icons` and `.desktop` files, plus custom PNG/SVG icons in `~/.config/mxconsole/icons/`.
* **Smart Actions (`macro`)**, **Long-Press (`long_press`)**, **Multi-Page (`pages`, up to 15 pages)**, and **Nested Folders (`folders`)**.
* **Visual Studio Editor in the Omarchy Bar (`BarWidget.qml`)**:
  * Live 3×3 Keypad mirror (click to trigger, right-click to edit), 2-click key swap (`Swap`), `+ Page` / `- Page` / `+ Folder`.
  * Guided **Action Picker Catalog** and interactive **Keystroke Recorder** (`Record`).
  * Full inline editing for Keys, Dialpad buttons, Dial modes, Roller, and Actions Ring slices.
  * 1-click **Profile Pack Backups** (`.tar.gz` export/import of profiles + custom icons).
* **Live English & Spanish Localization (`auto` / `en` / `es`)**:
  * Both the Omarchy bar plugin (`i18n/en.json`, `i18n/es.json`) and the physical Keypad LCD + daemon automatically follow Omarchy's display language (*Setup → Region → Language*) live without restarting.
  * Override anytime with `mxcc lang en`, `mxcc lang es`, or `mxcc lang auto`.

---

## Shipped Profiles (20 Included)

### Desktop & Native Apps (11)
| Profile ID | Application | Highlights |
|---|---|---|
| `default` | **Desktop** *(catch-all)* | 4 pages (Media & Apps, Windows, Captures, Live Widgets & Voice), nested `Creative Apps` folder with real app icons, 5 dial modes (Scroll, Volume, Workspaces, Tabs, Brightness), nested Actions Ring |
| `rapidraw` | **RapidRAW** | 2 pages (Editing, Sliders & View), Speed Edit + slider navigation, Zoom/Slider/Volume dial modes |
| `greycard` | **Greycard** | 3 pages (Editing, Culling/Stars, Background Music), Crop, Masks/Radial, Effects/Film, Before/After, Zoom/Brush/Photos/Volume dial modes |
| `digikam` | **digiKam** | 2 pages (Star culling & flags, Develop & tools), 4 dial modes |
| `darktable` | **Darktable / Ansel** | 3 pages (Lighttable, Darkroom, Mask & View), 5 dial modes |
| `rawtherapee` | **RawTherapee / ART** | 2 pages (Develop, Panels & View), 4 dial modes |
| `gimp` | **GIMP** | 2 pages (Tools, Layers & Canvas), Brush size / Zoom / Opacity dial modes |
| `kdenlive` | **Kdenlive** | 2 pages (Timeline editing, Playback & Render), Frame / Timeline / Volume dial modes |
| `omaview` | **Omaview** | Photo viewer navigation, Fit / 100% / Rotate / Fullscreen, Photo / Zoom dial modes |
| `obsidian` | **Obsidian** | 2 pages (Notes + `Zoom Fit` / Canvas `Fit Canvas`, Zoom & Canvas), Hold-and-Turn Zoom, Scroll / Zoom / Volume dial modes |
| `firefox` | **Browser** *(Firefox / Zen / Chromium / Chrome / Brave)* | 2 pages (Navigation, Tabs & Zoom), sidebar-safe smooth Scroll + Hold-and-Turn Zoom |

### Smart Browser-Tab Sub-Profiles (9)
Automatically activate inside any supported browser based on the active tab title (and never hijack non-browser apps):

| Profile ID | Websites Matched | Highlights |
|---|---|---|
| `x-social` | **X (Twitter)** | 2 pages (Feed & Threads, Video & Nav): one-handed Dialpad flow to step posts (`j`/`k`), **Open Post (`Enter`)** to read comments, smooth Scroll, **Back (`Alt+←`)**, **Open Media (`o`)**, MPRIS **Play/Pause** without scrolling, **Mute Tab (`Ctrl+M`)** |
| `gemini-ai` | **Google Gemini, ChatGPT, Claude, Perplexity** | New Chat, Search, live **Superwhisper Dictate** widget + Dialpad button, OCR Capture, Paste+Send macro, Summarize / Improve prompt keys |
| `wordpress-web` | **WordPress (`wp-admin` / Gutenberg)** | Save, Command Palette (`Ctrl+K`), Duplicate/Delete Block, Settings panel, Code/Visual toggle, live Dictate widget |
| `google-photos` | **Google Photos, Lightroom Web, Flickr** | Prev/Next photo, Edit (`e`), Favorite (`f`), EXIF Info (`i`), Zoom, Download |
| `github-web` | **GitHub / GitLab** | Command Palette (`Ctrl+K`), Search (`/`), Go to File (`t`), `g→c/i/p/a/n` navigation macros, Blame (`b`) |
| `gmail-web` | **Gmail / Proton Mail** | Compose (`c`), Reply (`r`), Reply All (`a`), Archive (`e`), Delete, Star (`s`), Unread, Dictate, roller thread navigation (`j`/`k`) |
| `music-web` | **YouTube Music, Spotify Web, SoundCloud** | Live MPRIS Play/Pause, live Volume widget, Audio Output switch, Search, Shuffle, Repeat, Queue |
| `youtube` | **YouTube** | Play/Pause (`k`), -10s/+10s (`j`/`l`), Theater (`t`), Fullscreen (`f`), Captions (`c`), Speed -/+, Seek / Volume dial modes |
| `webapp-design` | **Figma, Photopea, Excalidraw, Canva** | Undo/Redo, Tools, Zoom Fit / 100%, Hold-and-Turn Zoom, 4 dial modes |

---

## Requirements

* **Omarchy Linux** (Hyprland + Quickshell)
* `python3`, `imagemagick`, `wtype` (optional fallback; `/dev/uinput` is used primarily)

```bash
omarchy pkg add python imagemagick wtype
```

---

## Installation

### 1. Clone and install daemon + shell plugin

```bash
git clone https://github.com/HugoRC/mxconsole.git
cd mxconsole
./install.sh
```

`install.sh` installs:
* The user daemon & `mxcc` CLI into `~/.local/lib/mxconsole` and `~/.local/bin/`
* The systemd user service `~/.config/systemd/user/mxconsole.service`
* The Omarchy shell plugin into `~/.config/omarchy/plugins/hugorc.mxconsole/`
* The live theme hook into `~/.config/omarchy/hooks/theme-set.d/mxconsole`

Pass `--no-udev` to skip the privileged udev step during upgrades.

### 2. Grant device access (one-time root step)

```bash
sudo ./enable-device-access.sh
```

This installs a `uaccess` udev rule granting your logged-in desktop seat read/write access to the Keypad's `hidraw` node, the Dialpad's `event` node, and `/dev/uinput` (never world-writable; revoked on logout). Replug the Keypad or reconnect the Dialpad once after running this.

### 3. Start the daemon & enable the Omarchy bar widget

```bash
systemctl --user restart mxconsole
omarchy plugin enable hugorc.mxconsole --section right
```

> **Note on `omarchy plugin add`**: You can also fetch the QML plugin directly via `omarchy plugin add <git-url> --enable`, then run `./install.sh` and `sudo ./enable-device-access.sh` from the plugin folder to install the companion hardware daemon and udev rule.

### 4. Pair the wireless Dialpad

The Keypad connects over USB-C; the **Dialpad is wireless** (Bluetooth LE or Logi Bolt receiver, 2× AAA batteries). Hold the Easy-Switch button on the back of the Dialpad for 3 seconds, pair it in Omarchy's Bluetooth menu, and verify:

```bash
mxcc inputs
mxcc status
```

---

## CLI Reference (`mxcc`)

```bash
mxcc status              # connection, active profile, page, dial mode, brightness, battery, language
mxcc profiles            # list all profiles with page/dial-mode counts
mxcc set <id|auto>       # pin a profile manually, or return to automatic window following
mxcc lang [auto|en|es]   # show or switch LCD & daemon language live
mxcc page <next|prev|N>  # switch Keypad LCD page
mxcc add-page            # append a new 9-key page to the active profile
mxcc remove-page         # remove a page from the active profile
mxcc swap-keys <A> <B>   # swap two keys (0..8) on the active page/folder
mxcc folder <id|back>    # open a nested keypad folder or go back
mxcc dial <next|prev|id> # switch active dial mode
mxcc brightness <0..100> # set Keypad LCD brightness (also: up, down, cycle)
mxcc ring toggle         # open/close the radial Actions Ring 2.0 at the cursor
mxcc step dial <N>       # tune dial sensitivity and persist to your user profile
mxcc accel <on|off>      # toggle velocity-based dial acceleration
mxcc export [path]       # export a timestamped .tar.gz Profile Pack (profiles + custom icons)
mxcc import <pack.tar.gz># restore/install a Profile Pack
mxcc create-profile      # scaffold a starter profile for the currently focused window
mxcc reset-profile <id>  # discard user overrides and restore the bundled default
mxcc reload              # reload profile JSONs, theme colors, and language without restarting
mxcc repaint             # reconnect hardware and redraw the entire LCD
mxcc identify            # flash each key 1–9 in sequence to verify hardware mapping
mxcc inputs              # list kernel input devices to verify Dialpad detection
mxcc check <dir>         # validate every profile JSON in a directory
```

---

## Customizing Profiles

You can edit any profile visually from the **MX Console** bar panel (click **Edit** or right-click any key/button/dial/slice), or place custom JSON files in `~/.config/mxconsole/profiles/` (which override bundled profiles by `id`). Run `mxcc reload` to apply manual edits live.

```json
{
  "id": "my-app",
  "name": "My App",
  "match": {
    "class": ["myapp"],
    "title": ["Optional Tab Title"]
  },
  "pages": [
    {
      "name": "Main",
      "keys": {
        "1": { "label": "Undo", "icon": "undo", "shortcut": "ctrl+z" },
        "2": { "label": "App", "image": "app:firefox", "command": ["omarchy-launch-browser"] },
        "3": { "label": "Vol", "widget": "volume", "color": "green" },
        "4": {
          "label": "Save & Go",
          "icon": "macro",
          "macro": [{ "shortcut": "ctrl+s" }, { "sleep_ms": 80 }, { "action": "page:next" }]
        }
      }
    }
  ],
  "dial_modes": [
    {
      "id": "scroll",
      "name": "Scroll",
      "step": 2,
      "accel": true,
      "cw": { "label": "Down", "action": "scroll:page_down" },
      "ccw": { "label": "Up", "action": "scroll:page_up" },
      "press": { "label": "Enter", "shortcut": "enter" }
    }
  ],
  "buttons": {
    "top_left": {
      "label": "Dial Mode",
      "action": "dial:next",
      "long_press": { "label": "Ring", "action": "ring:toggle" },
      "hold_dial": {
        "label": "Zoom",
        "step": 10,
        "cw": { "shortcut": "ctrl+plus" },
        "ccw": { "shortcut": "ctrl+minus" }
      }
    }
  }
}
```

### Matching Precedence
1. `match.class` + `match.title` (score 4 — smart browser-tab sub-profiles)
2. `match.title` only (score 3)
3. `match.class` only (score 2 — matches whole dot-separated segments, e.g. `"digikam"` matches `org.kde.digikam`)
4. Empty `match` (score 1 — `default` catch-all)

---

## Architecture

```text
Keypad 046d:c354 ──hidraw──┐  buttons, P1/P2, HID++ 0x8040 brightness, 434×434 JPEG LCD
Dialpad BLE/Bolt ──evdev───┤  EVIOCGRAB: smooth dial (hi-res), detented roller, 4 buttons, battery
                           ▼
                   mxconsole-daemon (single select() loop, pure Python stdlib)
                   ├─ Hyprland socket2 (activewindow + activewindowv2 + windowtitlev2)
                   ├─ Omarchy theme (colors.toml) & display language (~/.config/omarchy/language)
                   ├─ ImageMagick 434×434 renderer + live LCD widgets + app:<name> icons
                   ├─ /dev/uinput VirtualKeyboard (es/us) & VirtualWheel + command/macro runner
                   └─ status JSON + unix control socket
                           ▼
                   hugorc.mxconsole (Quickshell BarWidget.qml + ActionsRing.qml + i18n/{en,es}.json)
```

---

## Uninstall / Removal

```bash
omarchy plugin disable hugorc.mxconsole
omarchy plugin remove hugorc.mxconsole --yes
systemctl --user disable --now mxconsole.service
rm -rf ~/.local/lib/mxconsole ~/.local/bin/mxconsole-daemon ~/.local/bin/mxcc \
       ~/.config/systemd/user/mxconsole.service \
       ~/.config/omarchy/hooks/theme-set.d/mxconsole \
       ~/.config/omarchy/plugins/hugorc.mxconsole
sudo rm -f /etc/udev/rules.d/70-mxconsole.rules
systemctl --user daemon-reload
```

*(Your personal profiles and backups under `~/.config/mxconsole/` are preserved unless you delete that folder manually.)*

---

## Testing & Verification

```bash
./tests/run                                           # 120+ unit, end-to-end, integration & C++ protocol parity tests
omarchy plugin validate ~/.config/omarchy/plugins/hugorc.mxconsole
omarchy agent look plugin ~/.config/omarchy/plugins/hugorc.mxconsole
journalctl --user -u mxconsole -n 40 --no-pager
```

## License

[MIT](LICENSE)
