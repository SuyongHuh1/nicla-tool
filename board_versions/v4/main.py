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
# Live view on a Mac (optional): keep the USB cable in and run
#   python laptop/live_detect.py --attach
# While that viewer has the USB port open, each frame also goes out over USB
# (camera JPEG + detections + signal + ToF).  Driving is not interrupted, and
# closing the viewer leaves the robot running.  Use that viewer rather than
# OpenMV IDE: the IDE would get these binary packets in its terminal.
#
# Phone app (optional): also copy app_http.py, app.html and wifi_config.py
# (from wifi_config_example.py).  The board joins that Wi-Fi in the background
# and serves the app at http://<ip>:8080/ (see docs/app.md).  Without these
# files, or while Wi-Fi is down, driving is exactly the same.
#
# Board files: main.py (this file), camlib.py, tinyml_roi.py,
# approach_control.py, detection_config.py, labels.txt, fomo_stool_v1.tflite.
# The version with the Wi-Fi viewer, manual driving and the illumination
# experiments is stream_server.py.

import time
import gc
import json
import struct

import camlib
import detection_config as cfg
import tinyml_roi
import approach_control

try:
    import app_http          # phone app endpoint, HTTP port 8080
    import wifi_config
except ImportError:
    app_http = None
    wifi_config = None

UART_ID = 4
BAUD = 9600             # the UNO reads it with SoftwareSerial (unreliable above ~38400)
RESEND_MS = 100
FRAMESIZE = "QVGA"      # 320x240; the controller's pixel settings assume this
LED_EVERY = 10          # frames per LED toggle
MONITOR_JPEG_Q = 35
MONITOR_BUDGET_MS = 80  # a frame the Mac does not take in time is cut short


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
        self.why_not = ""
        self.temporal = tinyml_roi.TemporalConsensus(
            cfg.TEMPORAL_WINDOW, cfg.TEMPORAL_MIN_HITS, cfg.TEMPORAL_MAX_DISTANCE_PX)
        self.steer = None
        self.roller = None
        if self.can_drive:
            try:
                from roller_drive import RollerDrive
                self.roller = RollerDrive.load(detector, cfg, approach_control)
            except (ImportError, OSError, ValueError, TypeError, KeyError) as error:
                print("# Roller calibration unavailable:", error)
                self.why_not = "roller_calibration.json: %r" % (error,)
                self.can_drive = False
        if not self.can_drive and not self.why_not:
            self.why_not = "FOMO model not loaded"
        self.dets = []          # last frame's targets, for the USB monitor
        self.sig = approach_control.STOP

    def step(self, img, now_ms):
        dets = []
        sig = approach_control.STOP
        if self.can_drive:
            dets, sig = self.roller.step(img, now_ms)
            self.steer = self.roller.controller
        self.sender.send(sig, now_ms)
        self.dets, self.sig = dets, sig
        return sig


