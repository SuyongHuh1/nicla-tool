# app_http.py - small HTTP endpoint so a phone/laptop browser app can read the
# Nicla's latest detection numbers and camera frame over Wi-Fi.
#
# The TCP viewer protocol on port 5005 (nvproto) cannot be opened from a web
# page, so this module adds plain HTTP on APP_PORT next to it:
#
#   GET /                 -> app.html from the board drive (if copied there)
#   GET /api/status       -> JSON: latest detections, vehicle signal, ToF, events
#   GET /api/snapshot.jpg -> JPEG of the most recent frame
#   GET /live             -> MJPEG live stream with the detections drawn on it
#   GET /view             -> small page that shows /live and the vehicle signal
#   GET /api/events       -> confirmed events (newest last) with their status
#   GET /api/event.jpg    -> JPEG of the newest event when it was confirmed
#   GET /api/event_after.jpg -> JPEG once that stool stayed gone (after pickup)
#
# An event is written only after CONFIRM_FRAMES consecutive frames with a
# confident, steady, colour-confirmed detection (see the settings below), so
# one false detection cannot create a health record.  The vehicle does not
# have to arrive first unless CONFIRM_NEEDS_ARRIVED is set.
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
CLIENT_TIMEOUT_S = 0.3   # sending a response
RECV_TIMEOUT_S = 0.08    # waiting for the request line; idle browser preconnects are closed
MAX_REQ_PER_POLL = 4     # pending connections answered per camera frame
SNAPSHOT_Q = 40
EVENT_Q = 45
KEEP_PHOTOS = 3          # newest events whose photos stay on the board until fetched
SEND_NOW_MAX = 4096      # bodies up to this are sent at once; larger ones a piece per frame
OUT_MAX = 3              # large responses in flight at once
OUT_PIECE = 2048         # bytes tried per response per frame
OUT_DEADLINE_MS = 20000  # give up on a response the phone has not taken by then
RECENT_EVENTS = 5        # events listed in /api/status so the app can catch up
MAX_EVENTS = 20
ARRIVED = 5
CHUNK = 4096

# --- live view (MJPEG) -------------------------------------------------------
# One viewer at a time; a new /live request replaces the old one.  A live frame
# is sent after the frame's UART signal went out.  A viewer that does not take
# a frame within LIVE_TIMEOUT_S is dropped, so a slow phone cannot hold up
# driving for longer than that.
LIVE_Q = 35              # JPEG quality of live frames (QVGA ~6-10 KB)
LIVE_EVERY = 2           # send one live frame every N camera frames
LIVE_TIMEOUT_S = 0.25
LIVE_SIG = ("STOP", "LEFT", "RIGHT", "FORWARD", "BACK", "ARRIVED")
CAND_COLOR = (255, 200, 0)    # FOMO candidate (model only)
TARGET_COLOR = (0, 255, 0)    # target confirmed by colour + 3 of 5 frames
TEXT_COLOR = (255, 255, 255)
_BOUNDARY = "frame"
_WOULD_BLOCK = (11, 115, 119)   # EAGAIN, EINPROGRESS (MicroPython / lwIP)


def _query_int(target, key):
    """Integer value of key in the request target's query string, or None."""
    if "?" not in target:
        return None
    for pair in target.split("?", 1)[1].split("&"):
        k, _, v = pair.partition("=")
        if k == key:
            try:
                return int(v)
            except ValueError:
                return None
    return None

VIEW_HTML = (
    "<!doctype html><html><head><meta charset='utf-8'>"
    "<meta name='viewport' content='width=device-width,initial-scale=1'>"
    "<title>Nicla live</title></head>"
    "<body style='margin:0;background:#111;color:#eee;font:15px sans-serif'>"
    "<img src='/live' alt='live' style='width:100%;max-width:640px;display:block'>"
    "<p id='s' style='padding:8px 10px;margin:0;font-weight:bold'>connecting...</p>"
    "<p style='padding:0 10px;margin:0;color:#aaa;font-size:13px'>"
    "yellow box: model candidate (confidence %) / green box: stool confirmed by colour "
    "(this is what the vehicle drives to)</p>"
    "<script>var N=['STOP','LEFT','RIGHT','FORWARD','BACK','ARRIVED'];"
    "setInterval(function(){fetch('/api/status',{cache:'no-store'}).then(function(r){return r.json()})"
    ".then(function(s){document.getElementById('s').textContent='signal '+N[s.signal]+"
    "' | stool '+((s.stool||{}).count||0)+' | '+s.fps+' fps'}).catch(function(){})},1500)"
    "</script></body></html>")

# --- event confirmation (false-positive guard) -------------------------------
# Detections already pass the temporal filter (3 of 5 frames) and the vehicle
# only sends 5 after the target sat in the goal zone for 3 tracked frames.  A
# record is written only after all of these also hold:
CONFIRM_FRAMES = 2       # consecutive frames with a confirmed (green) stool
                         # (the green box itself already needs 3 of the last 5 frames)
