# app_http.py - small HTTP endpoint so a phone/laptop browser app can read the
# Nicla's latest detection numbers and camera frame over Wi-Fi.
#
# The TCP viewer protocol on port 5005 (nvproto) cannot be opened from a web
# page, so this module adds plain HTTP on APP_PORT next to it:
#
#   GET /                 -> app.html from the board drive (if copied there)
#   GET /api/status       -> JSON: latest detections, vehicle signal, ToF, events
#   GET /api/snapshot.jpg -> JPEG of the most recent frame
#   GET /api/events       -> confirmed events (newest last) with their status
#   GET /api/event.jpg    -> JPEG of the newest event when it was confirmed
#   GET /api/event_after.jpg -> JPEG once that stool stayed gone (after pickup)
#
# An event is written only after CONFIRM_FRAMES consecutive arrived frames with
# a confident, steady detection (see the settings below), so one false
# detection cannot create a health record.
#
# Every response carries Access-Control-Allow-Origin: * so an app page opened
# from another origin (a laptop file, a dev server) can also read it.
#
# poll() is called once per camera frame from stream_server.run().  It never
# waits for a client: with nothing pending it returns after one poll(0).  A
# request that is pending is answered at once with short socket timeouts, so
# the control loop is delayed only while a request is actually being served.
# The wet-floor (urine) region model lives on another branch; its fields stay
# null until that pipeline is merged into the main loop.

import json
import socket
import select
import time
import gc

try:
    import camlib
except ImportError:          # host-side tests inject a stub
    camlib = None

APP_PORT = 8080
APP_FILE = "app.html"
CLIENT_TIMEOUT_S = 0.3
SNAPSHOT_Q = 40
EVENT_Q = 60
MAX_EVENTS = 20
ARRIVED = 5
CHUNK = 1024

# --- event confirmation (false-positive guard) -------------------------------
# Detections already pass the temporal filter (3 of 5 frames) and the vehicle
# only sends 5 after the target sat in the goal zone for 3 tracked frames.  A
# record is written only after all of these also hold:
CONFIRM_FRAMES = 5       # consecutive frames: signal 5 + stool seen
CONFIRM_MIN_CONF = 0.70  # every one of those frames at or above this confidence
CONFIRM_MAX_JUMP = 24    # px; the stool centre may not jump between frames
CLEAR_FRAMES = 15        # after a record: frames with no stool -> "cleared" + after photo
OPEN_TIMEOUT_MS = 60000  # still visible this long after the record -> "not_cleared"
REOPEN_MS = 8000         # confirmed again this soon after "cleared" -> same stool (retry), no new record


_CORS = ("Access-Control-Allow-Origin: *\r\n"
         "Access-Control-Allow-Methods: GET, OPTIONS\r\n"
         "Access-Control-Allow-Headers: *\r\n"
         "Access-Control-Allow-Private-Network: true\r\n"
         "Cache-Control: no-store\r\n")


def _ticks():
    try:
        return time.ticks_ms()
    except AttributeError:
        return int(time.time() * 1000)


def _elapsed(now, then):
    try:
        return time.ticks_diff(now, then)     # wraps correctly on the board
    except AttributeError:
        return now - then


