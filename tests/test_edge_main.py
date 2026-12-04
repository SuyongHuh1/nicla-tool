"""nicla/edge_main.py (the board's main.py) under CPython with the board shims."""
import json
import os
import struct
import sys
import time

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "nicla"))
import board_shim  # noqa: E402

board_shim.install()
import approach_control as ac  # noqa: E402
import edge_main  # noqa: E402


class FakeUart:
    def __init__(self):
        self.out = []

    def write(self, b):
        self.out.append(bytes(b))


class FakeImg:
    def width(self): return 320
    def height(self): return 240


class FakeDetector:
    name = "tinyml_roi"

    def __init__(self, cx=None, cy=None):
        self.cx, self.cy = cx, cy

    def describe(self):
        return {"name": self.name}

    def detect(self, img, refine=True):
        assert refine is True            # the colour check is never switched off
        if self.cx is None:
            return []
        return [{"cls": "stool", "cx": self.cx, "cy": self.cy, "refined": True,
                 "bbox": [self.cx - 10, self.cy - 10, 20, 20]}]


def test_sender_sends_changes_at_once_and_repeats_every_100ms():
    uart = FakeUart()
    s = edge_main.SignalSender(uart)
    assert s.send(0, 0)
    assert not s.send(0, 50)             # same signal, too soon
    assert s.send(3, 60)                 # changed: immediately
    assert not s.send(3, 120)
    assert s.send(3, 160)                # 100 ms later: repeat for the watchdog
    assert uart.out == [b"0\n", b"3\n", b"3\n"]


def run_frames(detector, frames=20, frame_ms=125):
    uart = FakeUart()
    robot = edge_main.Robot(detector, edge_main.SignalSender(uart))
    sigs = [robot.step(FakeImg(), i * frame_ms) for i in range(frames)]
    return sigs, uart.out


def test_stool_on_the_left_turns_left():
    sigs, out = run_frames(FakeDetector(cx=40, cy=150))
    assert sigs[0] == ac.STOP            # consensus + acquire take a few frames
    assert sigs[-1] == ac.LEFT
    assert out[-1] == b"1\n"


def test_nothing_seen_keeps_sending_stop():
    sigs, out = run_frames(FakeDetector())
    assert set(sigs) == {ac.STOP}
    assert len(out) >= 10 and set(out) == {b"0\n"}


def test_without_fomo_model_the_vehicle_never_moves():
    det = FakeDetector(cx=40, cy=150)
    det.name = "color_demo"
    robot = edge_main.Robot(det, edge_main.SignalSender(FakeUart()))
    assert robot.can_drive is False
    assert {robot.step(FakeImg(), i * 125) for i in range(20)} == {ac.STOP}


def test_main_stops_the_vehicle_when_the_loop_ends(monkeypatch):
    uart = FakeUart()

    class Cam:
        n = 0

        def __init__(self, framesize): pass
        def lock(self): return []

        def snapshot(self):
            Cam.n += 1
            if Cam.n > 25:
                raise KeyboardInterrupt
            return FakeImg()

    monkeypatch.setattr(edge_main.camlib, "Camera", Cam)
    monkeypatch.setattr(edge_main.tinyml_roi, "create_detector", lambda cfg: FakeDetector(cx=40, cy=150))
    monkeypatch.setattr(edge_main, "open_uart", lambda: uart)
    with pytest.raises(KeyboardInterrupt):
        edge_main.main()
    assert b"1\n" in uart.out            # it was turning toward the stool
    assert uart.out[0] == b"0\n" and uart.out[-1] == b"0\n"


# ------------------------------------------------------------ USB monitor
class FakeUsb:
    """pyb.USB_VCP stand-in.  accept = bytes taken per write call (None = all)."""

    def __init__(self, connected=True, accept=None):
        self.is_open = connected
        self.accept = accept
        self.data = bytearray()

    def isconnected(self):
        return self.is_open

    def write(self, m):
        n = len(m) if self.accept is None else min(self.accept, len(m))
        self.data += bytes(m[:n])
        return n


