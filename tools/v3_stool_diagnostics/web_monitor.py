"""Serve the local dashboard and the latest complete v3 USB frame."""

import base64
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from threading import Lock, Thread
import time
from urllib.parse import parse_qs, urlsplit


DIST = Path(__file__).resolve().parents[2] / "sites" / "nicla-cleaner-landscape" / "dist"
ROLLIE_PAW = DIST.parents[1] / "rollie-paw-v4"
FRAME_TIMEOUT = 1.5


class V3WebMonitor:
    def __init__(self, port, vehicle=None):
        self.port = port
        self.vehicle = vehicle
        self._lock = Lock()
        self._frame = None
        self._version = 0

    def __enter__(self):
        monitor = self

        class Handler(SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=str(DIST), **kwargs)

            def do_GET(self):
                request = urlsplit(self.path)
                if request.path.startswith("/rollie-paw/"):
                    self.directory = str(ROLLIE_PAW)
                    self.path = self.path.removeprefix("/rollie-paw")
                    return super().do_GET()
                if request.path == "/api/vehicle/state":
                    state = monitor.vehicle.snapshot() if monitor.vehicle else {"configured": False}
                    payload = json.dumps(state).encode("utf-8")
                elif request.path == "/api/v3/frame":
                    after = parse_qs(request.query).get("after", [None])[0]
                    payload = monitor.get_frame(after)
                else:
                    return super().do_GET()
                self.send_response(200 if payload is not None else 204)
                self.send_header("Cache-Control", "no-store")
                if payload is not None:
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                if payload is not None:
                    try:
                        self.wfile.write(payload)
                    except ConnectionError:
                        pass

            def log_message(self, *args):
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self._thread = Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        print(f"v3 dashboard http://127.0.0.1:{self._server.server_port}/?live=1", flush=True)
        print(f"Rollie Paw http://127.0.0.1:{self._server.server_port}/rollie-paw/iphone.html?live=1", flush=True)
        return self

    def __exit__(self, *_exc):
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()

    def publish(self, header, jpeg):
        payload = {key: header.get(key) for key in ("seq", "w", "h", "fps", "sig", "steer", "selected", "tof_mm",
                                                   "roller_contact")}
        detections = header.get("confirmed", header.get("det", header.get("selected", [])))
        kinds = {item.get("cls") for item in detections}
        payload["target_kinds"] = [kind for kind in ("stool", "urine") if kind in kinds]
        if "confirmed" in header:
            payload["selected"] = header["confirmed"][:1]
            payload["diagnostic"] = True
        self._version += 1
        payload.update(connected=True, version=self._version, jpeg=base64.b64encode(jpeg).decode("ascii"))
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        with self._lock:
            self._frame = self._version, time.monotonic(), body

    def get_frame(self, after):
        with self._lock:
            frame = self._frame
        if frame is None or time.monotonic() - frame[1] > FRAME_TIMEOUT:
            return b'{"connected":false}'
        if after == str(frame[0]):
            return None
        return frame[2]

    def clear(self):
        with self._lock:
            self._frame = None
