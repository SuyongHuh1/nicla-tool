from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "v3_stool_diagnostics"))
from vehicle_status import VehicleLog


def test_legacy_logs_keep_pickup_and_verify_independent_of_detection():
    log = VehicleLog()
    log.feed(b"[STATE] APPROACH\r\n", 0)
    log.feed(b"[VISION] LEFT\r\n", 0)
    assert log.snapshot(0)["task"] == "ALIGN"
    log.feed(b"[STATE] PICK_PUSH\r\n", 1)
    log.feed(b"[VISION] NONE\r\n", 1)
    assert log.snapshot(2)["task"] == "COLLECT"
    log.feed(b"[STATE] VERIFY\r\n", 3)
    assert log.snapshot(3)["task"] == "VERIFY"


def test_task_heartbeat_expires_and_does_not_fall_back_to_stale_logs():
    log = VehicleLog()
    log.feed(b"[STATE] PICK_HOLD\r\n", 10)
    log.feed(b"[TASK] COLLECT\r\n", 10)
    log.feed(b"[TASK] VERIFY\r\n", 11)
    assert log.snapshot(11.2) == {"connected": True, "task": "VERIFY", "source": "uno"}
    assert log.snapshot(13) == {"connected": False, "task": None, "source": "uno"}
    log.feed(b"motor ready\r\n", 14)
    assert log.snapshot(14)["task"] is None