def parse_packets(data):
    out = []
    while data:
        assert data[:4] == b"NVD1"
        seq, hlen, jlen = struct.unpack("<III", data[4:16])
        hdr = json.loads(bytes(data[16:16 + hlen]))
        jpg = bytes(data[16 + hlen:16 + hlen + jlen])
        out.append((seq, hdr, jpg))
        data = data[16 + hlen + jlen:]
    return out


@pytest.fixture
def fake_jpeg(monkeypatch):
    monkeypatch.setattr(edge_main.camlib, "jpeg_bytes", lambda img, q: b"\xff\xd8JPEG\xff\xd9")
    monkeypatch.setattr(edge_main.camlib, "open_tof", lambda: None)


def test_monitor_is_silent_while_the_mac_viewer_is_closed(fake_jpeg):
    usb = FakeUsb(connected=False)
    mon = edge_main.UsbMonitor(usb)
    robot = edge_main.Robot(FakeDetector(cx=40, cy=150), edge_main.SignalSender(FakeUart()))
    robot.step(FakeImg(), 0)
    assert mon.send(FakeImg(), robot, 0, 8.0) is False
    assert usb.data == b""


def test_monitor_packet_carries_what_the_robot_did(fake_jpeg):
    usb = FakeUsb()
    mon = edge_main.UsbMonitor(usb)
    uart = FakeUart()
    robot = edge_main.Robot(FakeDetector(cx=40, cy=150), edge_main.SignalSender(uart))
    for i in range(20):
        robot.step(FakeImg(), i * 125)
        assert mon.send(FakeImg(), robot, i * 125, 8.0)
    packets = parse_packets(usb.data)
    assert [p[0] for p in packets] == list(range(20))
    seq, hdr, jpg = packets[-1]
    assert jpg == b"\xff\xd8JPEG\xff\xd9"
    assert hdr["sig"] == ac.LEFT and uart.out[-1] == b"1\n"   # same signal the UNO got
    assert hdr["steer"]["name"] == "left" and hdr["steer"]["reason"]
    assert hdr["det"] and hdr["det"][0]["cx"] == 40
    assert (hdr["w"], hdr["h"], hdr["pipe"]) == (320, 240, "edge")
    assert "info" in packets[0][1] and "info" not in hdr       # only right after attaching


def test_stalled_usb_does_not_hold_up_driving(fake_jpeg):
    usb = FakeUsb(accept=0)                  # port open, nobody reading
    mon = edge_main.UsbMonitor(usb)
    uart = FakeUart()
    robot = edge_main.Robot(FakeDetector(cx=40, cy=150), edge_main.SignalSender(uart))
    robot.step(FakeImg(), 0)
    t0 = time.monotonic()
    assert mon.send(FakeImg(), robot, 0, 8.0) is False
    assert time.monotonic() - t0 < (edge_main.MONITOR_BUDGET_MS + 100) / 1000.0
    assert uart.out == [b"0\n"]             # the UART signal went out before USB


def test_main_streams_to_an_open_viewer_and_keeps_driving(monkeypatch, fake_jpeg):
    uart, usb = FakeUart(), FakeUsb()

    class Cam:
        n = 0

        def __init__(self, framesize): pass
        def lock(self): return []

        def snapshot(self):
            Cam.n += 1
            if Cam.n > 25:
                raise KeyboardInterrupt
            return FakeImg()

    monkeypatch.setattr(edge_main.camlib, "Camera", Cam)
    monkeypatch.setattr(edge_main.tinyml_roi, "create_detector", lambda cfg: FakeDetector(cx=40, cy=150))
    monkeypatch.setattr(edge_main, "open_uart", lambda: uart)
    real_monitor = edge_main.UsbMonitor
    monkeypatch.setattr(edge_main, "UsbMonitor", lambda: real_monitor(usb))
    with pytest.raises(KeyboardInterrupt):
        edge_main.main()
    packets = parse_packets(usb.data)
    assert len(packets) == 25
    assert b"1\n" in uart.out and packets[-1][1]["sig"] == ac.LEFT
