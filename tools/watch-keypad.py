#!/usr/bin/env python3
"""Read the keypad's reports and print what they decode to. Executes nothing.

A read-only observer for verifying the daemon against real hardware: open the
same hidraw node the daemon does, decode the stream and print each event. It
never writes (so it cannot disturb the LCD) and never runs a binding.

Usage:  ./tools/watch-keypad.py [seconds]
"""

from __future__ import annotations

import os
import select
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "daemon"))

from mxconsole import device, protocol  # noqa: E402


def main() -> int:
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 30.0

    node = device.find_keypad()
    if node is None:
        print("keypad not found — is the console plugged in?", file=sys.stderr)
        return 1

    # The daemon already reads this node and logs every report at DEBUG. Two
    # readers of the same hidraw node is a confusing place to debug from, so
    # say so rather than silently racing it.
    runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    if os.path.exists(os.path.join(runtime, "mxconsole.sock")):
        print(
            "note: the mxconsole daemon is running and reads this same device.\n"
            "      Its own log is the supported way to watch presses:\n"
            "        systemctl --user edit mxconsole   # add -v to ExecStart\n"
            "      Stop it first if you want this observer to be unambiguous:\n"
            "        systemctl --user stop mxconsole\n",
            file=sys.stderr,
        )

    print(f"watching {node.path} ({node.name}) for {seconds:.0f}s — press keys")
    print("(read-only: nothing is executed, the LCD is not touched)")

    fd = os.open(node.path, os.O_RDONLY | os.O_NONBLOCK)
    decoder = protocol.Decoder()
    deadline = time.monotonic() + seconds
    seen = 0

    try:
        while time.monotonic() < deadline:
            ready, _, _ = select.select([fd], [], [], 0.5)
            if not ready:
                continue
            data = os.read(fd, 256)
            if not data:
                continue
            # Only log reports the decoder understands; hidraw also carries
            # keep-alives and other vendor chatter that is just noise here.
            for event in decoder.feed(data):
                seen += 1
                if isinstance(event, protocol.GridButtonEvent):
                    kind = "key"
                    index = f" #{event.index + 1}"
                else:
                    kind = "page"
                    index = f" P{event.which}"
                state = "press" if event.pressed else "release"
                print(f"  {kind}{index:<4} {state}")
    except KeyboardInterrupt:
        pass
    finally:
        os.close(fd)

    print(f"{seen} event(s) decoded")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
