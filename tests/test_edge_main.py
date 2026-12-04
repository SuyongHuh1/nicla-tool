"""nicla/edge_main.py (the board's main.py) under CPython with the board shims."""
import os
import sys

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

    class Det(FakeDetector):
        def describe(self): return {"name": self.name}

    monkeypatch.setattr(edge_main.camlib, "Camera", Cam)
    monkeypatch.setattr(edge_main.tinyml_roi, "create_detector", lambda cfg: Det(cx=40, cy=150))
    monkeypatch.setattr(edge_main, "open_uart", lambda: uart)
    with pytest.raises(KeyboardInterrupt):
        edge_main.main()
    assert b"1\n" in uart.out            # it was turning toward the stool
    assert uart.out[0] == b"0\n" and uart.out[-1] == b"0\n"
