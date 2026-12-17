"""board_versions/v4/main.py with the phone app attached.

The v4 driving loop must not change when app_http.py / wifi_config.py are on
the board: the app runs after the frame's UART signal went out, never sends
on the UART, and any app error only turns the app off.  Board-only modules
(camera, network) are replaced with small stand-ins; app_http is the real one.
"""
import importlib.util
import json
import select
import socket
import sys
import time
import types
import urllib.request
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BOARD = ROOT / "board_versions" / "v4"
sys.path.insert(0, str(Path(__file__).parent))
import board_shim  # noqa: F401,E402  (time.ticks_ms / ticks_diff, and poll() on Windows)

JPEG = b"\xff\xd8v4\xff\xd9"


class FakeWlan:
    def __init__(self, mode):
        self.mode = mode
        self.connected = mode == "ap"
        self.connects = []
        self.configured = None

    def active(self, on):
        self.on = on

    def connect(self, ssid, key):
        self.connects.append((ssid, key))

    def config(self, **kw):
        self.configured = kw

    def isconnected(self):
        return self.connected

    def ipconfig(self, what):
        return ("127.0.0.1", "255.255.255.0")


class FakeNetwork(types.ModuleType):
    STA_IF, AP_IF = 0, 1

    def __init__(self):
        super().__init__("network")
        self.made = []

    def WLAN(self, iface):
        w = FakeWlan("ap" if iface == self.AP_IF else "sta")
        self.made.append(w)
        return w


