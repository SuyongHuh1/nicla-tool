"""Process captures copied from nicla/experiment_capture.py.
Examples:
  python laptop/run_experiment.py calibration captures/calibration_floor_0001
  python laptop/run_experiment.py wet captures/wet_water_room_on_0001
Uses existing calibration / wet-analysis code. No hardware connection needed.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=("calibration", "wet"))
    p.add_argument("session", type=Path)
    p.add_argument("--square-mm", type=float, default=20)
    p.add_argument("--cols", type=int, default=9)
    p.add_argument("--rows", type=int, default=7)
    p.add_argument("--pair", type=int, default=1, help="1-based wet pair number")
    a = p.parse_args(argv)
    session = a.session.resolve()
    with (session / "session.json").open(encoding="utf-8") as f:
        meta = json.load(f)
    if meta.get("mode") != a.mode:
        p.error("Requested mode does not match session.json")
    if not meta.get("complete"):
        p.error("Capture is incomplete; rerun board capture before analysis")
    scripts = Path(__file__).resolve().parent
    repo = scripts.parent
    if a.mode == "calibration":
        if a.square_mm <= 0 or a.cols < 3 or a.rows < 3:
            p.error("Invalid board dimensions")
        image = session / meta["image"]
        if not image.is_file():
            p.error("Missing image: " + str(image))
        cmd = [sys.executable, str(scripts / "calibrate.py"), "floor", str(image),
               "--cols", str(a.cols), "--rows", str(a.rows),
               "--square-mm", str(a.square_mm),
               "--out", str(repo / "results" / "calib" / session.name)]
    else:
        pairs = meta.get("pairs", [])
        if not 1 <= a.pair <= len(pairs):
            p.error("--pair must be between 1 and %d" % len(pairs))
        pair = pairs[a.pair - 1]
        images = [session / pair[k] for k in ("on", "off")]
        for image in images:
            if not image.is_file():
                p.error("Missing image: " + str(image))
        cmd = [sys.executable, str(scripts / "wet_analyze.py"), "--pair",
               *(str(x) for x in images), "--select",
               "--label", session.name + "_pair_%03d" % a.pair,
               "--out", str(repo / "results" / "wet")]
    return subprocess.run(cmd, cwd=repo, check=False).returncode

if __name__ == "__main__":
    sys.exit(main())
