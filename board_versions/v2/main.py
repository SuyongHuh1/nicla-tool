# edge_main.py - the robot program for the Nicla Vision.  Save it on the board
# as main.py: it starts at power-on and needs no laptop.
#
#   camera -> FOMO + LAB colour check (tinyml_roi) -> 3-of-5 frame consensus
#   -> approach_control picks a signal -> "<digit>\n" to the vehicle over UART
#
#   0 stop  1 left  2 right  3 forward  4 backward  5 arrived
#
# Wiring: UART4 TX = PB9 (the header pin labelled SDA) -> UNO A0, GND -> GND.
# 9600 bps.  The signal is sent at once when it changes and repeated every
# 100 ms otherwise, so the vehicle can stop when the link goes quiet.
#
# RGB LED: blue toggles every 10 frames while the loop runs (~1.2 s at 8 fps).
# Red instead of blue = the FOMO model did not load; only "stop" is sent.
#
# Board files: main.py (this file), camlib.py, tinyml_roi.py,
# approach_control.py, detection_config.py, labels.txt, fomo_stool_v1.tflite.
# The version with the Wi-Fi viewer, manual driving and the illumination
# experiments is stream_server.py.

import time
import gc

import camlib
import detection_config as cfg
import tinyml_roi
import approach_control

UART_ID = 4
BAUD = 9600            # the UNO reads it with SoftwareSerial (unreliable above ~38400)
RESEND_MS = 100
FRAMESIZE = "QVGA"     # 320x240; the controller's pixel settings assume this
LOCK_CAMERA = True     # freeze exposure / gain / white balance after warm-up
LED_EVERY = 10         # frames per LED toggle


class SignalSender:
    """Write "<digit>\\n" when the signal changes, otherwise once per resend_ms."""

    def __init__(self, uart, resend_ms=RESEND_MS):
        self.uart = uart
        self.resend_ms = resend_ms
        self.last = None
        self.last_ms = 0

    def send(self, sig, now_ms, force=False):
        if (not force and sig == self.last
                and time.ticks_diff(now_ms, self.last_ms) < self.resend_ms):
            return False
        self.last, self.last_ms = sig, now_ms
        if self.uart is not None:
            try:
                self.uart.write(("%d\n" % sig).encode())
            except Exception as e:
                print("# UART write failed:", e)
        return True


class Robot:
    """One camera frame in, one signal out."""

    def __init__(self, detector, sender):
        self.detector = detector
        self.sender = sender
        # Without the FOMO model (colour-demo fallback) the vehicle never moves.
        self.can_drive = detector.name == "tinyml_roi"
        self.use_temporal = bool(getattr(cfg, "TEMPORAL_FILTER_ENABLED", True))
        self.temporal = tinyml_roi.TemporalConsensus(
            getattr(cfg, "TEMPORAL_WINDOW", 5),
            getattr(cfg, "TEMPORAL_MIN_HITS", 3),
            getattr(cfg, "TEMPORAL_MAX_DISTANCE_PX", 32))
        self.steer = None

    def step(self, img, now_ms):
        if not self.can_drive:
            sig = approach_control.STOP
        else:
            w, h = img.width(), img.height()
            if self.steer is None or self.steer.w != w or self.steer.h != h:
                self.steer = approach_control.ApproachController(
                    w, h, **getattr(cfg, "APPROACH_CONTROL", {}))
            # Refinement is always on: with REQUIRE_COLOR_CONFIRM the detector
            # drops FOMO hits that have no stool-coloured region around them.
            dets = self.detector.detect(img, refine=True)
            if self.use_temporal:
                dets = self.temporal.update(dets)
            sig = self.steer.update(dets, now_ms)
        self.sender.send(sig, now_ms)
        return sig


def open_uart():
    try:
        from machine import UART
        return UART(UART_ID, BAUD)
    except Exception as e:
        print("# vehicle UART unavailable:", e)
        return None


def main():
    cam = camlib.Camera(FRAMESIZE)          # auto exposure settles here
    if LOCK_CAMERA:
        cam.lock()
    detector = tinyml_roi.create_detector(cfg)
    print("# detector", detector.describe())
    sender = SignalSender(open_uart())
    sender.send(approach_control.STOP, time.ticks_ms(), force=True)
    robot = Robot(detector, sender)
    led = camlib.Led("LED_BLUE" if robot.can_drive else "LED_RED")
    led.set(True)
    print("# running, drive=%s" % robot.can_drive)
    seq = 0
    try:
        while True:
            img = cam.snapshot()
            robot.step(img, time.ticks_ms())
            seq += 1
            if seq % LED_EVERY == 0:
                led.toggle()
                gc.collect()
    finally:
        # crash or Ctrl-C: leave the vehicle stopped
        sender.send(approach_control.STOP, time.ticks_ms(), force=True)
        led.set(False)


if __name__ == "__main__":
    main()