def load_v4(with_app=True, wifi_mode="sta"):
    """Import board_versions/v4/main.py as a fresh module with board stand-ins."""
    for name in ("camlib", "tinyml_roi", "approach_control", "detection_config",
                 "app_http", "wifi_config", "network", "v4_main"):
        sys.modules.pop(name, None)
    cam = types.ModuleType("camlib")
    cam.jpeg_bytes = lambda img, q=50: bytearray(JPEG)
    cam.tof_read = lambda tof: 123
    cam.open_tof = lambda: object()
    sys.modules["camlib"] = cam
    sys.modules["tinyml_roi"] = types.ModuleType("tinyml_roi")
    net = FakeNetwork()
    sys.modules["network"] = net
    sys.path.insert(0, str(BOARD))
    try:
        if with_app:
            conf = types.ModuleType("wifi_config")
            conf.WIFI_MODE, conf.WIFI_SSID, conf.WIFI_PASS = wifi_mode, "hotspot", "pw123456"
            conf.AP_SSID, conf.AP_PASS = "nicla-cam", "nicla1234"
            sys.modules["wifi_config"] = conf
            import app_http
            app_http.camlib = cam
        else:
            sys.modules["app_http"] = None       # "import app_http" -> ImportError
        spec = importlib.util.spec_from_file_location("v4_main", BOARD / "main.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        sys.path.remove(str(BOARD))
    return mod, net


class Img:
    def width(self):
        return 320

    def height(self):
        return 240


class Uart:
    def __init__(self):
        self.out = b""

    def write(self, b):
        self.out += b


class Steer:
    def status(self):
        return {"phase": "track", "sig": 3}


def robot_with(mod, sig, dets):
    r = types.SimpleNamespace(dets=dets, sig=sig, steer=Steer())
    return r


def v4_stool(conf=0.9):
    # v4 targets carry a non-JSON "region" object; the app must not choke on it
    return [{"cls": "stool", "conf": conf, "cx": 160, "cy": 200, "bbox": [140, 180, 40, 40],
             "px": 900, "region": object()}]


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def test_without_app_files_driving_code_is_unchanged():
    mod, _ = load_v4(with_app=False)
    assert mod.open_app() == (None, None)


def test_sta_joins_in_background_and_retries():
    mod, net = load_v4(wifi_mode="sta")
    link, app = mod.open_app()
    assert app is not None and net.made[0].connects == [("hotspot", "pw123456")]
    link.keep_alive(link.tried_ms + 100)               # too soon: no retry
    assert len(net.made[0].connects) == 1
    link.keep_alive(link.tried_ms + link.RETRY_MS + 1)  # still down: retry once
    assert len(net.made[0].connects) == 2
    net.made[0].connected = True
    link.keep_alive(link.tried_ms + 2 * link.RETRY_MS + 2)
    assert len(net.made[0].connects) == 2               # up: nothing to do
    assert link.ip == "127.0.0.1"


def test_ap_mode_configures_access_point():
    mod, net = load_v4(wifi_mode="ap")
    link, app = mod.open_app()
    assert app is not None and net.made[0].configured == {"ssid": "nicla-cam", "key": "nicla1234"}


def test_app_never_touches_the_vehicle_uart():
    mod, net = load_v4()
    uart = Uart()
    sender = mod.SignalSender(uart)
    link, app = mod.open_app()
    app.port = free_port()
    net.made[0].connected = True
    monitor = types.SimpleNamespace(tof=object())
    img = Img()
    expected = b""
    t = 0
    for seq, sig in enumerate([0, 3, 3, 1, 3, 5, 5, 5, 5, 5, 5, 0]):
        sender.send(sig, t)
        if sender.last_ms == t:
            expected += b"%d\n" % sig
        assert mod.app_step(link, app, img, robot_with(mod, sig, v4_stool()), monitor, t, 8.0, seq)
        t += 150
    assert uart.out == expected
    app.srv.close()


def test_status_is_served_with_v4_targets():
    mod, net = load_v4()
    link, app = mod.open_app()
    app.port = free_port()
    net.made[0].connected = True
    monitor = types.SimpleNamespace(tof=object())
    img = Img()
    stop = False
    import threading

    def loop():
        seq = 0
        while not stop:
            mod.app_step(link, app, img, robot_with(mod, 5, v4_stool()), monitor,
                         int(time.time() * 1000), 8.0, seq)
            seq += 1
            time.sleep(0.01)

    th = threading.Thread(target=loop, daemon=True)
    th.start()
    time.sleep(0.3)
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/status" % app.port, timeout=5) as r:
            s = json.loads(r.read())
        assert s["signal"] == 5 and s["tof_mm"] == 123 and s["phase"] == "track"
        assert s["stool"]["count"] == 1 and s["stool"]["area_px"] == 900
        assert s["confirm"]["phase"] == "open"           # steady arrival -> one record
        with urllib.request.urlopen("http://127.0.0.1:%d/api/events" % app.port, timeout=5) as r:
            assert len(json.loads(r.read())) == 1
    finally:
        stop = True
        th.join(2)
        app.srv.close()


def test_an_app_error_turns_only_the_app_off():
    mod, _ = load_v4()
    link, app = mod.open_app()

    def boom(*a, **k):
        raise RuntimeError("socket gone")

    app.update = boom
    monitor = types.SimpleNamespace(tof=None)
    assert mod.app_step(link, app, Img(), robot_with(mod, 3, []), monitor, 0, 8.0, 0) is False


class DrawImg(Img):
    def __init__(self):
        self.drawn = []

    def draw_rectangle(self, *a, **k):
        self.drawn.append(("rect", a, k.get("color")))

    def draw_string(self, *a, **k):
        self.drawn.append(("text", a, k.get("color")))


def test_live_stream_sends_frames_with_overlay_and_keeps_uart_unchanged():
    mod, net = load_v4()
    import app_http
    uart = Uart()
    sender = mod.SignalSender(uart)
    link, app = mod.open_app()
    app.port = free_port()
    net.made[0].connected = True
    monitor = types.SimpleNamespace(tof=None)
    cands = [{"cls": "stool", "conf": 0.83, "fomo_bbox": [150, 190, 16, 16]}]
    robot = robot_with(mod, 3, v4_stool())
    robot.roller = types.SimpleNamespace(candidates=cands)
    img = DrawImg()
    mod.app_step(link, app, img, robot, monitor, 0, 8.0, 0)   # opens the server
    viewer = socket.create_connection(("127.0.0.1", app.port), timeout=5)
    viewer.sendall(b"GET /live HTTP/1.1\r\nHost: x\r\n\r\n")
    expected, got, t = b"", b"", 0
    for seq in range(1, 12):
        sender.send(3, t)
        if sender.last_ms == t:
            expected += b"3\n"
        assert mod.app_step(link, app, img, robot, monitor, t, 8.0, seq)
        t += 150
    viewer.settimeout(1)
    try:
        while True:
            chunk = viewer.recv(65536)
            if not chunk:
                break
            got += chunk
    except socket.timeout:
        pass
    assert b"multipart/x-mixed-replace; boundary=frame" in got
    assert got.count(b"Content-Type: image/jpeg") >= 4 and JPEG in got
    colors = {c for kind, _, c in img.drawn if kind == "rect"}
    assert app_http.CAND_COLOR in colors and app_http.TARGET_COLOR in colors
    assert uart.out == expected
    viewer.close()
    # a viewer that went away is dropped without turning the app off
    for seq in range(12, 20):
        assert mod.app_step(link, app, img, robot, monitor, t, 8.0, seq)
    assert app.live is None
    app.srv.close()


def test_view_page_is_served():
    mod, net = load_v4()
    link, app = mod.open_app()
    app.port = free_port()
    net.made[0].connected = True
    monitor = types.SimpleNamespace(tof=None)
    import threading
    stop = False

    def loop():
        seq = 0
        while not stop:
            mod.app_step(link, app, Img(), robot_with(mod, 0, []), monitor,
                         int(time.time() * 1000), 8.0, seq)
            seq += 1
            time.sleep(0.01)

    th = threading.Thread(target=loop, daemon=True)
    th.start()
    time.sleep(0.2)
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/view" % app.port, timeout=5) as r:
            assert b"src='/live'" in r.read()
    finally:
        stop = True
        th.join(2)
        app.srv.close()


def test_sta_turns_wifi_power_save_off():
    mod, net = load_v4(wifi_mode="sta")
    mod.open_app()
    assert net.made[0].configured == {"pm": 0xA11140}


def test_idle_preconnect_does_not_block_a_real_request():
    mod, net = load_v4()
    link, app = mod.open_app()
    app.port = free_port()
    net.made[0].connected = True
    monitor = types.SimpleNamespace(tof=None)
    import threading
    stop = False

    def loop():
        seq = 0
        while not stop:
            mod.app_step(link, app, Img(), robot_with(mod, 0, []), monitor,
                         int(time.time() * 1000), 8.0, seq)
            seq += 1
            time.sleep(0.12)                       # ~8 fps camera loop

    th = threading.Thread(target=loop, daemon=True)
    th.start()
    time.sleep(0.2)
    idle = [socket.create_connection(("127.0.0.1", app.port)) for _ in range(2)]
    try:
        t0 = time.time()
        with urllib.request.urlopen("http://127.0.0.1:%d/api/status" % app.port, timeout=5) as r:
            assert r.status == 200
        assert time.time() - t0 < 1.0
    finally:
        for s in idle:
            s.close()
        stop = True
        th.join(2)
        app.srv.close()


def test_event_is_recorded_on_detection_without_arrival():
    mod, net = load_v4()
    import app_http
    app = app_http.AppHTTP(types.SimpleNamespace(wlan=None))
    stool = v4_stool()
    for seq in range(app_http.CONFIRM_FRAMES):
        app.update(Img(), stool, 3, "auto", None, None, 8.0, seq)   # driving forward, not arrived
    assert len(app.events) == 1 and app.events[0]["status"] == "confirmed"
    # the same stool seen on later frames does not make a second record
    for seq in range(10):
        app.update(Img(), stool, 3, "auto", None, None, 8.0, 100 + seq)
    assert len(app.events) == 1


def test_event_photos_survive_a_slow_phone_and_are_kept_per_event(monkeypatch):
    mod, net = load_v4()
    import app_http
    monkeypatch.setattr(app_http, "REOPEN_MS", 0)    # the board clock is real time here
    big = JPEG + bytes(12000)
    mod.camlib.jpeg_bytes = lambda img, q=50: bytearray(big)
    app_http.camlib.jpeg_bytes = mod.camlib.jpeg_bytes
    link, app = mod.open_app()
    app.port = free_port()
    net.made[0].connected = True
    monitor = types.SimpleNamespace(tof=None)
    robot = robot_with(mod, 3, v4_stool())
    robot.roller = types.SimpleNamespace(candidates=[])
    # two separate events: stool, gone, stool again
    seq = 0
    for frames in (app_http.CONFIRM_FRAMES, ):
        for _ in range(frames):
            mod.app_step(link, app, Img(), robot, monitor, seq * 120, 8.0, seq); seq += 1
    gone = robot_with(mod, 0, [])
    gone.roller = types.SimpleNamespace(candidates=[])
    for _ in range(app_http.CLEAR_FRAMES + 1):
        mod.app_step(link, app, Img(), gone, monitor, seq * 120, 8.0, seq); seq += 1
    t_far = seq * 120 + app_http.REOPEN_MS + 1000
    for _ in range(app_http.CONFIRM_FRAMES):
        mod.app_step(link, app, Img(), robot, monitor, t_far, 8.0, seq); seq += 1; t_far += 120
    assert [e["id"] for e in app.events] == [1, 2]
    assert [e["id"] for e in app.status["recent"]] == [1, 2]
    assert set(app.photos) == {1, 2} and app.photos[1][1] is not None   # after-photo of #1 kept
    import threading
    stop = False

    def loop():
        n = seq
        while not stop:
            mod.app_step(link, app, Img(), robot, monitor, int(time.time() * 1000), 8.0, n)
            n += 1
            time.sleep(0.12)                       # ~8 fps camera loop

    th = threading.Thread(target=loop, daemon=True)
    th.start()
    try:
        # a slow phone: read the first event photo a little at a time
        s = socket.create_connection(("127.0.0.1", app.port), timeout=10)
        s.sendall(b"GET /api/event.jpg?id=1 HTTP/1.1\r\nHost: x\r\n\r\n")
        got = b""
        while True:
            time.sleep(0.05)
            chunk = s.recv(1500)
            if not chunk:
                break
            got += chunk
        s.close()
        head, _, body = got.partition(b"\r\n\r\n")
        assert b"200 OK" in head and body == big
        with urllib.request.urlopen("http://127.0.0.1:%d/api/event.jpg?id=2" % app.port, timeout=5) as r:
            assert r.read() == big
        with urllib.request.urlopen("http://127.0.0.1:%d/api/event_after.jpg?id=1" % app.port, timeout=5) as r:
            assert r.read() == big
        try:
            urllib.request.urlopen("http://127.0.0.1:%d/api/event.jpg?id=99" % app.port, timeout=5)
            assert False
        except urllib.error.HTTPError as e:
            assert e.code == 404
    finally:
        stop = True
        th.join(2)
        app.srv.close()
