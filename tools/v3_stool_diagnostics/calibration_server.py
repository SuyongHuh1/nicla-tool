"""Serve the Rollie Paw calibration UI and save to the connected Nicla USB drive."""

import argparse
import ctypes
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import string
from tempfile import NamedTemporaryFile
from threading import Lock
import webbrowser

from roller_calibration import CALIBRATION_FILE, decode_calibration


CALIBRATION_ROUTE = "/api/roller-calibration"
DEFAULT_PREVIEW_DIR = Path(__file__).resolve().parents[2] / "sites" / "rollie-paw-v4"


def windows_drive_roots():
    if os.name != "nt":
        return []
    kernel = ctypes.windll.kernel32
    drive_mask = kernel.GetLogicalDrives()
    system_drive = os.environ.get("SystemDrive", "C:").upper()
    return [Path(f"{letter}:\\") for i, letter in enumerate(string.ascii_uppercase)
            if drive_mask & (1 << i) and f"{letter}:" != system_drive
            and kernel.GetDriveTypeW(f"{letter}:\\") in (2, 3)]


def nicla_drive(roots):
    matches = []
    for root in roots:
        try:
            main = root / "main.py"
            if ((root / "roller_drive.py").is_file() and (root / "roller_calibration.py").is_file()
                    and main.is_file() and main.stat().st_size <= 64 * 1024
                    and "RollerDrive.load(detector, cfg, approach_control)" in main.read_text(encoding="utf-8-sig")):
                matches.append(root)
        except (OSError, UnicodeError):
            continue
    if len(matches) != 1:
        code = "multiple_boards" if matches else "board_unavailable"
        raise LookupError(code)
    return matches[0]


def save_to_board(root, payload):
    decoded = decode_calibration(payload)
    stored = dict(zip(("left", "right", "lead_px", "min_span_px"), decoded), version=1)
    destination = root / CALIBRATION_FILE
    if destination.exists() and decode_calibration_from_file(destination) == stored:
        return stored
    temp_path = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=root, prefix="roller-", suffix=".tmp",
                                delete=False) as temporary:
            temp_path = Path(temporary.name)
            json.dump(stored, temporary, separators=(",", ":"))
            temporary.flush()
            os.fsync(temporary.fileno())
        temp_path.replace(destination)
        if decode_calibration_from_file(destination) != stored:
            raise OSError("Calibration did not match on readback")
        return stored
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def decode_calibration_from_file(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        left, right, lead, span = decode_calibration(data)
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    return {"version": 1, "left": left, "right": right, "lead_px": lead, "min_span_px": span}


def make_handler(preview_dir, get_roots=windows_drive_roots):
    writes = Lock()

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(preview_dir), **kwargs)

        def send_json(self, status, data):
            body = json.dumps(data).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path != CALIBRATION_ROUTE:
                return super().do_GET()
            try:
                root = nicla_drive(get_roots())
                path = root / CALIBRATION_FILE
                calibration = decode_calibration_from_file(path) if path.is_file() else None
            except LookupError as error:
                self.send_json(HTTPStatus.OK, {"connected": False, "error": str(error)})
            except OSError:
                self.send_json(HTTPStatus.OK, {"connected": False, "error": "drive_unreadable"})
            else:
                self.send_json(HTTPStatus.OK, {"connected": True, "calibration": calibration})

        def do_POST(self):
            if self.path != CALIBRATION_ROUTE:
                return self.send_error(HTTPStatus.NOT_FOUND)
            port = self.server.server_port
            if (self.headers.get("Host") != f"127.0.0.1:{port}"
                    or self.headers.get("Origin") != f"http://127.0.0.1:{port}"):
                return self.send_json(HTTPStatus.FORBIDDEN, {"error": "origin"})
            if self.headers.get_content_type() != "application/json":
                return self.send_json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "content_type"})
            try:
                count = int(self.headers.get("Content-Length", "0"))
                if not 0 < count <= 512:
                    raise ValueError("Invalid calibration size")
                self.connection.settimeout(3)
                payload = json.loads(self.rfile.read(count))
                decode_calibration(payload)
            except (ValueError, KeyError, TypeError, AttributeError, OSError):
                return self.send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_calibration"})
            try:
                with writes:
                    saved = save_to_board(nicla_drive(get_roots()), payload)
            except LookupError as error:
                self.send_json(HTTPStatus.CONFLICT, {"error": str(error)})
            except OSError:
                self.send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "write_failed"})
            else:
                self.send_json(HTTPStatus.OK, {"saved": True, "calibration": saved})

    return Handler


def main(*, open_browser=False, default_port=4180):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preview-dir", type=Path, default=DEFAULT_PREVIEW_DIR)
    parser.add_argument("--port", type=int, default=default_port, help="Local port (0 picks a free port)")
    parser.add_argument("--board-drive", type=Path, help="Use only this drive, e.g. D:\\")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    if not (args.preview_dir / "iphone.html").is_file():
        parser.error("Select the preview directory containing iphone.html")
    get_roots = windows_drive_roots
    if args.board_drive is not None:
        board_drive = args.board_drive.resolve()
        if board_drive.parent != board_drive or not board_drive.drive or board_drive.drive.startswith("\\"):
            parser.error("--board-drive must be a mounted drive root")
        get_roots = lambda: [root for root in windows_drive_roots() if root == board_drive]
    with ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(args.preview_dir, get_roots)) as server:
        url = f"http://127.0.0.1:{server.server_port}/iphone.html"
        print(f"Rollie Paw {url}", flush=True)
        if open_browser:
            try:
                opened = webbrowser.open(url)
            except (OSError, webbrowser.Error):
                opened = False
            if not opened:
                print("Open the address above in your browser.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
