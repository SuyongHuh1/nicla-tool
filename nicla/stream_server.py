# stream_server.py - camera -> detection -> vehicle signals, plus an optional
# Wi-Fi viewer stream and command channel.
#
# The camera/detection/vehicle loop always runs, with or without a laptop
# (edge mode).  It starts in BOOT_MODE ("auto" by default).  When
# laptop/viewer.py connects to TCP port 5005 it also gets the video with
# detection overlays and can send keyboard commands; when it leaves, the loop
# keeps going.  Protocol: see nicla/nvproto.py and docs/protocol.md.
#
# Files that must be on the board drive: main.py (this file), camlib.py,
# nvproto.py, tinyml_roi.py, approach_control.py, detection_config.py,
# labels.txt and (optional, for the viewer) wifi_config.py.
#
# For the robot without a laptop, edge_main.py is the smaller main.py: the same
# detection -> signal -> UART loop without the viewer, manual driving and
# illumination experiments.
#
# In auto mode the phase-1 colour detector remains available until a FOMO
# model is installed.  With a model, FOMO finds stool/urine centres and the
# class-specific ROI refiner estimates the area the roller should cover.
#
# Vehicle link: one ASCII digit + "\n" per signal over UART
#   0 stop  1 left  2 right  3 forward  4 backward  5 arrived (auto only)
# In "auto" mode approach_control.py chooses the signal from the detections.
# In "manual" mode the viewer's WASD drive commands are mapped to the same
# signals.  With VEHICLE_UART_ID = None nothing is sent; the signal is only
# recorded in the stream header.

import time
import gc
import network
import socket
import select

import camlib
import detection_config as detection_cfg
import nvproto
import tinyml_roi
import approach_control

try:
    import wifi_config as cfg
except ImportError:
    cfg = None          # no viewer: edge mode only
    print("# wifi_config.py missing: running without the viewer stream")

# ---------------------------------------------------------------- settings
PORT = 5005
FRAMESIZE = "QVGA"          # 320x240
JPEG_QUALITY = 50           # adjustable live from the viewer ([ and ] keys)
TOF_EVERY = 3               # read ToF every N frames (the read blocks for a while)
LOCK_CAMERA = True          # freeze exposure / gain / white balance after warm-up
# Illumination LED for wet-floor (urine) detection - see docs/phase1.md 1-6.
ILLUM_PIN = None            # experiment C uses a phone flashlight. With the D breadboard LED circuit: "D0"
ILLUM_MODE = "off"          # "off" | "on" | "alt" (toggle every frame -> on/off pairs)
ILLUM_SETTLE = 1            # frames discarded after switching (sensor pipeline lag)
LOCK_WITH_ILLUM = True      # set exposure with the LED on, so lit frames don't saturate
FLICKER_SAFE = True         # exposure = whole number of 8.33 ms mains-flicker periods
MAINS_HZ = 60
# Vehicle UART.  On Nicla Vision with OpenMV firmware this is UART(4):
# TX = PB9 (the pin Arduino's pinout labels I2C SDA), RX = PB8 (SCL).  TX was
# measured on OpenMV 5.0.1 by sampling both pins while sending.  The ToF sensor
# uses the internal I2C(2), so there is no conflict.  Header pins are 3.3 V.
# UART(4) rejects baud rates below ~5600 on this board.
VEHICLE_UART_ID = 4         # None = record only, nothing sent
VEHICLE_BAUD = 9600         # the UNO reads it with SoftwareSerial (unreliable above ~19200)
SIGNAL_RESEND_MS = 100      # repeat the current signal so a vehicle-side
                            # watchdog (stop after ~0.5 s silence) stays fed
