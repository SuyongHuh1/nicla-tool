"""Exercise timing math and the two-board USB command ordering on the host."""

from collections import deque
import json
from pathlib import Path
import struct
import sys
from types import SimpleNamespace

import cv2
import numpy as np
import pytest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "laptop"))
import usb_led_triplet as bench


def test_same_on_frame_and_time_weighted_off():
    images = [np.full((240, 320, 3), value, dtype=np.uint8) for value in (20, 100, 80)]
    canvas, pair, triple, _, weight = bench.comparison_image(images, [0, 20, 80], 35, "wet")
    lightness = [bench.wetlib.lab(image)[0, 0, 0] for image in images]
    assert weight == 0.25
    assert pair[0, 0] == lightness[1] - lightness[0]
    assert triple[0, 0] == lightness[1] - (0.75 * lightness[0] + 0.25 * lightness[2])
    assert canvas.shape == (536, 960, 3)


def test_usb_capture_waits_for_led_ack_and_then_fetches_packets(tmp_path):
    events = []
    led_state = None
    images = [np.full((240, 320, 3), value, dtype=np.uint8) for value in (25, 100, 30)]
    jpeg_data = [cv2.imencode(".jpg", image)[1].tobytes() for image in images]
    times = [0, 64, 140]

    class Port:
        def __init__(self, name, expected):
            self.port = name
            self.expected = deque(expected)
            self.buffer = bytearray()
            self.lines = deque()

        def write(self, command):
            nonlocal led_state
            cmd = command.decode().strip()
            assert cmd == self.expected.popleft()
            events.append((self.port, cmd))
            if self.port == "UNO":
                led_state = cmd == "1"
                self.lines.append(b"UNO LED ON\n" if led_state else b"UNO LED OFF\n")
            elif cmd.startswith("C "):
                index = int(cmd.split()[1])
                assert led_state == (index == 1)
                self.lines.append(f"CAP {index} {times[index]}\n".encode())
            else:
                for index, jpeg in enumerate(jpeg_data):
                    header = json.dumps({"capture_ms": times[index]}).encode()
                    self.buffer.extend(b"NVU2" + struct.pack("<III", index, len(header), len(jpeg)))
                    self.buffer.extend(header + jpeg)

        def readline(self):
            assert self.lines
            value = self.lines.popleft()
            events.append((self.port, value.decode().strip()))
            return value

        def read(self, count):
            result = bytes(self.buffer[:count])
            del self.buffer[:count]
            return result

    uno = Port("UNO", ["0", "1", "0"])
    nicla = Port("Nicla", ["C 0 1", "C 1 1", "C 2 1", "D"])
    timing, jpegs, frames = bench.capture(uno, nicla, skip=1)
    assert events == [
        ("UNO", "0"), ("UNO", "UNO LED OFF"), ("Nicla", "C 0 1"), ("Nicla", "CAP 0 0"),
        ("UNO", "1"), ("UNO", "UNO LED ON"), ("Nicla", "C 1 1"), ("Nicla", "CAP 1 64"),
        ("UNO", "0"), ("UNO", "UNO LED OFF"), ("Nicla", "C 2 1"), ("Nicla", "CAP 2 140"),
        ("Nicla", "D"),
    ]
    args = SimpleNamespace(scale=35, skip=1, led_pin=[7, 8], active_low=False)
    folder = tmp_path / "촬영"
    bench.save_capture(folder, frames, jpegs, timing, {}, args, "wet")
    assert all((folder / name).read_bytes() == jpg for name, jpg in zip(bench.FRAME_NAMES, jpeg_data))
    assert (folder / "comparison.png").read_bytes().startswith(b"\x89PNG")
    meta = json.loads((folder / "capture.json").read_text(encoding="utf-8"))
    assert meta["off_after_weight"] == pytest.approx(64 / 140)
    assert meta["condition"] == "wet"
