# stream_server.py - Wi-Fi camera stream + detection results + command channel.
#
# The laptop runs laptop/viewer.py, which connects to TCP port 5005, shows the
# video with detection overlays, records, and sends keyboard commands back.
# Protocol: see nicla/nvproto.py and docs/protocol.md.
#
# Files that must be on the board drive: main.py (this file), camlib.py,
# nvproto.py, tinyml_roi.py, approach_control.py, detection_config.py, labels.txt and wifi_config.py.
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
    raise SystemExit("wifi_config.py missing: copy wifi_config_example.py to the board as wifi_config.py")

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
# Vehicle UART.  On Nicla Vision with OpenMV firmware this is UART(4) on PB8/PB9
# (J2 pins 1/2, the pins Arduino's pinout labels as I2C SCL/SDA).  Check which
# of the two is TX on your firmware's pinout.  The ToF sensor uses the internal
# I2C(2), so there is no conflict.  Header pins are 3.3 V.
VEHICLE_UART_ID = 4         # None = record only, nothing sent
VEHICLE_BAUD = 115200
SIGNAL_RESEND_MS = 100      # repeat the current signal so a vehicle-side
                            # watchdog (stop after ~0.5 s silence) stays fed
AUTO_PIPELINES = ("fomo_roi", "fomo_only")   # auto refuses the colour demo
# Signals are sent from the same loop that streams JPEG over Wi-Fi, so a slow
# send delays the next signal (the vehicle stops after 0.5 s of silence).
# Smaller frames in auto mode keep that loop short.
AUTO_JPEG_Q_MAX = 30
MODES = ("manual", "assist", "auto")
ILLUM_MODES = ("off", "on", "alt")
DETECTOR_VIEWS = ("fomo", "color_demo")
SETTABLE = ("jpeg_q", "tof_every", "blobs", "illum", "settle",
            "roi_refine", "temporal", "detector_view")
# -------------------------------------------------------------------------

led = camlib.Led("LED_BLUE")
state = {
    "mode": "manual",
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


def wifi_up():
    mode = getattr(cfg, "WIFI_MODE", "sta")
    if mode == "ap":
        wlan = network.WLAN(network.AP_IF)
        # OpenMV 4.3.x used ``essid/password`` while newer MicroPython WLAN
        # builds use ``ssid/key``.  Nicla boards in the field can have either
        # firmware, so keep both spellings instead of forcing a firmware flash.
        try:
            wlan.config(ssid=cfg.AP_SSID, key=cfg.AP_PASS)
        except (TypeError, ValueError):
            wlan.config(essid=cfg.AP_SSID, password=cfg.AP_PASS)
        wlan.active(True)
    else:
        wlan = network.WLAN(network.STA_IF)
        wlan.active(True)
        wlan.connect(cfg.WIFI_SSID, cfg.WIFI_PASS)
        t0 = time.ticks_ms()
        while not wlan.isconnected():
            led.toggle()
            time.sleep_ms(250)
            if time.ticks_diff(time.ticks_ms(), t0) > 30000:
                raise SystemExit("Wi-Fi connect timeout (2.4 GHz WPA2-PSK only)")
    try:
        ip = wlan.ipconfig("addr4")[0]
    except Exception:
        ip = wlan.ifconfig()[0]
    return ip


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


def serve(client, cam, tof, cam_info, illum, detector, color_detector,
          temporal_filter):
    client.settimeout(3.0)
    poller = select.poll()
    poller.register(client, select.POLLIN)
    reader = nvproto.LineReader()
    seq = 0
    tof_mm = None
    fps = 0.0
    t_prev = time.ticks_ms()
    detection_signature = None
    while True:
        replies = {}
        for ev in poller.poll(0):
            flags = ev[1]
            if flags & (select.POLLHUP | select.POLLERR):
                raise OSError("client hung up")
            data = client.recv(512)
            if not data:
                raise OSError("client closed")
            for cmd in reader.feed(data):
                handle(cmd, replies)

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
        q = state["jpeg_q"]
        if state["mode"] == "auto":
            q = min(q, AUTO_JPEG_Q_MAX)
        jpg = camlib.jpeg_bytes(img, q)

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
               "temporal_window": temporal_filter.window,
               "temporal_min_hits": temporal_filter.min_hits}
        if seq % 30 == 0:
            hdr["cam"] = cam_info
            hdr["mem"] = gc.mem_free()
        hdr.update(replies)
        client.sendall(nvproto.pack_prefix(hdr, len(jpg)))
        client.sendall(jpg)

        seq += 1
        now = time.ticks_ms()
        dt = time.ticks_diff(now, t_prev)
        t_prev = now
        if dt > 0:
            fps = 0.9 * fps + 0.1 * (1000.0 / dt)
        if seq % 10 == 0:
            led.toggle()
            gc.collect()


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
    ip = wifi_up()
    led.set(True)

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(socket.getaddrinfo("0.0.0.0", PORT)[0][-1])
    srv.listen(1)
    while True:
        print("# stream_server ready: %s:%d  camera=%s" % (ip, PORT, cam_info))
        client, addr = srv.accept()
        print("# client", addr)
        try:
            serve(client, cam, tof, cam_info, illum, detector,
                  color_detector, temporal_filter)
        except OSError as e:
            print("# client gone:", e)
        except Exception as e:          # keep the server alive on unexpected bugs
            print("# error:", e)
        finally:
            vehicle_stop()        # safety: never keep driving without a viewer
            illum.set(False)
            try:
                client.close()
            except Exception:
                pass


main()