AUTO_PIPELINES = ("fomo_roi", "fomo_only")   # auto refuses the colour demo
REQUIRE_COLOR_CONFIRM = bool(getattr(detection_cfg, "REQUIRE_COLOR_CONFIRM", False))
# Signals are sent from the same loop that streams JPEG over Wi-Fi, so a slow
# send delays the next signal (the vehicle stops after 0.5 s of silence).
# Smaller frames in auto mode keep that loop short, and a viewer whose send
# stalls longer than VIEWER_SEND_TIMEOUT_S is dropped (driving continues).
AUTO_JPEG_Q_MAX = 30
VIEWER_SEND_TIMEOUT_S = 0.3
BOOT_MODE = "auto"          # mode at power-on; "manual" waits for the viewer
MODES = ("manual", "assist", "auto")
ILLUM_MODES = ("off", "on", "alt")
DETECTOR_VIEWS = ("fomo", "color_demo")
SETTABLE = ("jpeg_q", "tof_every", "blobs", "illum", "settle",
            "roi_refine", "temporal", "detector_view")
# -------------------------------------------------------------------------

led = camlib.Led("LED_BLUE")
state = {
    "mode": BOOT_MODE,
    "vehicle": "not_connected",
    "last_drive": None,      # (left, right) in percent, last command received
    "last_cmd_ms": None,
    "signal": approach_control.STOP,   # last signal given to the vehicle
    "jpeg_q": JPEG_QUALITY,
    "tof_every": TOF_EVERY,
    "blobs": True,            # enables/disables the active detector
    "illum": ILLUM_MODE,
    "settle": ILLUM_SETTLE,
    "roi_refine": bool(getattr(detection_cfg, "ROI_REFINEMENT_ENABLED", True)),
    "temporal": bool(getattr(detection_cfg, "TEMPORAL_FILTER_ENABLED", True)),
    "detector_view": "fomo",
}


class Network:
    """Wi-Fi + viewer socket that never blocks the control loop.

    STA mode connects in the background; the server socket is opened once the
    link is up.  Any failure only disables the viewer, never the vehicle loop.
    """

    def __init__(self):
        self.wlan = None
        self.srv = None
        self.poller = None
        self.ip = None
        self.enabled = cfg is not None

    def start(self):
        if not self.enabled:
            return
        try:
            if getattr(cfg, "WIFI_MODE", "sta") == "ap":
                self.wlan = network.WLAN(network.AP_IF)
                # OpenMV 4.3.x used ``essid/password`` while newer MicroPython
                # WLAN builds use ``ssid/key``; keep both spellings.
                try:
                    self.wlan.config(ssid=cfg.AP_SSID, key=cfg.AP_PASS)
                except (TypeError, ValueError):
                    self.wlan.config(essid=cfg.AP_SSID, password=cfg.AP_PASS)
                self.wlan.active(True)
            else:
                self.wlan = network.WLAN(network.STA_IF)
                self.wlan.active(True)
                self.wlan.connect(cfg.WIFI_SSID, cfg.WIFI_PASS)
        except Exception as e:
            print("# Wi-Fi unavailable, edge mode only:", e)
            self.enabled = False

    def _open_server(self):
        try:
            self.ip = self.wlan.ipconfig("addr4")[0]
        except Exception:
            self.ip = self.wlan.ifconfig()[0]
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(socket.getaddrinfo("0.0.0.0", PORT)[0][-1])
        srv.listen(1)
        self.srv = srv
        self.poller = select.poll()
        self.poller.register(srv, select.POLLIN)
        print("# viewer server ready: %s:%d" % (self.ip, PORT))

    def accept(self):
        """Return a new viewer socket or None, without waiting."""
        if not self.enabled:
            return None
        try:
            if self.srv is None:
                if not self.wlan.isconnected():
                    return None
                self._open_server()
            if not self.poller.poll(0):
                return None
            client, addr = self.srv.accept()
            client.settimeout(VIEWER_SEND_TIMEOUT_S)
            print("# viewer", addr)
            return client
        except Exception as e:
            print("# viewer server error:", e)
            return None