class UsbMonitor:
    """Frames + detections for the Mac viewer (laptop/live_detect.py --attach).

    Sends only while the Mac has the USB serial port open, and only after the
    frame's UART signal went out.  Packet: b"NVD1" + <III seq, header length,
    JPEG length> + JSON header + JPEG.  A packet the Mac does not take within
    MONITOR_BUDGET_MS is cut short so driving never waits on USB; the viewer
    finds the next b"NVD1" again.
    """

    MAGIC = b"NVD1"

    def __init__(self, usb=None):
        if usb is None:
            try:
                import pyb
                usb = pyb.USB_VCP()
            except ImportError:            # PC tests: no USB, never sends
                pass
        self.usb = usb
        self.tof = camlib.open_tof()       # only for the viewer's ToF graph
        self.seq = 0
        self.fresh = 0                     # packets since the viewer attached

    def _write(self, data, t0):
        m = memoryview(data)
        while len(m):
            n = self.usb.write(m)
            if n:
                m = m[n:]
            elif time.ticks_diff(time.ticks_ms(), t0) >= MONITOR_BUDGET_MS:
                return False
            else:
                time.sleep_ms(2)
        return True

    def send(self, img, robot, now_ms, fps):
        if self.usb is None or not self.usb.isconnected():
            self.fresh = 0
            return False
        steer = robot.steer
        hdr = {"seq": self.seq, "ms": now_ms, "w": img.width(), "h": img.height(),
               "det": robot.dets, "drop_n": getattr(robot.detector, "last_rejected", 0),
               "tof_mm": camlib.tof_read(self.tof), "sig": robot.sig,
               "steer": steer.status() if steer is not None else {},
               "detector": robot.detector.name, "pipe": "edge", "fps": round(fps, 1)}
        hdr["steer"]["sig"] = robot.sig
        hdr["steer"]["name"] = approach_control.SIGNAL_NAMES[robot.sig]
        if self.fresh < 3:                 # the viewer prints it once after attaching
            hdr["info"] = robot.detector.describe()
        h = json.dumps(hdr).encode()
        try:
            j = camlib.jpeg_bytes(img, MONITOR_JPEG_Q)
        except Exception:                  # low on memory: header only this time
            gc.collect()
            j = b""
        t0 = time.ticks_ms()
        try:
            ok = (self._write(self.MAGIC + struct.pack("<III", self.seq, len(h), len(j)) + h, t0)
                  and self._write(j, t0))
        except OSError:                    # cable pulled mid-packet
            ok = False
        self.seq += 1
        self.fresh += 1
        return ok


class WifiLink:
    """Wi-Fi for the phone app.  Joins in the background and never blocks driving.

    app_http.AppHTTP asks .wlan.isconnected() before it opens its socket and
    prints .ip once it does.  A dropped STA link is retried every RETRY_MS.
    """

    RETRY_MS = 10000

    def __init__(self, conf):
        self.conf = conf
        self.wlan = None
        self.tried_ms = 0
        self.enabled = False
        try:
            import network
            if getattr(conf, "WIFI_MODE", "sta") == "ap":
                self.wlan = network.WLAN(network.AP_IF)
                try:
                    self.wlan.config(ssid=conf.AP_SSID, key=conf.AP_PASS)
                except (TypeError, ValueError):
                    self.wlan.config(essid=conf.AP_SSID, password=conf.AP_PASS)
                self.wlan.active(True)
            else:
                self.wlan = network.WLAN(network.STA_IF)
                self.wlan.active(True)
                # The CYW43 driver starts in power-save: the radio sleeps between
                # beacons, so pages load slowly or time out. Keep it awake.
                try:
                    self.wlan.config(pm=getattr(self.wlan, "PM_NONE", 0xA11140))
                except Exception as e:
                    print("# Wi-Fi power-save left on:", e)
                self.wlan.connect(conf.WIFI_SSID, conf.WIFI_PASS)
                self.tried_ms = time.ticks_ms()
            self.enabled = True
            print("# Wi-Fi starting (%s)" % getattr(conf, "WIFI_MODE", "sta"))
        except Exception as e:
            print("# Wi-Fi unavailable, app off:", e)

    @property
    def ip(self):
        try:
            return self.wlan.ipconfig("addr4")[0]
        except Exception:
            try:
                return self.wlan.ifconfig()[0]
            except Exception:
                return "?"

    def keep_alive(self, now_ms):
        if (not self.enabled or getattr(self.conf, "WIFI_MODE", "sta") == "ap"
                or time.ticks_diff(now_ms, self.tried_ms) < self.RETRY_MS):
            return
        self.tried_ms = now_ms
        try:
            if not self.wlan.isconnected():
                self.wlan.connect(self.conf.WIFI_SSID, self.conf.WIFI_PASS)
        except Exception as e:
            print("# Wi-Fi retry failed:", e)


def open_app():
    """(link, app) when app_http.py and wifi_config.py are on the board, else (None, None)."""
    if app_http is None or wifi_config is None:
        return None, None
    link = WifiLink(wifi_config)
    if not link.enabled:
        return None, None
    return link, app_http.AppHTTP(link)


