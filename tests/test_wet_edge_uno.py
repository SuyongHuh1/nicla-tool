"""Check the ordering of the live UNO and Nicla capture handshake."""

from collections import deque
import json
from pathlib import Path
import struct
import sys
from types import SimpleNamespace

import cv2
import numpy as np


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "laptop"))
import wet_edge_viewer as live


def test_uno_live_pair_waits_for_each_capture_before_switching_led():
    events = []
    off = cv2.imencode(".jpg", np.full((16, 16, 3), 25, np.uint8))[1].tobytes()
    on = cv2.imencode(".jpg", np.full((16, 16, 3), 125, np.uint8))[1].tobytes()
    header = {"detector": "wet_fixed_point", "off_jpeg_size": len(off), "pair_gap_ms": 78}
    payload = json.dumps(header).encode()

    class Port:
        def __init__(self, name):
            self.port = name
            self.replies = deque()
            self.data = b""

        def write(self, message):
            events.append((self.port, message))
            if self.port == "UNO":
                self.replies.append(b"UNO LED ON\n" if message == b"1\n" else b"UNO LED OFF\n")
            elif message == b"OFF\n":
                self.replies.append(b"WET OFF CAPTURED\n")
            elif message == b"ON\n":
                self.replies.append(b"WET ON CAPTURED\n")
                self.data = b"NVU2" + struct.pack("<III", 0, len(payload), len(on)) + payload + on + off

        def readline(self):
            value = self.replies.popleft()
            events.append((self.port, value))
            return value

        def read(self, count):
            result, self.data = self.data[:count], self.data[count:]
            return result

    result, on_frame, off_frame = live.capture_from_uno(Port("Nicla"), Port("UNO"))
    assert events == [
        ("Nicla", b"OFF\n"), ("Nicla", b"WET OFF CAPTURED\n"),
        ("UNO", b"1\n"), ("UNO", b"UNO LED ON\n"),
        ("Nicla", b"ON\n"), ("Nicla", b"WET ON CAPTURED\n"),
        ("UNO", b"0\n"), ("UNO", b"UNO LED OFF\n"),
    ]
    assert result["pair_gap_ms"] == 78
    assert on_frame.mean() == 125 and off_frame.mean() == 25


def test_ram_upload_runs_board_model_for_consecutive_pairs(monkeypatch):
    model = json.loads(live.DEFAULT_MODEL.read_text(encoding="ascii"))
    commands = deque(b"LOCK\nOFF\nON\nOFF\nON\n")
    streamed = bytearray()
    clock = 0
    captures = 0

    class Frame:
        def __getitem__(self, i):
            x, y = i % 320, i // 320
            return (100, 95, 26) if 100 <= x < 220 and 80 <= y < 160 else (85, 90, 85)

        def width(self):
            return 320

        def height(self):
            return 240

        def to_jpeg(self, quality, copy):
            pixels = np.full((240, 320, 3), captures, np.uint8)
            encoded = cv2.imencode(".jpg", pixels)[1].tobytes()
            return SimpleNamespace(bytearray=lambda: encoded)

    class Camera:
        def reset(self):
            pass

        def pixformat(self, value):
            pass

        def framesize(self, value):
            pass

        def snapshot(self, time=None):
            nonlocal captures
            captures += 1
            return Frame()

        def auto_gain(self, enabled):
            pass

        def auto_whitebal(self, enabled):
            pass

        def auto_exposure(self, enabled):
            pass

    def ticks_ms():
        nonlocal clock
        clock += 50
        return clock

    def send_on_board(data, timeout):
        streamed.extend(data)
        return len(data)

    board_usb = SimpleNamespace(send=send_on_board, isconnected=lambda: True,
                                read=lambda size: bytes([commands.popleft()]))
    monkeypatch.setitem(sys.modules, "pyb", SimpleNamespace(USB_VCP=lambda: board_usb))
    monkeypatch.setitem(sys.modules, "csi", SimpleNamespace(CSI=Camera, QVGA=0, RGB565=1))
    monkeypatch.setattr(live.time, "ticks_ms", ticks_ms, raising=False)
    monkeypatch.setattr(live.time, "ticks_diff", lambda a, b: a - b, raising=False)
    monkeypatch.setattr(live.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(live, "set_light", lambda uno, state: None)

    class RawPort:
        def __init__(self):
            self.script = bytearray()
            self.ack = bytearray(b"OK")

        def write(self, data):
            if data == b"\x04":
                exec(self.script, {})
            elif not data.startswith(b"\r") and data != b"LOCK\n":
                self.script.extend(data)

        def reset_input_buffer(self):
            pass

        def read_until(self, delimiter, size=None):
            if delimiter.endswith(b">"):
                return delimiter
            return self.read(streamed.index(delimiter) + len(delimiter))

        def read(self, count):
            source = self.ack if self.ack else streamed
            result = bytes(source[:count])
            del source[:count]
            return result

    port = RawPort()
    live.start_in_ram(port, live.DEFAULT_MODEL, "pair", None, 1, 2, uno=object())
    capture_times = []
    for _ in range(2):
        assert port.read_until(b"WET OFF CAPTURED\n") == b"WET OFF CAPTURED\n"
        assert port.read_until(b"WET ON CAPTURED\n") == b"WET ON CAPTURED\n"
        packet, on, off = live.read_live_packet(port)
        assert packet["pipeline"] == "nicla_wet_pair"
        assert packet["grid"] == model["grid"]
        assert packet["wet"] and "1" in packet["mask"] and "0" in packet["mask"]
        assert packet["decision"] == "region"
        assert packet["pair_gap_ms"] > 0
        assert on.mean() > off.mean()
        capture_times.append(on.mean())
        assert live.overlay(on, packet, True, off).shape == (442, 960, 3)

    assert capture_times[1] > capture_times[0]
    assert not streamed and not commands