CONFIRM_MIN_CONF = 0.60  # every one of those frames at or above this confidence
CONFIRM_MAX_JUMP = 40    # px; the stool centre may not jump between frames
CONFIRM_NEEDS_ARRIVED = False  # True: also require the vehicle's "arrived" signal (5)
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
        self.photos = {}             # event id -> [photo, after photo], newest KEEP_PHOTOS
        self.out = []                # large responses being sent a piece per frame
        self.event_id = 0
        self.requests = 0
        # confirmation state: "idle" -> "confirming" -> "open" -> "idle"
        self.phase = "idle"
        self.hits = []               # per-frame (conf, cx, cy, area) while confirming
        self.missing = 0             # frames without stool while an event is open
        self.opened_ms = 0
        self.dets = []               # this frame's confirmed targets (live overlay)
        self.cands = []              # this frame's raw FOMO candidates (live overlay)
        self.live = None             # socket of the live viewer, if any
        self.live_n = 0

    # ------------------------------------------------------------- server
    def _open(self):
        wlan = getattr(self.net, "wlan", None)
        if wlan is None or not wlan.isconnected():
            return False
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(socket.getaddrinfo("0.0.0.0", self.port)[0][-1])
        srv.listen(5)
        self.srv = srv
        self.poller = select.poll()
        self.poller.register(srv, select.POLLIN)
        print("# app http ready: http://%s:%d/" % (getattr(self.net, "ip", "?"), self.port))
        return True

    # ------------------------------------------------------------- state
    def update(self, img, dets, signal, mode, steer, tof_mm, fps, seq, illum_led=None,
               cands=None):
        """Record this frame's numbers; save an event when the vehicle arrives."""
        self.dets = dets or []
        self.cands = cands or []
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
        self.status["recent"] = self.events[-RECENT_EVENTS:]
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
                    if ev["id"] in self.photos:
                        self.photos[ev["id"]][1] = self.after_jpg
                    self.phase = "idle"
            else:
                self.missing = 0
                if _elapsed(now, self.opened_ms) > OPEN_TIMEOUT_MS:
                    ev["status"] = "not_cleared"      # retries failed or the vehicle gave up
                    self.phase = "idle"
            return
        ok = (best is not None
              and (best.get("conf") or 0) >= CONFIRM_MIN_CONF
              and (signal == ARRIVED or not CONFIRM_NEEDS_ARRIVED))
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
            if last["id"] in self.photos:
                self.photos[last["id"]][1] = None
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
        self.photos[ev["id"]] = [self.event_jpg, None]
        for old in sorted(self.photos)[:-KEEP_PHOTOS]:
            del self.photos[old]
        self.hits = []
        self.missing = 0
        self.opened_ms = now
        self.phase = "open"

    # ------------------------------------------------------------- requests
    def poll(self, img):
        """Serve at most one pending request, then push a live frame if a viewer
        is watching.  Never blocks when idle."""
        for _ in range(MAX_REQ_PER_POLL):
            if not self._serve(img):
                break
        self._pump()
        if not self.out:                 # event photos first, live picture after
            self._push_live(img)

    def _serve(self, img):
        """Answer one pending connection.  False when nothing was pending."""
        keep = False
        try:
            if self.srv is None and not self._open():
                return False
            if not self.poller.poll(0):
                return False
            client, _ = self.srv.accept()
        except Exception as e:
            print("# app http error:", e)
            return False
        try:
            client.settimeout(RECV_TIMEOUT_S)
            try:
                req = client.recv(1024)
            except OSError:
                req = b""            # browser preconnect that sent nothing yet
            if not req:
                return True
            client.settimeout(CLIENT_TIMEOUT_S)
            line = req.split(b"\r\n", 1)[0].decode() if req else ""
            parts = line.split(" ")
            method = parts[0] if parts else ""
            path = parts[1].split("?", 1)[0] if len(parts) > 1 else "/"
            self.requests += 1
            if method == "OPTIONS" or path == "/favicon.ico":
                self._send(client, "204 No Content", "text/plain", b"")
            elif path == "/api/status":
                body = json.dumps(self.status).encode()
                self._send(client, "200 OK", "application/json", body)
            elif path == "/api/events":
                self._send(client, "200 OK", "application/json", json.dumps(self.events).encode())
            elif path == "/api/snapshot.jpg":
                jpg = bytes(camlib.jpeg_bytes(img, SNAPSHOT_Q))
                keep = self._send(client, "200 OK", "image/jpeg", jpg)
            elif path in ("/api/event.jpg", "/api/event_after.jpg"):
                eid = _query_int(parts[1], "id")
                if eid is None:          # no id: the newest event (older apps)
                    jpg = self.event_jpg if path == "/api/event.jpg" else self.after_jpg
                else:
                    pair = self.photos.get(eid)
                    jpg = pair and pair[0 if path == "/api/event.jpg" else 1]
                if jpg:
                    keep = self._send(client, "200 OK", "image/jpeg", jpg)
                else:
                    self._send(client, "404 Not Found", "text/plain", b"no photo")
            elif path == "/live":
                self._start_live(client)
                keep = True
            elif path == "/view":
                self._send(client, "200 OK", "text/html; charset=utf-8", VIEW_HTML.encode())
            elif path in ("/", "/index.html", "/app.html"):
                self._send_file(client, APP_FILE)
            else:
                self._send(client, "404 Not Found", "text/plain", b"not found")
        except Exception as e:
            print("# app request failed:", e)
        finally:
            if not keep:
                try:
                    client.close()
                except Exception:
                    pass
            gc.collect()
        return True

    # ------------------------------------------------------------- live view
    def _start_live(self, client):
        self._drop_live()
        head = ("HTTP/1.1 200 OK\r\nContent-Type: multipart/x-mixed-replace; boundary=%s\r\n"
                "%sConnection: close\r\n\r\n" % (_BOUNDARY, _CORS))
        client.sendall(head.encode())
        self.live = client
        self.live_n = 0
        print("# live viewer connected")

    def _drop_live(self):
        if self.live is not None:
            try:
                self.live.close()
            except Exception:
                pass
            self.live = None
            print("# live viewer left")

    def _push_live(self, img):
        if self.live is None:
            return
        self.live_n += 1
        if self.live_n % LIVE_EVERY:
            return
        try:
            self._overlay(img)
            jpg = camlib.jpeg_bytes(img, LIVE_Q)
            self.live.settimeout(LIVE_TIMEOUT_S)
            self.live.sendall(("--%s\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n"
                               % (_BOUNDARY, len(jpg))).encode())
            for i in range(0, len(jpg), 4 * CHUNK):
                self.live.sendall(jpg[i:i + 4 * CHUNK])
            self.live.sendall(b"\r\n")
        except Exception:
            self._drop_live()
        gc.collect()

    def _overlay(self, img):
        """Draw candidates, confirmed targets and the signal on the frame.
        Runs after the frame's signal and event photos, so nothing else sees it."""
        try:
            for c in self.cands:
                bb = c.get("fomo_bbox") or c.get("bbox")
                if not bb:
                    continue
                x, y, w, h = [int(v) for v in bb]
                img.draw_rectangle(x, y, w, h, color=CAND_COLOR, thickness=1)
                img.draw_string(x, max(0, y - 10), "%d" % int(100 * c.get("conf", 0)),
                                color=CAND_COLOR)
            for d in self.dets:
                bb = d.get("bbox")
                if not bb:
                    continue
                x, y, w, h = [int(v) for v in bb]
                img.draw_rectangle(x, y, w, h, color=TARGET_COLOR, thickness=2)
            st = self.status
            sig = st.get("signal")
            name = LIVE_SIG[sig] if isinstance(sig, int) and 0 <= sig < len(LIVE_SIG) else "-"
            img.draw_string(4, 4, "%s  stool %d  %s fps" % (name, len(self.dets), st.get("fps")),
                            color=TEXT_COLOR, scale=1.5)
        except Exception as e:
            print("# live overlay failed:", e)

    def _send(self, client, status, ctype, body):
        """Send a response.  A large body is queued and sent a piece per frame,
        so a slow phone neither stalls the camera loop nor gets cut off.
        Returns True when queued (the caller must keep the socket open)."""
        head = ("HTTP/1.1 %s\r\nContent-Type: %s\r\nContent-Length: %d\r\n%s"
                "Connection: close\r\n\r\n" % (status, ctype, len(body), _CORS))
        if len(body) > SEND_NOW_MAX and len(self.out) < OUT_MAX:
            client.settimeout(0)
            self.out.append([client, memoryview(head.encode() + body), 0, _ticks()])
            return True
        client.sendall(head.encode())
        for i in range(0, len(body), CHUNK):
            client.sendall(body[i:i + CHUNK])
        return False

    def _pump(self):
        """Move queued responses along without waiting."""
        for item in self.out[:]:
            client, data, pos, started = item
            done = False
            try:
                for _ in range(4):
                    if pos >= len(data):
                        done = True
                        break
                    n = client.send(data[pos:pos + OUT_PIECE])
                    if not n:
                        break
                    pos += n
                if pos >= len(data):
                    done = True
            except OSError as e:
                if not (e.args and e.args[0] in _WOULD_BLOCK):
                    done = True              # phone went away
            item[2] = pos
            if done or _elapsed(_ticks(), started) > OUT_DEADLINE_MS:
                try:
                    client.close()
                except Exception:
                    pass
                self.out.remove(item)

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
