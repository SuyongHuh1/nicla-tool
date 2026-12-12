"""Host-side tests for nicla/app_http.py (the phone app's HTTP endpoint).

A stub camera and Wi-Fi link stand in for the board; the real module answers
real HTTP requests on a local port.  This checks routing, JSON shape, CORS
headers and arrival events - not Wi-Fi or firmware behaviour.
"""
import json
import os
import select
import socket
import sys
import threading
import time
import types
import urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "nicla"))
sys.path.insert(0, os.path.dirname(__file__))
if not hasattr(select, "poll"):          # Windows CPython: reuse the board shim's poll()
    import board_shim  # noqa: F401

import app_http  # noqa: E402

JPEG = b"\xff\xd8fake-jpeg\xff\xd9"


class _Wlan:
    def isconnected(self):
        return True


class _Net:
    wlan = _Wlan()
    ip = "127.0.0.1"
    enabled = True


class _Img:
    def width(self):
        return 320

    def height(self):
        return 240


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _serve(app, stop, frames):
    img = _Img()
    seq = 0
    while not stop.is_set():
        sig, dets = frames(seq)
        app.update(img, dets, sig, "auto", {"phase": "track"}, 87, 9.5, seq)
        app.poll(img)
        seq += 1
        time.sleep(0.01)


def _get(port, path, method="GET"):
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path), method=method)
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.status, dict(r.headers), r.read()


def _run(frames, tmp_path=None):
    app_http.camlib = types.SimpleNamespace(jpeg_bytes=lambda img, q=50: bytearray(JPEG))
    if tmp_path is not None:
        page = tmp_path / "app.html"
        page.write_text("<!doctype html><title>app</title>", encoding="utf-8")
        app_http.APP_FILE = str(page)
    port = _free_port()
    app = app_http.AppHTTP(_Net(), port=port)
    stop = threading.Event()
    t = threading.Thread(target=_serve, args=(app, stop, frames), daemon=True)
    t.start()
    time.sleep(0.2)
    return app, port, stop, t


def test_status_snapshot_and_cors(tmp_path):
    stool = [{"cls": "stool", "conf": 0.9, "bbox": [10, 20, 30, 40], "cx": 25, "cy": 40}]
    app, port, stop, t = _run(lambda seq: (3, stool), tmp_path)
    try:
        code, headers, body = _get(port, "/api/status")
        s = json.loads(body)
        assert code == 200
        assert headers["Access-Control-Allow-Origin"] == "*"
        assert s["ready"] and s["signal"] == 3
        assert s["stool"]["count"] == 1 and s["stool"]["area_px"] == 1200
        assert s["urine"]["count"] is None       # wet pipeline not merged yet
        code, headers, body = _get(port, "/api/snapshot.jpg")
        assert code == 200 and headers["Content-Type"] == "image/jpeg" and body == JPEG
        code, headers, _ = _get(port, "/api/status", method="OPTIONS")
        assert code == 204 and headers["Access-Control-Allow-Origin"] == "*"
        code, _, body = _get(port, "/")
        assert code == 200 and b"<title>app</title>" in body
    finally:
        stop.set()
        t.join(2)
        app.srv.close()


def test_arrival_records_one_event_with_image():
    stool = [{"cls": "stool", "conf": 0.8, "bbox": [0, 0, 10, 10], "px": 77}]
    # approach for 30 frames, then stay "arrived" (signal 5)
    app, port, stop, t = _run(lambda seq: (3 if seq < 30 else 5, stool))
    try:
        time.sleep(0.8)
        _, _, body = _get(port, "/api/events")
        events = json.loads(body)
        assert len(events) == 1                   # held arrival counts once
        assert events[0]["area_px"] == 77 and events[0]["conf"] == 0.8
        code, _, body = _get(port, "/api/event.jpg")
        assert code == 200 and body == JPEG
    finally:
        stop.set()
        t.join(2)
        app.srv.close()


def test_no_event_without_detection():
    app, port, stop, t = _run(lambda seq: (5, []))
    try:
        time.sleep(0.3)
        _, _, body = _get(port, "/api/events")
        assert json.loads(body) == []
        try:
            _get(port, "/api/event.jpg")
            assert False, "expected 404"
        except urllib.error.HTTPError as e:
            assert e.code == 404
    finally:
        stop.set()
        t.join(2)
        app.srv.close()
