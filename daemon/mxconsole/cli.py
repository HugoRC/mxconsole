"""`mxcc` — the command line the plugin and the user both talk to."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import socket
import sys
import time
from typing import Any, Dict, Optional

from .profiles import DIALPAD_BUTTONS, ProfileError, load_profiles

__all__ = ["main"]


def _default_socket() -> str:
    runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    return os.path.join(runtime, "mxconsole.sock")


def _send(request: Dict[str, Any], sock_path: str, timeout: float = 3.0) -> Dict[str, Any]:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(sock_path)
        sock.sendall(json.dumps(request).encode("utf-8"))
        chunks = []
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
    except FileNotFoundError:
        return {"ok": False, "error": "the mxconsole daemon is not running"}
    except (ConnectionRefusedError, socket.timeout):
        return {"ok": False, "error": "the mxconsole daemon is not responding"}
    finally:
        sock.close()
    try:
        return json.loads(b"".join(chunks).decode("utf-8"))
    except ValueError:
        return {"ok": False, "error": "the daemon sent an unreadable reply"}


def _cmd_status(args: argparse.Namespace) -> int:
    reply = _send({"command": "status"}, args.socket)
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    status = reply["status"]
    if args.json:
        print(json.dumps(status, indent=2, ensure_ascii=False))
        return 0

    kp = status["keypad"]
    keypad = (
        f"connected (brightness={kp.get('brightness', '?')}%)"
        if kp["connected"]
        else "not connected"
    )
    dp = status["dialpad"]
    if dp["connected"]:
        bat = f", battery={dp['battery']}%" if dp.get("battery") is not None else ""
        dialpad = f"connected ({dp.get('name') or dp['path']}{bat})"
    else:
        dialpad = "not connected"
    print(f"keypad:    {keypad}")
    print(f"dialpad:   {dialpad}")
    print(f"profile:   {status.get('profileName') or '-'} ({status.get('profile') or '-'})")
    if status.get("folder"):
        print(f"folder:    {status.get('folderName') or status['folder']}")
    elif status.get("pageCount", 1) > 1:
        print(
            f"page:      {status.get('pageIndex', 0) + 1}/{status.get('pageCount', 1)} "
            f"({status.get('pageName') or '-'})"
        )
    if status.get("dialModeName"):
        accel = ", accel" if status.get("dialAccel") else ""
        clutch = f", clutch={status['clutchLabel']}" if status.get("clutchActive") else ""
        print(
            f"dial mode: {status.get('dialModeName')} "
            f"(step={status.get('dialStep', 12)}{accel}{clutch})"
        )
    if status.get("pinned"):
        print("           pinned by hand")
    if status.get("language"):
        lmode = status.get("languageMode") or "auto"
        print(f"language:  {status['language']} ({lmode})")
    window = status.get("window") or {}
    if window.get("class"):
        title = f" — {window['title']}" if window.get("title") else ""
        print(f"window:    {window['class']}{title[:48]}")
    buttons = [b for b in (status.get("buttons") or []) if b.get("label")]
    if buttons:
        print("buttons:   " + ", ".join(f"{b['name']}={b['label']}" for b in buttons))
    return 0


def _cmd_profiles(args: argparse.Namespace) -> int:
    reply = _send({"command": "status"}, args.socket)
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    profiles = reply["status"].get("profiles", [])
    active = reply["status"].get("profile")
    if args.json:
        print(json.dumps(profiles, indent=2, ensure_ascii=False))
        return 0
    for entry in profiles:
        marker = "*" if entry["id"] == active else " "
        suffix = "" if entry.get("builtin") else "  (yours)"
        pages = entry.get("pageCount", 1)
        modes = entry.get("dialModeCount", 0)
        print(f"{marker} {entry['id']:<18} {entry['name']:<22} [{pages}p/{modes}d]{suffix}")
    return 0


def _cmd_set(args: argparse.Namespace) -> int:
    reply = _send({"command": "set-profile", "id": args.id}, args.socket)
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    print(reply.get("profile") or "auto")
    return 0


def _cmd_page(args: argparse.Namespace) -> int:
    target: Any = args.target
    if isinstance(target, str) and target.isdigit():
        target = int(target)
    reply = _send({"command": "set-page", "page": target}, args.socket)
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    print(f"{reply.get('page', 0) + 1}: {reply.get('pageName', '')}")
    return 0


def _cmd_add_page(args: argparse.Namespace) -> int:
    reply = _send({"command": "add-page", "profile": args.profile, "name": args.name}, args.socket, timeout=10.0)
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    print(f"added page {reply.get('page', 0) + 1}")
    return 0


def _cmd_remove_page(args: argparse.Namespace) -> int:
    reply = _send({"command": "remove-page", "profile": args.profile, "page": args.page}, args.socket, timeout=10.0)
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    print("removed page")
    return 0


def _cmd_add_folder(args: argparse.Namespace) -> int:
    reply = _send(
        {"command": "add-folder", "profile": args.profile, "id": args.id, "name": args.name},
        args.socket,
        timeout=10.0,
    )
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    print(reply.get("folder", "ok"))
    return 0


def _cmd_swap_keys(args: argparse.Namespace) -> int:
    payload: Dict[str, Any] = {
        "command": "swap-keys",
        "key_a": args.key_a,
        "key_b": args.key_b,
    }
    if args.profile:
        payload["profile"] = args.profile
    if args.page is not None:
        payload["page"] = args.page
    if args.folder:
        payload["folder"] = args.folder
    reply = _send(payload, args.socket, timeout=10.0)
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    print("swapped")
    return 0


def _cmd_folder(args: argparse.Namespace) -> int:
    reply = _send({"command": "set-folder", "folder": args.id}, args.socket)
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    print(reply.get("folderName") or reply.get("folder") or "back")
    return 0


def _cmd_dial(args: argparse.Namespace) -> int:
    target: Any = args.target
    if isinstance(target, str) and target.isdigit():
        target = int(target)
    reply = _send({"command": "set-dial-mode", "mode": target}, args.socket)
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    print(reply.get("modeName") or reply.get("mode") or "ok")
    return 0


def _cmd_brightness(args: argparse.Namespace) -> int:
    level: Any = args.level
    if isinstance(level, str) and level.isdigit():
        level = int(level)
    reply = _send({"command": "brightness", "level": level}, args.socket)
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    print(f"{reply.get('brightness', 0)}%")
    return 0


def _cmd_lang(args: argparse.Namespace) -> int:
    if not args.language:
        reply = _send({"command": "status"}, args.socket)
        if not reply.get("ok"):
            print(reply.get("error", "failed"), file=sys.stderr)
            return 1
        st = reply["status"]
        print(f"{st.get('language', 'en')} ({st.get('languageMode', 'auto')})")
        return 0
    reply = _send({"command": "set-language", "language": args.language}, args.socket)
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    print(f"{reply.get('language', 'en')} ({reply.get('languageMode', 'auto')})")
    return 0


def _cmd_ring(args: argparse.Namespace) -> int:
    payload: Dict[str, Any] = {"command": "ring", "verb": args.verb}
    if args.index is not None:
        payload["index"] = args.index
    reply = _send(payload, args.socket)
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    print("ok")
    return 0


def _cmd_trigger(args: argparse.Namespace) -> int:
    reply = _send(
        {"command": "trigger", "kind": args.kind, "target": args.target},
        args.socket,
    )
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    print("ok")
    return 0


def _cmd_step(args: argparse.Namespace) -> int:
    reply = _send(
        {"command": "set-step", "control": args.control, "step": args.value},
        args.socket,
    )
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    print(f"{args.control} step = {reply.get('step')}")
    return 0


def _cmd_accel(args: argparse.Namespace) -> int:
    enabled = args.state.lower() in ("1", "true", "on", "yes")
    reply = _send({"command": "set-accel", "accel": enabled}, args.socket)
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    print("accel " + ("on" if reply.get("accel") else "off"))
    return 0


def _attach_binding_fields(payload: Dict[str, Any], btype: str, val: str) -> None:
    if btype == "shortcut" and val:
        payload["shortcut"] = val
    elif btype == "command" and val:
        payload["exec"] = shlex.split(val)
    elif btype == "action" and val:
        payload["action"] = val
    elif btype == "text" and val:
        payload["text"] = val
    elif btype == "widget" and val:
        payload["widget"] = val


def _cmd_set_key(args: argparse.Namespace) -> int:
    payload: Dict[str, Any] = {
        "command": "set-key",
        "key": args.key,
        "label": args.label,
        "icon": args.icon or "",
        "image": args.image or "",
        "color": args.color or "",
    }
    if args.profile:
        payload["profile"] = args.profile
    if args.page is not None:
        payload["page"] = args.page
    if args.folder:
        payload["folder"] = args.folder
    _attach_binding_fields(payload, args.type, args.value)
    reply = _send(payload, args.socket, timeout=10.0)
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    print(reply.get("path", "saved"))
    return 0


def _cmd_set_button(args: argparse.Namespace) -> int:
    payload: Dict[str, Any] = {
        "command": "set-button",
        "name": args.name,
        "label": args.label,
        "icon": args.icon or "",
        "color": args.color or "",
    }
    if args.profile:
        payload["profile"] = args.profile
    _attach_binding_fields(payload, args.type, args.value)
    if args.long_type and args.long_value:
        lp: Dict[str, Any] = {"label": args.long_label or args.long_value}
        if args.long_type == "shortcut":
            lp["shortcut"] = args.long_value
        elif args.long_type == "command":
            lp["command"] = shlex.split(args.long_value)
        elif args.long_type == "action":
            lp["action"] = args.long_value
        payload["long_press"] = lp
    reply = _send(payload, args.socket, timeout=10.0)
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    print(reply.get("path", "saved"))
    return 0


def _cmd_set_wheel(args: argparse.Namespace) -> int:
    payload: Dict[str, Any] = {
        "command": "set-wheel",
        "direction": args.direction,
        "label": args.label,
    }
    if args.profile:
        payload["profile"] = args.profile
    _attach_binding_fields(payload, args.type, args.value)
    reply = _send(payload, args.socket, timeout=10.0)
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    print(reply.get("path", "saved"))
    return 0


def _cmd_set_dial_trigger(args: argparse.Namespace) -> int:
    payload: Dict[str, Any] = {
        "command": "set-dial-trigger",
        "trigger": args.trigger,
        "label": args.label,
    }
    if args.profile:
        payload["profile"] = args.profile
    if args.mode is not None:
        payload["mode"] = args.mode
    _attach_binding_fields(payload, args.type, args.value)
    reply = _send(payload, args.socket, timeout=10.0)
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    print(reply.get("path", "saved"))
    return 0


def _cmd_set_ring_item(args: argparse.Namespace) -> int:
    payload: Dict[str, Any] = {
        "command": "set-ring-item",
        "index": args.index,
        "label": args.label,
        "icon": args.icon or "",
        "color": args.color or "",
        "append": args.append,
        "remove": args.remove,
    }
    if args.profile:
        payload["profile"] = args.profile
    _attach_binding_fields(payload, args.type, args.value)
    reply = _send(payload, args.socket, timeout=10.0)
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    print(reply.get("path", "saved"))
    return 0


def _cmd_export(args: argparse.Namespace) -> int:
    dest = args.path
    if not dest:
        backup_dir = os.path.expanduser("~/.config/mxconsole/backups")
        stamp = time.strftime("%Y%m%d-%H%M%S")
        suffix = f"-{args.profile}" if args.profile else ""
        dest = os.path.join(backup_dir, f"mxconsole{suffix}-{stamp}.tar.gz")
    reply = _send(
        {"command": "export-pack", "path": os.path.expanduser(dest), "profile": args.profile or ""},
        args.socket,
        timeout=15.0,
    )
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    print(reply.get("path", dest))
    return 0


def _cmd_import(args: argparse.Namespace) -> int:
    reply = _send(
        {"command": "import-pack", "path": os.path.expanduser(args.path)},
        args.socket,
        timeout=15.0,
    )
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    profs = ", ".join(reply.get("profiles", []))
    print(f"imported: {profs}")
    return 0


def _cmd_create_profile(args: argparse.Namespace) -> int:
    payload: Dict[str, Any] = {"command": "create-profile"}
    if args.window_class:
        payload["window_class"] = args.window_class
    if args.name:
        payload["name"] = args.name
    reply = _send(payload, args.socket, timeout=10.0)
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    print(f"created {reply.get('profile')} at {reply.get('path')}")
    return 0


def _cmd_reset_profile(args: argparse.Namespace) -> int:
    reply = _send({"command": "reset-profile", "id": args.id}, args.socket, timeout=10.0)
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    print(f"reset {reply.get('profile')}")
    return 0


def _cmd_reload(args: argparse.Namespace) -> int:
    cmd = "reload-theme" if args.theme_only else "reload"
    reply = _send({"command": cmd}, args.socket, timeout=10.0)
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    if args.theme_only:
        print("theme reloaded")
    else:
        print(f"reloaded {reply.get('profiles', 0)} profile(s)")
    return 0


def _cmd_identify(args: argparse.Namespace) -> int:
    reply = _send({"command": "identify"}, args.socket, timeout=5.0)
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    print("keypad identified")
    return 0


def _cmd_repaint(args: argparse.Namespace) -> int:
    reply = _send({"command": "repaint"}, args.socket, timeout=20.0)
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    print(
        "repainted — keypad {0}, dialpad {1}".format(
            "ok" if reply.get("keypad") else "not connected",
            "ok" if reply.get("dialpad") else "not connected",
        )
    )
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    try:
        profiles = load_profiles([args.directory])
    except ProfileError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"{len(profiles)} valid profile(s) in {args.directory}")
    for profile in profiles:
        print(
            f"  {profile.id}: {profile.page_count} page(s), "
            f"{len(profile.folders)} folder(s), "
            f"{len(profile.effective_dial_modes())} dial mode(s), "
            f"{len(profile.ring)} ring item(s)"
        )
    return 0


def _cmd_inputs(args: argparse.Namespace) -> int:
    from .device import find_dialpad, list_inputs

    devices = list_inputs()
    if args.json:
        print(json.dumps(
            [
                {
                    "path": d.path, "name": d.name, "transport": d.transport,
                    "vendor": d.vendor, "product": d.product,
                }
                for d in devices
            ],
            indent=2,
        ))
        return 0

    print(f"{'node':<16} {'transport':<10} {'ids':<11} name")
    for d in devices:
        ids = f"{d.vendor:04x}:{d.product:04x}" if d.vendor and d.product else "-"
        print(f"{d.path:<16} {d.transport:<10} {ids:<11} {d.name}")

    match = find_dialpad()
    print()
    if match is not None:
        print(f"dialpad: {match.path} ({match.name})")
    else:
        print("dialpad: not found.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mxcc",
        description="Control the Logitech MX Creative Console on Omarchy.",
    )
    parser.add_argument("--socket", default=_default_socket(), help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="command", required=True)

    status = sub.add_parser("status", help="show device and profile state")
    status.add_argument("--json", action="store_true")
    status.set_defaults(func=_cmd_status)

    profiles = sub.add_parser("profiles", help="list profiles")
    profiles.add_argument("--json", action="store_true")
    profiles.set_defaults(func=_cmd_profiles)

    set_p = sub.add_parser("set", help="switch profile by id, or 'auto'")
    set_p.add_argument("id")
    set_p.set_defaults(func=_cmd_set)

    page_p = sub.add_parser("page", help="switch page (next, prev, or 0-based index)")
    page_p.add_argument("target")
    page_p.set_defaults(func=_cmd_page)

    add_pg = sub.add_parser("add-page", help="append a new page to a profile")
    add_pg.add_argument("--profile", default="")
    add_pg.add_argument("--name", default="")
    add_pg.set_defaults(func=_cmd_add_page)

    rm_pg = sub.add_parser("remove-page", help="remove a page from a profile")
    rm_pg.add_argument("--profile", default="")
    rm_pg.add_argument("--page", type=int, default=None)
    rm_pg.set_defaults(func=_cmd_remove_page)

    add_fld = sub.add_parser("add-folder", help="create or rename a folder in a profile")
    add_fld.add_argument("id")
    add_fld.add_argument("--profile", default="")
    add_fld.add_argument("--name", default="")
    add_fld.set_defaults(func=_cmd_add_folder)

    swap_p = sub.add_parser("swap-keys", help="swap two keys on the active page/folder")
    swap_p.add_argument("key_a", type=int)
    swap_p.add_argument("key_b", type=int)
    swap_p.add_argument("--profile", default="")
    swap_p.add_argument("--page", type=int, default=None)
    swap_p.add_argument("--folder", default="")
    swap_p.set_defaults(func=_cmd_swap_keys)

    fld_p = sub.add_parser("folder", help="open a folder by id, or 'back'")
    fld_p.add_argument("id")
    fld_p.set_defaults(func=_cmd_folder)

    dial_p = sub.add_parser("dial", help="switch dial mode (next, prev, mode id, or index)")
    dial_p.add_argument("target")
    dial_p.set_defaults(func=_cmd_dial)

    br_p = sub.add_parser("brightness", help="get or set LCD brightness (0-100, up, down)")
    br_p.add_argument("level", nargs="?", default=None)
    br_p.set_defaults(func=_cmd_brightness)

    ring_p = sub.add_parser("ring", help="control the Actions Ring overlay")
    ring_p.add_argument("verb", choices=["toggle", "open", "close", "activate", "back"])
    ring_p.add_argument("index", nargs="?", type=int, default=None)
    ring_p.set_defaults(func=_cmd_ring)

    trig_p = sub.add_parser("trigger", help="trigger a control (key, button, p1, p2, dial, wheel)")
    trig_p.add_argument("kind", choices=["key", "button", "p1", "p2", "dial", "wheel"])
    trig_p.add_argument("target", nargs="?", default="")
    trig_p.set_defaults(func=_cmd_trigger)

    step_p = sub.add_parser("step", help="set dial or wheel sensitivity step and save")
    step_p.add_argument("control", choices=["dial", "wheel"])
    step_p.add_argument("value", type=int)
    step_p.set_defaults(func=_cmd_step)

    acc_p = sub.add_parser("accel", help="toggle velocity acceleration on active dial mode")
    acc_p.add_argument("state", choices=["on", "off"])
    acc_p.set_defaults(func=_cmd_accel)

    btypes = ["shortcut", "command", "action", "text", "widget", "none"]

    key_p = sub.add_parser("set-key", help="edit one LCD key and save to user profile")
    key_p.add_argument("--profile", default="")
    key_p.add_argument("--page", type=int, default=None)
    key_p.add_argument("--folder", default="")
    key_p.add_argument("--key", type=int, required=True, help="0-based key index (0-8)")
    key_p.add_argument("--label", default="")
    key_p.add_argument("--type", choices=btypes, default="shortcut")
    key_p.add_argument("--value", default="")
    key_p.add_argument("--icon", default="")
    key_p.add_argument("--image", default="")
    key_p.add_argument("--color", default="")
    key_p.set_defaults(func=_cmd_set_key)

    btn_p = sub.add_parser("set-button", help="edit one Dialpad button and save")
    btn_p.add_argument("--profile", default="")
    btn_p.add_argument("--name", choices=list(DIALPAD_BUTTONS), required=True)
    btn_p.add_argument("--label", default="")
    btn_p.add_argument("--type", choices=btypes, default="shortcut")
    btn_p.add_argument("--value", default="")
    btn_p.add_argument("--icon", default="")
    btn_p.add_argument("--color", default="")
    btn_p.add_argument("--long-label", default="")
    btn_p.add_argument("--long-type", choices=["shortcut", "command", "action", ""], default="")
    btn_p.add_argument("--long-value", default="")
    btn_p.set_defaults(func=_cmd_set_button)

    whl_p = sub.add_parser("set-wheel", help="edit one roller direction and save")
    whl_p.add_argument("--profile", default="")
    whl_p.add_argument("--direction", choices=["cw", "ccw"], required=True)
    whl_p.add_argument("--label", default="")
    whl_p.add_argument("--type", choices=btypes, default="shortcut")
    whl_p.add_argument("--value", default="")
    whl_p.set_defaults(func=_cmd_set_wheel)

    dt_p = sub.add_parser("set-dial-trigger", help="edit cw/ccw/press on a dial mode and save")
    dt_p.add_argument("--profile", default="")
    dt_p.add_argument("--mode", type=int, default=None)
    dt_p.add_argument("--trigger", choices=["cw", "ccw", "press"], required=True)
    dt_p.add_argument("--label", default="")
    dt_p.add_argument("--type", choices=btypes, default="shortcut")
    dt_p.add_argument("--value", default="")
    dt_p.set_defaults(func=_cmd_set_dial_trigger)

    ri_p = sub.add_parser("set-ring-item", help="edit, append, or remove an Actions Ring slice")
    ri_p.add_argument("--profile", default="")
    ri_p.add_argument("--index", type=int, default=0)
    ri_p.add_argument("--label", default="")
    ri_p.add_argument("--type", choices=btypes, default="shortcut")
    ri_p.add_argument("--value", default="")
    ri_p.add_argument("--icon", default="")
    ri_p.add_argument("--color", default="")
    ri_p.add_argument("--append", action="store_true")
    ri_p.add_argument("--remove", action="store_true")
    ri_p.set_defaults(func=_cmd_set_ring_item)

    exp_p = sub.add_parser("export", help="export a .tar.gz Profile Pack backup")
    exp_p.add_argument("path", nargs="?", default="")
    exp_p.add_argument("--profile", default="")
    exp_p.set_defaults(func=_cmd_export)

    imp_p = sub.add_parser("import", help="import a .tar.gz Profile Pack backup")
    imp_p.add_argument("path")
    imp_p.set_defaults(func=_cmd_import)

    create_p = sub.add_parser("create-profile", help="create a starter profile for the focused window")
    create_p.add_argument("--window-class", default="")
    create_p.add_argument("--name", default="")
    create_p.set_defaults(func=_cmd_create_profile)

    reset_p = sub.add_parser("reset-profile", help="remove user override for a profile")
    reset_p.add_argument("id")
    reset_p.set_defaults(func=_cmd_reset_profile)

    reload_p = sub.add_parser("reload", help="reload profile files (or --theme-only)")
    reload_p.add_argument("--theme-only", action="store_true")
    reload_p.set_defaults(func=_cmd_reload)

    lang_p = sub.add_parser("lang", help="show or set console language (auto, en, es)")
    lang_p.add_argument("language", nargs="?", choices=["auto", "en", "es"], default="")
    lang_p.set_defaults(func=_cmd_lang)

    identify = sub.add_parser("identify", help="flash each key in turn")
    identify.set_defaults(func=_cmd_identify)

    repaint = sub.add_parser("repaint", help="reconnect the device and redraw every key")
    repaint.set_defaults(func=_cmd_repaint)

    inputs = sub.add_parser("inputs", help="list input devices and locate the dialpad")
    inputs.add_argument("--json", action="store_true")
    inputs.set_defaults(func=_cmd_inputs)

    check = sub.add_parser("check", help="validate a profile directory")
    check.add_argument("directory")
    check.set_defaults(func=_cmd_check)

    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        return 130
