"""`mxcc` — the command line the plugin and the user both talk to.

The plugin shells out to this rather than speaking the socket itself, so
there is one place that knows the request format and one place to debug when
something goes wrong. Every subcommand prints JSON with ``--json`` and human
text without it.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
from typing import Any, Dict, Optional

from . import protocol
from .profiles import ProfileError, load_profiles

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
        print(json.dumps(status, indent=2))
        return 0

    keypad = "connected" if status["keypad"]["connected"] else "not connected"
    dialpad_state = status["dialpad"]
    if dialpad_state["connected"]:
        dialpad = f"connected ({dialpad_state.get('name') or dialpad_state['path']})"
    else:
        dialpad = "not connected"
    print(f"keypad:  {keypad}")
    print(f"dialpad: {dialpad}")
    print(f"profile: {status.get('profileName') or '-'} ({status.get('profile') or '-'})")
    if status.get("pinned"):
        print("         pinned by hand")
    window = status.get("window") or {}
    if window.get("class"):
        print(f"window:  {window['class']}")
    buttons = [b for b in (status.get("buttons") or []) if b.get("label")]
    if buttons:
        print("buttons: " + ", ".join(f"{b['name']}={b['label']}" for b in buttons))
    if not status.get("wtype"):
        print("warning: wtype is missing, so key bindings cannot fire")
    return 0


def _cmd_profiles(args: argparse.Namespace) -> int:
    reply = _send({"command": "status"}, args.socket)
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    profiles = reply["status"].get("profiles", [])
    active = reply["status"].get("profile")
    if args.json:
        print(json.dumps(profiles, indent=2))
        return 0
    for entry in profiles:
        marker = "*" if entry["id"] == active else " "
        suffix = "" if entry.get("builtin") else "  (yours)"
        print(f"{marker} {entry['id']:<20} {entry['name']}{suffix}")
    return 0


def _cmd_set(args: argparse.Namespace) -> int:
    reply = _send({"command": "set-profile", "id": args.id}, args.socket)
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    print(reply.get("profile") or "auto")
    return 0


def _cmd_reload(args: argparse.Namespace) -> int:
    reply = _send({"command": "reload"}, args.socket)
    if not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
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
    """Re-open both device halves, which re-sends the init reports and redraws.

    Exists mainly because a resume does this automatically and a user needs a
    way to prove that it happened, or to recover by hand if it did not.
    """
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
    """Validate a profile directory without needing the daemon."""
    try:
        profiles = load_profiles([args.directory])
    except ProfileError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"{len(profiles)} valid profile(s) in {args.directory}")
    for profile in profiles:
        print(f"  {profile.id}: {len(profile.keys)} key(s)")
    return 0


def _cmd_inputs(args: argparse.Namespace) -> int:
    """List input devices, to find the dialpad after pairing it.

    The dialpad is wireless, so it can turn up under a name rather than a USB
    id; this is how you see what the kernel calls it and which node it took.
    """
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
        print(
            "dialpad: not found.\n"
            "It is wireless — pair it over Bluetooth (Easy-Switch button on the\n"
            "back, hold 3s), or plug in a Logi Bolt receiver. It does not have a\n"
            "USB-C socket like the keypad."
        )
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

    reload_p = sub.add_parser("reload", help="reload profile files")
    reload_p.set_defaults(func=_cmd_reload)

    identify = sub.add_parser("identify", help="flash each key in turn")
    identify.set_defaults(func=_cmd_identify)

    repaint = sub.add_parser(
        "repaint", help="reconnect the device and redraw every key"
    )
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
