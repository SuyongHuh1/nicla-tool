"""Build a removable roller-mode overlay from a local copy of the team's v3 main.py."""

import argparse
from pathlib import Path

from roller_calibration import CALIBRATION_FILE, load_calibration


def patch_main(source):
    replacements = (
        ('        self.steer = None\n        self.dets =',
         '        self.steer = None\n        self.roller = None\n'
         '        if self.can_drive:\n'
         '            try:\n'
         '                from roller_drive import RollerDrive\n'
         '                self.roller = RollerDrive.load(detector, cfg, approach_control)\n'
         '            except (ImportError, OSError, ValueError, TypeError, KeyError) as error:\n'
         '                print("# Roller calibration unavailable:", error)\n'
         '                self.can_drive = False\n'
         '        self.dets ='),
        ('            if self.steer is None:\n'
         '                self.steer = approach_control.ApproachController(\n'
         '                    img.width(), img.height(), **cfg.APPROACH_CONTROL)\n'
         '            # Refinement is always on: with REQUIRE_COLOR_CONFIRM the detector\n'
         '            # drops FOMO hits that have no stool-coloured region around them.\n'
         '            dets = self.temporal.update(self.detector.detect(img, refine=True))\n'
         '            sig = self.steer.update(dets, now_ms)',
         '            dets, sig = self.roller.step(img, now_ms)\n'
         '            self.steer = self.roller.controller'),
        ('        if self.fresh < 3:',
         '        hdr["steer"]["sig"] = robot.sig\n'
         '        hdr["steer"]["name"] = approach_control.SIGNAL_NAMES[robot.sig]\n'
         '        if self.fresh < 3:'),
    )
    for before, after in replacements:
        if source.count(before) != 1:
            raise ValueError("The base main.py does not match the expected v3 drive program")
        source = source.replace(before, after)
    return source


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--v3-main", type=Path, required=True)
    parser.add_argument("--calibration", type=Path, default=Path(CALIBRATION_FILE))
    parser.add_argument("--out", type=Path, required=True, help="New local output directory")
    args = parser.parse_args()
    load_calibration(args.calibration)
    source = patch_main(args.v3_main.read_text(encoding="utf-8-sig"))
    compile(source, str(args.v3_main), "exec")
    modules = ("roller_calibration.py", "roller_drive.py", "stool_regions.py")
    module_data = {name: Path(__file__).with_name(name).read_bytes() for name in modules}
    module_data["main.py"] = source.encode("utf-8")
    module_data[CALIBRATION_FILE] = args.calibration.read_bytes()
    args.out.mkdir(parents=True, exist_ok=False)
    for name, data in module_data.items():
        (args.out / name).write_bytes(data)
    print(args.out.resolve())


if __name__ == "__main__":
    main()