class Viewer:
    """One connected laptop viewer."""

    def __init__(self, sock):
        self.sock = sock
        self.reader = nvproto.LineReader()
        self.frames = 0
        self.poller = select.poll()
        self.poller.register(sock, select.POLLIN)

    def commands(self):
        out = []
        for ev in self.poller.poll(0):
            if ev[1] & (select.POLLHUP | select.POLLERR):
                raise OSError("viewer hung up")
            data = self.sock.recv(512)
            if not data:
                raise OSError("viewer closed")
            out.extend(self.reader.feed(data))
        return out

    def send(self, hdr, jpg):
        self.sock.sendall(nvproto.pack_prefix(hdr, len(jpg)))
        self.sock.sendall(jpg)
        self.frames += 1

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass


# ------------------------------------------------------------ vehicle link
vehicle_uart = None
steer = None                # approach_control.ApproachController, made per frame size
_last_sent = {"sig": None, "ms": 0}


def vehicle_open():
    global vehicle_uart
    if VEHICLE_UART_ID is None:
        return
    try:
        from machine import UART
        vehicle_uart = UART(VEHICLE_UART_ID, VEHICLE_BAUD)
        state["vehicle"] = "uart%s" % VEHICLE_UART_ID
    except Exception as e:
        print("# vehicle UART failed:", e)
        state["vehicle"] = "uart_error"


def vehicle_signal(sig, force=False):
    """Send one signal (0..4).  Re-sent every SIGNAL_RESEND_MS, immediately
    when it changes."""
    now = time.ticks_ms()
    state["signal"] = sig
    if (not force and sig == _last_sent["sig"]
            and time.ticks_diff(now, _last_sent["ms"]) < SIGNAL_RESEND_MS):
        return
    _last_sent["sig"], _last_sent["ms"] = sig, now
    if vehicle_uart is not None:
        try:
            vehicle_uart.write(("%d\n" % sig).encode())
        except Exception as e:
            print("# vehicle UART write failed:", e)


def drive_to_signal(left, right):
    """Map the viewer's WASD wheel percentages to the 0..4 signal set."""
    if left == 0 and right == 0:
        return approach_control.STOP
    if left > 0 and right > 0:
        return approach_control.FORWARD
    if left < 0 and right < 0:
        return approach_control.BACKWARD
    return approach_control.LEFT if left < right else approach_control.RIGHT


def vehicle_send(left, right):
    state["last_drive"] = (left, right)
    state["last_cmd_ms"] = time.ticks_ms()
    vehicle_signal(drive_to_signal(left, right), force=True)


def vehicle_stop():
    vehicle_send(0, 0)
    if steer is not None:
        steer.reset()