def app_step(link, app, img, robot, monitor, now_ms, fps, seq):
    """Hand this frame's numbers to the app and answer at most one request.
    Runs after the frame's UART signal went out; any error only turns the app off."""
    try:
        link.keep_alive(now_ms)
        steer = robot.steer.status() if robot.steer is not None else {}
        tof = camlib.tof_read(monitor.tof) if monitor.tof is not None else None
        cands = getattr(getattr(robot, "roller", None), "candidates", None)
        app.update(img, robot.dets, robot.sig, "auto", steer, tof, round(fps, 1), seq,
                   cands=cands)
        app.poll(img)
        return True
    except Exception as e:
        print("# app off:", e)
        return False


def open_uart():
    try:
        from machine import UART
        return UART(UART_ID, BAUD)
    except Exception as e:
        print("# vehicle UART unavailable:", e)
        return None


MAX_FRAME_ERRORS = 50       # this many failing frames in a row ends the program
ERROR_LOG = "error_log.txt"
_logged = [0]


def log_error(e, in_a_row):
    """Print every error; write the first few to error_log.txt on the board drive."""
    print("# frame error (%d in a row): %r" % (in_a_row, e))
    if _logged[0] >= 5:
        return
    _logged[0] += 1
    try:
        import sys
        with open(ERROR_LOG, "a") as f:
            f.write("--- t=%d ms, %d in a row\n" % (time.ticks_ms(), in_a_row))
            sys.print_exception(e, f)
    except Exception:
        pass


def log_note(text):
    print("#", text)
    try:
        with open(ERROR_LOG, "a") as f:
            f.write("--- t=%d ms: %s\n" % (time.ticks_ms(), text))
    except Exception:
        pass


def main():
    boot = camlib.Led("LED_GREEN")          # green: starting (camera, model)
    boot.set(True)
    cam = camlib.Camera(FRAMESIZE)          # auto exposure settles here,
    cam.lock()                              # then exposure / gain / white balance stay fixed
    detector = tinyml_roi.create_detector(cfg)
    print("# detector", detector.describe())
    sender = SignalSender(open_uart())
    sender.send(approach_control.STOP, time.ticks_ms(), force=True)
    robot = Robot(detector, sender)
    boot.set(False)
    led = camlib.Led("LED_BLUE" if robot.can_drive else "LED_RED")
    if not robot.can_drive:
        log_note("red LED, not driving. detector: %s / calibration: %s"
                 % (detector.describe(), robot.why_not))
    led.set(True)
    monitor = UsbMonitor()
    link, app = open_app()
    print("# running, drive=%s, app=%s" % (robot.can_drive, app is not None))
    n, fps, t_prev = 0, 0.0, time.ticks_ms()
    errors = 0                              # frames in a row that raised
    try:
        while True:
            try:
                img = cam.snapshot()
                now = time.ticks_ms()
                robot.step(img, now)
                dt = time.ticks_diff(now, t_prev)
                t_prev = now
                if dt > 0:
                    fps = 0.8 * fps + 0.2 * (1000.0 / dt)
                monitor.send(img, robot, now, fps)
                if app is not None and not app_step(link, app, img, robot, monitor, now, fps, n):
                    app = None
                errors = 0
            except Exception as e:
                # One bad frame (usually MemoryError) must not end the program:
                # stop the vehicle, note the cause once, and try the next frame.
                errors += 1
                sender.send(approach_control.STOP, time.ticks_ms(), force=True)
                robot.dets, robot.sig = [], approach_control.STOP
                gc.collect()
                log_error(e, errors)
                if errors >= MAX_FRAME_ERRORS:
                    raise
            n += 1
            if n % LED_EVERY == 0:
                led.toggle()
                gc.collect()
    finally:
        # crash or Ctrl-C: leave the vehicle stopped
        sender.send(approach_control.STOP, time.ticks_ms(), force=True)
        led.set(False)


def show_startup_error():
    """Fast red blink forever: the program stopped, see error_log.txt."""
    led = camlib.Led("LED_RED")
    while True:
        led.toggle()
        time.sleep_ms(150)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        _logged[0] = 0                      # always record why the program ended
        log_error(e, 0)
        show_startup_error()
