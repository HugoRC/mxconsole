"""Byte-compatibility tests against the upstream C++ driver.

`tests/reference/mxcxx-reference.cpp` is a transcription of logilinux's
`generateImagePackets()`. This module compiles it, renders a real JPEG with
ImageMagick, and asserts that `mxconsole.protocol.image_packets()` produces
the same packet count, the same headers, and the same payload.

The test is skipped (not failed) when a toolchain is missing, so the suite
still runs on a machine without g++ or ImageMagick.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "daemon"))

from mxconsole import protocol  # noqa: E402

REFERENCE_SRC = os.path.join(HERE, "reference", "mxcxx-reference.cpp")


def _have(*tools: str) -> bool:
    return all(shutil.which(tool) for tool in tools)


@unittest.skipUnless(_have("g++"), "g++ not available")
class ReferenceParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.mkdtemp(prefix="mxconsole-ref-")
        cls.binary = os.path.join(cls.tmp, "reference")
        subprocess.run(
            ["g++", "-O2", "-std=c++17", "-o", cls.binary, REFERENCE_SRC],
            check=True,
            capture_output=True,
        )

        magick = shutil.which("magick") or shutil.which("convert")
        if not magick:
            files = []
        else:
            path = os.path.join(cls.tmp, "face.jpg")
            subprocess.run(
                [magick, "-size", "434x434", "xc:#2e3440",
                 "-fill", "#81a1c1", "-draw", "circle 217,217 217,90", path],
                check=True,
                capture_output=True,
            )
            files = [path]
        cls.jpeg_path = files[0] if files else None

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _run_reference(self, key_index: int):
        assert self.jpeg_path is not None
        result = subprocess.run(
            [self.binary, str(key_index), self.jpeg_path],
            check=True,
            capture_output=True,
            text=True,
        )
        lines = result.stdout.strip().splitlines()
        count = int(lines[0].split("=")[1])
        headers = lines[1 : 1 + count]
        digest = lines[1 + count].split("=")[1]
        return count, headers, digest

    def _run_python(self, key_index: int):
        with open(self.jpeg_path, "rb") as handle:
            jpeg = handle.read()
        x, y = protocol.key_origin(key_index)
        packets = protocol.image_packets(x, y, protocol.LCD_SIZE, protocol.LCD_SIZE, jpeg)
        headers = ["".join(f"{b:02x}" for b in p[:20]) for p in packets]
        h = 5381
        for packet in packets:
            for b in packet:
                h = (((h << 5) + h) + b) & 0xFFFFFFFFFFFFFFFF
        return len(packets), headers, f"{h:x}"

    @unittest.skipUnless(_have("magick") or _have("convert"), "ImageMagick not available")
    def test_every_key_matches_reference(self):
        for key_index in range(protocol.KEY_COUNT):
            with self.subTest(key=key_index):
                ref = self._run_reference(key_index)
                ours = self._run_python(key_index)
                self.assertEqual(ref, ours,
                                 f"key {key_index}: packet stream differs from the C++ reference")

    @unittest.skipUnless(_have("magick") or _have("convert"), "ImageMagick not available")
    def test_multi_packet_stream_matches_reference(self):
        # The length field is 16 bits, so a real face must stay under 64 KiB.
        # Noise at moderate quality lands well inside that while still needing
        # several packets, which is what exercises the chunking loop.
        magick = shutil.which("magick") or shutil.which("convert")
        noise = os.path.join(self.tmp, "noise.jpg")
        subprocess.run(
            [magick, "-size", "434x434", "xc:gray50", "-attenuate", "0.35",
             "+noise", "Gaussian", "-quality", "70", noise],
            check=True,
            capture_output=True,
        )
        size = os.path.getsize(noise)
        self.assertGreater(size, protocol.MAX_PACKET_SIZE - 20)
        self.assertLess(size, 0xFFFF)

        key_index = 4
        result = subprocess.run(
            [self.binary, str(key_index), noise], check=True,
            capture_output=True, text=True,
        )
        lines = result.stdout.strip().splitlines()
        count = int(lines[0].split("=")[1])
        headers = lines[1 : 1 + count]
        digest = lines[1 + count].split("=")[1]

        with open(noise, "rb") as handle:
            jpeg = handle.read()
        x, y = protocol.key_origin(key_index)
        packets = protocol.image_packets(x, y, protocol.LCD_SIZE, protocol.LCD_SIZE, jpeg)
        our_headers = ["".join(f"{b:02x}" for b in p[:20]) for p in packets]
        h = 5381
        for packet in packets:
            for b in packet:
                h = (((h << 5) + h) + b) & 0xFFFFFFFFFFFFFFFF

        self.assertGreater(count, 1, "expected a multi-packet stream")
        self.assertEqual(headers, our_headers)
        self.assertEqual(digest, f"{h:x}")


if __name__ == "__main__":
    unittest.main()