# --------------------------------------------------------------- commands
def clamp(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


def handle(cmd, replies):
    t = cmd.get("t")
    if t == "ping":
        replies["pong"] = {"seq": cmd.get("seq"), "bt": time.ticks_ms()}
    elif t == "drive":
        if state["mode"] == "auto":
            state["mode"] = "manual"     # any WASD key = manual takeover
            vehicle_stop()
        vehicle_send(clamp(int(cmd.get("l", 0)), -100, 100), clamp(int(cmd.get("r", 0)), -100, 100))
        replies["ack"] = cmd.get("seq")
    elif t == "stop":
        # Emergency stop also leaves auto, so the controller cannot restart.
        state["mode"] = "manual"
        vehicle_stop()
        replies["ack"] = cmd.get("seq")
    elif t == "mode":
        if cmd.get("m") in MODES and cmd["m"] != state["mode"]:
            state["mode"] = cmd["m"]
            vehicle_stop()            # every mode change starts from rest
        replies["ack"] = cmd.get("seq")
    elif t == "set":
        k = cmd.get("key")
        if k in SETTABLE:
            v = cmd.get("val")
            if k == "jpeg_q":
                v = clamp(int(v), 5, 95)
            elif k == "tof_every":
                v = clamp(int(v), 1, 100)
            elif k == "settle":
                v = clamp(int(v), 0, 3)
            elif k == "illum":
                v = v if v in ILLUM_MODES else state["illum"]
            elif k == "detector_view":
                v = v if v in DETECTOR_VIEWS else state["detector_view"]
            else:
                v = bool(v)
            state[k] = v
        replies["ack"] = cmd.get("seq")
    else:
        replies["err"] = "unknown command"


# -------------------------------------------------------------- detection
def detect(img, detector, color_detector, temporal_filter):
    """Return (detections, active detector, pipeline stage)."""
    if not state["blobs"]:
        temporal_filter.reset()
        return [], detector.name, "off"

    active = color_detector if state["detector_view"] == "color_demo" else detector
    if active.name == "tinyml_roi":
        refine = state["roi_refine"]
        raw = active.detect(img, refine=refine)
        pipeline = "fomo_roi" if refine else "fomo_only"
    else:
        raw = active.detect(img)
        pipeline = "color_demo"

    if state["temporal"]:
        results = temporal_filter.update(raw)
    else:
        temporal_filter.reset()
        results = raw
    return results, active.name, pipeline


def steer_step(dets, pipeline, now_ms):
    """Auto mode: pick the signal from detections.  Returns status for the header."""
    if state["mode"] != "auto":
        return None
    if pipeline not in AUTO_PIPELINES:
        steer.reset()
        steer.reason = "auto needs FOMO (pipeline=%s)" % pipeline
        vehicle_signal(approach_control.STOP)
        return steer.status()
    if pipeline == "fomo_only" and REQUIRE_COLOR_CONFIRM:
        # Without the colour check FOMO alone chases shadows.
        steer.reset()
        steer.reason = "auto needs ROI refinement (O key)"
        vehicle_signal(approach_control.STOP)
        return steer.status()
    vehicle_signal(steer.update(dets, now_ms))
    return steer.status()


def ensure_steer(w, h):
    global steer
    if steer is None or steer.w != w or steer.h != h:
        steer = approach_control.ApproachController(
            w, h, **getattr(detection_cfg, "APPROACH_CONTROL", {}))


# ------------------------------------------------------------------ serve
def capture(cam, illum, seq):
    """Switch the illumination LED as the mode asks, then take a frame.
    Returns (image, led_was_on)."""
    mode = state["illum"]
    want = (seq % 2 == 0) if mode == "alt" else (mode == "on")
    if not illum.available():
        want = False
    if want != illum.on:
        illum.set(want)
        for _ in range(state["settle"]):
            cam.snapshot()
    return cam.snapshot(), illum.on


def run(cam, tof, cam_info, illum, detector, color_detector, temporal_filter, net):
    viewer = None
    seq = 0
    tof_mm = None
    fps = 0.0
    t_prev = time.ticks_ms()
    detection_signature = None
    while True:
        if viewer is None:
            sock = net.accept()
            if sock is not None:
                viewer = Viewer(sock)

        replies = {}
        if viewer is not None:
            try:
                for cmd in viewer.commands():
                    try:
                        handle(cmd, replies)
                    except Exception as e:      # a bad command must not stop the loop
                        replies["err"] = "bad command: %s" % e
            except OSError as e:
                viewer = drop_viewer(viewer, illum, e)

        img, led_on = capture(cam, illum, seq)
        t_cap = time.ticks_ms()
        if seq % state["tof_every"] == 0:
            tof_mm = camlib.tof_read(tof)
        signature = (state["blobs"], state["detector_view"],
                     state["roi_refine"], state["temporal"])
        if signature != detection_signature:
            temporal_filter.reset()
            detection_signature = signature
        dets, detector_name, pipeline = detect(
            img, detector, color_detector, temporal_filter)
        ensure_steer(img.width(), img.height())
        steer_info = steer_step(dets, pipeline, t_cap)
        if state["mode"] != "auto":
            # manual: repeat the held WASD signal; stop if the viewer goes quiet
            if (state["signal"] != approach_control.STOP and state["last_cmd_ms"] is not None
                    and time.ticks_diff(time.ticks_ms(), state["last_cmd_ms"]) > 500):
                vehicle_stop()
            else:
                vehicle_signal(state["signal"])

        if viewer is not None:      # JPEG only when someone is watching
            q = state["jpeg_q"]
            if state["mode"] == "auto":
                q = min(q, AUTO_JPEG_Q_MAX)
            hdr = {"v": nvproto.PROTO_VERSION, "seq": seq, "ms": t_cap,
                   "w": img.width(), "h": img.height(), "tof_mm": tof_mm,
                   "det": dets, "mode": state["mode"], "vehicle": state["vehicle"],
                   "drive": state["last_drive"], "signal": state["signal"],
                   "steer": steer_info, "fps": round(fps, 1), "q": q,
                   "led": 1 if led_on else 0, "illum": state["illum"] if illum.available() else "none",
                   "detector": detector_name, "pipeline": pipeline,
                   "detector_view": state["detector_view"],
                   "roi_refine": bool(state["roi_refine"]),
                   "roi_refine_active": pipeline == "fomo_roi",
                   "temporal": bool(state["temporal"]),
                   "color_rejected": getattr(detector, "last_rejected", 0),
                   "temporal_window": temporal_filter.window,
                   "temporal_min_hits": temporal_filter.min_hits}
            if seq % 30 == 0 or viewer.frames == 0:    # new viewers get it at once
                hdr["cam"] = cam_info
                hdr["mem"] = gc.mem_free()
            hdr.update(replies)
            try:
                viewer.send(hdr, camlib.jpeg_bytes(img, q))
            except OSError as e:    # stalled or gone: drop the viewer, keep driving
                viewer = drop_viewer(viewer, illum, e)

        seq += 1
        now = time.ticks_ms()
        dt = time.ticks_diff(now, t_prev)
        t_prev = now
        if dt > 0:
            fps = 0.9 * fps + 0.1 * (1000.0 / dt)
        if seq % 10 == 0:
            led.toggle()
            gc.collect()


def drop_viewer(viewer, illum, reason):
    """Viewer left.  Auto keeps running; manual driving stops (no operator)."""
    print("# viewer gone:", reason)
    viewer.close()
    if state["mode"] != "auto":
        vehicle_stop()
    if state["illum"] != ILLUM_MODE:
        state["illum"] = ILLUM_MODE
        illum.set(False)
    return None


def main():
    illum = camlib.Illuminator(ILLUM_PIN)
    illum.set(LOCK_WITH_ILLUM and illum.available())
    cam = camlib.Camera(FRAMESIZE)          # auto exposure settles here
    errs = []
    if LOCK_CAMERA:
        exp0, _, _ = cam.state()
        exp_lock = camlib.flicker_safe_us(exp0, MAINS_HZ) if (FLICKER_SAFE and exp0) else None
        errs = cam.lock(exposure_us=exp_lock)
    detector = tinyml_roi.create_detector(detection_cfg)
    color_detector = tinyml_roi.ColorDemoDetector(
        detection_cfg.DEMO_LAB_THRESHOLDS, detection_cfg.DEMO_MIN_PIXELS)
    temporal_filter = tinyml_roi.TemporalConsensus(
        getattr(detection_cfg, "TEMPORAL_WINDOW", 5),
        getattr(detection_cfg, "TEMPORAL_MIN_HITS", 3),
        getattr(detection_cfg, "TEMPORAL_MAX_DISTANCE_PX", 32))
    detector_info = detector.describe()
    print("# detector", detector_info)
    illum.set(False)
    exp, gain, wb = cam.state()
    cam_info = {"locked": LOCK_CAMERA, "exp_us": exp, "gain_db": gain,
                "wb": list(wb) if wb else None, "lock_errors": errs,
                "illum_pin": ILLUM_PIN if illum.available() else None,
                "detector": detector_info}
    tof = camlib.open_tof()
    vehicle_open()
    vehicle_signal(approach_control.STOP, force=True)
    net = Network()
    net.start()
    led.set(True)
    print("# running: mode=%s camera=%s" % (state["mode"], cam_info))
    try:
        run(cam, tof, cam_info, illum, detector, color_detector, temporal_filter, net)
    finally:
        vehicle_stop()            # crash or Ctrl-C: leave the vehicle stopped
        illum.set(False)


main()