class AppHTTP:
    def __init__(self, net, port=APP_PORT):
        self.net = net
        self.port = port
        self.srv = None
        self.poller = None
        self.status = {"ready": False}
        self.events = []             # newest last, see _open_event()
        self.event_jpg = None        # photo of the newest event when it was confirmed
        self.after_jpg = None        # photo once the newest event was cleared
        self.event_id = 0
        self.requests = 0
        # confirmation state: "idle" -> "confirming" -> "open" -> "idle"
        self.phase = "idle"
        self.hits = []               # per-frame (conf, cx, cy, area) while confirming
        self.missing = 0             # frames without stool while an event is open
        self.opened_ms = 0

    # ------------------------------------------------------------- server
    def _open(self):
        wlan = getattr(self.net, "wlan", None)
        if wlan is None or not wlan.isconnected():
            return False
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(socket.getaddrinfo("0.0.0.0", self.port)[0][-1])
        srv.listen(2)
        self.srv = srv
        self.poller = select.poll()
        self.poller.register(srv, select.POLLIN)
        print("# app http ready: http://%s:%d/" % (getattr(self.net, "ip", "?"), self.port))
        return True

    # ------------------------------------------------------------- state
    def update(self, img, dets, signal, mode, steer, tof_mm, fps, seq, illum_led=None):
        """Record this frame's numbers; save an event when the vehicle arrives."""
        stool = [d for d in dets if d.get("cls") in ("stool", "blob")]
        urine = [d for d in dets if d.get("cls") == "urine"]
        best = max(stool, key=lambda d: d.get("conf", 0)) if stool else None
        area = None
        if best is not None:
            bb = best.get("bbox")
            area = best.get("px") or (bb[2] * bb[3] if bb else None)
        self.status = {
            "ready": True, "seq": seq, "ms": _ticks(), "fps": fps,
            "mode": mode, "signal": signal,
            "phase": steer.get("phase") if steer else None,
            "tof_mm": tof_mm,
            "w": img.width(), "h": img.height(),
            "stool": {"count": len(stool),
                      "conf": best.get("conf") if best else None,
                      "bbox": best.get("bbox") if best else None,
                      "area_px": area,
                      "grade": best.get("grade") if best else None},
            "urine": {"count": len(urine) if urine else None,
                      "area_px": sum(d.get("px", 0) for d in urine) if urine else None},
            "events": len(self.events),
        }
        self._confirm(img, signal, best, area, tof_mm)
        self.status["last_event"] = self.events[-1] if self.events else None
        self.status["confirm"] = {"phase": self.phase, "hits": len(self.hits),
                                  "need": CONFIRM_FRAMES}

    def _center(self, d):
        if "cx" in d:
            return d["cx"], d["cy"]
        bb = d.get("bbox") or [0, 0, 0, 0]
        return bb[0] + bb[2] // 2, bb[1] + bb[3] // 2

    def _jpeg(self, img):
        try:
            return bytes(camlib.jpeg_bytes(img, EVENT_Q))
        except Exception as e:
            print("# app event jpeg failed:", e)
            return None

    def _confirm(self, img, signal, best, area, tof_mm):
        now = _ticks()
        if self.phase == "open":
            ev = self.events[-1]
            if best is None:
                self.missing += 1
                if self.missing >= CLEAR_FRAMES:      # stool gone and stays gone
                    ev["status"] = "cleared"
                    ev["cleared_ms"] = now
                    self.after_jpg = self._jpeg(img)
                    self.phase = "idle"
            else:
                self.missing = 0
                if _elapsed(now, self.opened_ms) > OPEN_TIMEOUT_MS:
                    ev["status"] = "not_cleared"      # retries failed or the vehicle gave up
                    self.phase = "idle"
            return
        ok = (signal == ARRIVED and best is not None
              and (best.get("conf") or 0) >= CONFIRM_MIN_CONF)
        if ok and self.hits:
            cx, cy = self._center(best)
            px, py = self.hits[-1][1], self.hits[-1][2]
            ok = abs(cx - px) <= CONFIRM_MAX_JUMP and abs(cy - py) <= CONFIRM_MAX_JUMP
        if not ok:
            self.hits = []                            # any break starts the count again
            self.phase = "idle"
            return
        cx, cy = self._center(best)
        self.hits.append((best.get("conf") or 0, cx, cy, area))
        self.phase = "confirming"
        if len(self.hits) >= CONFIRM_FRAMES:
            self._open_event(img, best, tof_mm, now)

    def _open_event(self, img, best, tof_mm, now):
        confs = [h[0] for h in self.hits]
        last = self.events[-1] if self.events else None
        if (last is not None and last["status"] == "cleared"
                and _elapsed(now, last["cleared_ms"]) < REOPEN_MS):
            # the "cleared" stool was only hidden (roller pass, retry): reopen it
            last["status"] = "confirmed"
            last["retries"] = last.get("retries", 0) + 1
            del last["cleared_ms"]
            self.after_jpg = None
            self.hits = []
            self.missing = 0
            self.phase = "open"
            return
        self.event_id += 1
        ev = {"id": self.event_id, "ms": now, "cls": best.get("cls"),
              "conf": round(sum(confs) / len(confs), 3), "conf_min": round(min(confs), 3),
              "frames": len(self.hits), "area_px": self.hits[-1][3], "tof_mm": tof_mm,
              "status": "confirmed", "retries": 0}
        self.events.append(ev)
        if len(self.events) > MAX_EVENTS:
            self.events.pop(0)
        self.event_jpg = self._jpeg(img)
        self.after_jpg = None
        self.hits = []
        self.missing = 0
        self.opened_ms = now
        self.phase = "open"

    # ------------------------------------------------------------- requests
    def poll(self, img):
        """Serve at most one pending request.  Never blocks when idle."""
        try:
            if self.srv is None and not self._open():
                return
            if not self.poller.poll(0):
                return
            client, _ = self.srv.accept()
        except Exception as e:
            print("# app http error:", e)
            return
        try:
            client.settimeout(CLIENT_TIMEOUT_S)
            req = client.recv(1024)
            line = req.split(b"\r\n", 1)[0].decode() if req else ""
            parts = line.split(" ")
            method = parts[0] if parts else ""
            path = parts[1].split("?", 1)[0] if len(parts) > 1 else "/"
            self.requests += 1
            if method == "OPTIONS":
                self._send(client, "204 No Content", "text/plain", b"")
            elif path == "/api/status":
                body = json.dumps(self.status).encode()
                self._send(client, "200 OK", "application/json", body)
            elif path == "/api/events":
                self._send(client, "200 OK", "application/json", json.dumps(self.events).encode())
            elif path == "/api/snapshot.jpg":
                jpg = bytes(camlib.jpeg_bytes(img, SNAPSHOT_Q))
                self._send(client, "200 OK", "image/jpeg", jpg)
            elif path in ("/api/event.jpg", "/api/event_after.jpg"):
                jpg = self.event_jpg if path == "/api/event.jpg" else self.after_jpg
                if jpg:
                    self._send(client, "200 OK", "image/jpeg", jpg)
                else:
                    self._send(client, "404 Not Found", "text/plain", b"no photo yet")
            elif path in ("/", "/index.html", "/app.html"):
                self._send_file(client, APP_FILE)
            else:
                self._send(client, "404 Not Found", "text/plain", b"not found")
        except Exception as e:
            print("# app request failed:", e)
        finally:
            try:
                client.close()
            except Exception:
                pass
            gc.collect()

    def _send(self, client, status, ctype, body):
        head = ("HTTP/1.1 %s\r\nContent-Type: %s\r\nContent-Length: %d\r\n%s"
                "Connection: close\r\n\r\n" % (status, ctype, len(body), _CORS))
        client.sendall(head.encode())
        for i in range(0, len(body), CHUNK):
            client.sendall(body[i:i + CHUNK])

    def _send_file(self, client, name):
        try:
            f = open(name, "rb")
        except OSError:
            self._send(client, "404 Not Found", "text/plain",
                       b"app.html is not on the board drive")
            return
        try:
            f.seek(0, 2)
            size = f.tell()
            f.seek(0)
            head = ("HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\n"
                    "Content-Length: %d\r\n%sConnection: close\r\n\r\n" % (size, _CORS))
            client.sendall(head.encode())
            while True:
                b = f.read(CHUNK)
                if not b:
                    break
                client.sendall(b)
        finally:
            f.close()
