from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
from threading import Thread


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "v3_stool_diagnostics"))

from calibration_server import CALIBRATION_ROUTE, make_handler  # noqa: E402
from roller_calibration import CALIBRATION_FILE, load_calibration  # noqa: E402


def test_save_endpoint_only_updates_recognized_board(tmp_path):
    board = tmp_path / "board"
    board.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    (other / "main.py").write_text("other", encoding="utf-8")
    (board / "main.py").write_text("RollerDrive.load(detector, cfg, approach_control)", encoding="utf-8")
    (board / "roller_drive.py").touch()
    (board / "roller_calibration.py").touch()
    roots = [other]
    data = {"version": 1, "left": [0, 190], "right": [319, 210], "lead_px": 0, "min_span_px": 6}
    with ThreadingHTTPServer(("127.0.0.1", 0), make_handler(tmp_path, lambda: roots)) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        origin = f"http://127.0.0.1:{server.server_port}"

        def request(method="GET", payload=None, request_origin=origin):
            connection = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            try:
                connection.request(method, CALIBRATION_ROUTE, body=None if payload is None else json.dumps(payload),
                                   headers={"Origin": request_origin, "Content-Type": "application/json"})
                response = connection.getresponse()
                return response.status, json.loads(response.read())
            finally:
                connection.close()

        try:
            assert request()[1] == {"connected": False, "error": "board_unavailable"}
            assert request("POST", data)[0] == 409
            roots.append(board)
            assert request("POST", data, "http://elsewhere")[0] == 403
            assert request("POST", dict(data, right=[319, 240]))[0] == 400
            assert request("POST", data) == (200, {"saved": True, "calibration": data})
            assert request()[1] == {"connected": True, "calibration": data}
            assert load_calibration(board / CALIBRATION_FILE) == ((0, 190), (319, 210), 0, 6)
            assert not (other / CALIBRATION_FILE).exists()
            assert not list(board.glob("*.tmp"))
        finally:
            server.shutdown()
            thread.join()
