"""board_versions/v4 roller drive on a PC frame that behaves like OpenMV 5.

OpenMV 5.x returns blobs whose fields are plain values (blob.w), not methods
(blob.w()).  The team's Nicla runs OpenMV 5.0.1, so the v4 board code must
read both forms; these tests feed it value-style blobs only.
"""
from pathlib import Path
import sys
from types import SimpleNamespace

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
BOARD = ROOT / "board_versions" / "v4"
sys.path.insert(0, str(ROOT / "tools" / "v3_stool_diagnostics"))
sys.path.insert(0, str(BOARD))

import approach_control  # noqa: E402  (board_versions/v4 copy)
from replay_regions import RecordedFrame  # noqa: E402
from roller_drive import RollerDrive  # noqa: E402
from stool_regions import stool_regions  # noqa: E402


def v5_blob(x, y, w, h, pixels, cx, cy):
    return SimpleNamespace(x=x, y=y, w=w, h=h, rect=(x, y, w, h), pixels=pixels, cx=cx, cy=cy)


class Bitmap:
    def __init__(self, mask):
        self.mask = mask.copy()

    def draw_line(self, line, *rest, color=1):
        # OpenMV 5.0.1 takes the coordinates only as one tuple; separate ints
        # raise "object 'int' isn't a tuple or list" on the board.
        if not isinstance(line, tuple) or rest:
            raise TypeError("object 'int' isn't a tuple or list")
        x0, y0, x1, y1 = line
        assert x0 == x1, "roller_drive only draws vertical cut lines"
        self.mask[y0:y1 + 1, x0] = bool(color)

    def find_blobs(self, thresholds, x_stride=1, y_stride=1, merge=False,
                   pixels_threshold=1, area_threshold=1):
        n, _, st, c = cv2.connectedComponentsWithStats(self.mask.astype(np.uint8), connectivity=8)
        return [v5_blob(*(int(v) for v in st[i][:4]), int(st[i][4]), int(c[i][0]), int(c[i][1]))
                for i in range(1, n)
                if st[i][4] >= pixels_threshold and st[i][2] * st[i][3] >= area_threshold]


class Crop:
    def __init__(self, lab):
        self.lab = lab

    def binary(self, thresholds, to_bitmap=False):
        mask = np.zeros(self.lab.shape[:2], bool)
        for l0, l1, a0, a1, b0, b1 in thresholds:
            mask |= cv2.inRange(self.lab, (l0, a0, b0), (l1, a1, b1)) > 0
        return Bitmap(mask)


class Openmv5Frame(RecordedFrame):
    """RecordedFrame whose blobs are value-style, plus copy(roi=...)."""

    def find_blobs(self, thresholds, **kw):
        return [v5_blob(*b.rect(), b.pixels(), b.cx(), b.cy())
                for b in super().find_blobs(thresholds, **kw)]

    def copy(self, roi):
        x, y, w, h = roi
        return Crop(self.lab[y:y + h, x:x + w])


def brown_on_gray(x, y, w, h):
    image = np.full((240, 320, 3), 140, np.uint8)
    image[y:y + h, x:x + w] = (48, 79, 120)
    return Openmv5Frame(image)


class Model:
    def __init__(self, cx, cy):
        self.cx, self.cy = cx, cy

    def predict(self, frame):
        return [{"cls": "stool", "class_id": 1, "conf": 0.9, "source": "fomo",
                 "cx": self.cx, "cy": self.cy, "fomo_bbox": [self.cx - 8, self.cy - 8, 16, 16]}]


def drive_frames(patch, frames=12):
    x, y, w, h = patch
    detector = SimpleNamespace(model=Model(x + w // 2, y + h // 2), aliases={},
                               roi_sizes={"stool": (112, 112)}, default_roi=(112, 112),
                               min_pixels={"stool": 120})
    cfg = SimpleNamespace(APPROACH_CONTROL={}, TEMPORAL_WINDOW=5, TEMPORAL_MIN_HITS=3,
                          TEMPORAL_MAX_DISTANCE_PX=32)
    calibration = ((40, 200), (280, 200), 0, 8)            # roller line at y = 200
    drive = RollerDrive(detector, calibration, cfg, approach_control)
    frame = brown_on_gray(*patch)
    return [drive.step(frame, i * 125)[1] for i in range(frames)]


def test_board_and_tool_copies_are_the_same_code():
    for name in ("stool_regions.py", "roller_drive.py", "roller_calibration.py"):
        assert (BOARD / name).read_bytes() == (ROOT / "tools" / "v3_stool_diagnostics" / name).read_bytes()


def test_stool_regions_reads_openmv5_value_blobs():
    seed = {"id": 1, "cx": 160, "cy": 100, "fomo_bbox": (152, 92, 16, 16), "cls": "stool", "conf": .9}
    image = np.full((240, 320, 3), 140, np.uint8)
    image[80:120, 150:170] = (48, 79, 120)
    old = stool_regions(RecordedFrame(image), [seed], (112, 112), 120)
    new = stool_regions(Openmv5Frame(image), [seed], (112, 112), 120)
    assert [o["region"] for o in new] == [o["region"] for o in old] == [(150, 80, 20, 40)]


def test_centred_stool_before_the_line_drives_forward():
    sigs = drive_frames((150, 80, 20, 40))
    assert sigs[0] == approach_control.STOP               # still acquiring
    assert sigs[-1] == approach_control.FORWARD


def test_centred_stool_on_the_line_stops_then_asks_for_pickup():
    sigs = drive_frames((150, 170, 20, 50))
    assert approach_control.FORWARD not in sigs
    assert sigs[-1] == approach_control.ARRIVED


def test_stool_off_to_the_left_turns_left():
    sigs = drive_frames((40, 80, 20, 40))
    assert sigs[-1] == approach_control.LEFT


def test_stool_reaching_the_line_off_centre_turns_toward_it_without_pickup():
    # cx = 200: 40 px right of centre, already touching the roller line.
    sigs = drive_frames((190, 170, 20, 50), frames=16)
    assert approach_control.FORWARD not in sigs and approach_control.ARRIVED not in sigs
    assert sigs[-1] == approach_control.RIGHT              # not a permanent STOP


def drive_sequence(steps):
    """Run one RollerDrive over (patch, frames) steps; the stool jumps between steps."""
    model = Model(0, 0)
    detector = SimpleNamespace(model=model, aliases={}, roi_sizes={"stool": (112, 112)},
                               default_roi=(112, 112), min_pixels={"stool": 120})
    cfg = SimpleNamespace(APPROACH_CONTROL={}, TEMPORAL_WINDOW=5, TEMPORAL_MIN_HITS=3,
                          TEMPORAL_MAX_DISTANCE_PX=32)
    drive = RollerDrive(detector, ((40, 200), (280, 200), 0, 8), cfg, approach_control)
    sigs, now = [], 0
    for (x, y, w, h), frames in steps:
        model.cx, model.cy = x + w // 2, y + h // 2
        frame = brown_on_gray(x, y, w, h)
        for _ in range(frames):
            sigs.append(drive.step(frame, now)[1])
            now += 125
    return sigs


def test_turn_that_ends_inside_the_tolerance_keeps_going_instead_of_stalling():
    # The stool starts 40 px right (the vehicle turns right), then sits 14 px
    # right: inside x_enter_near (18) but outside the controller's exit band
    # (9). The controller keeps asking for RIGHT; a STOP here never ends.
    sigs = drive_sequence([((190, 80, 20, 40), 10), ((164, 80, 20, 40), 30)])
    assert approach_control.RIGHT in sigs[10:]
    assert set(sigs[-10:]) != {approach_control.STOP}
    # Close enough to the exit band: it drives forward as before.
    sigs = drive_sequence([((190, 80, 20, 40), 10), ((156, 80, 20, 40), 30)])
    assert sigs[-1] == approach_control.FORWARD


def test_reach_check_copies_only_the_band_below_the_line():
    # A near stool fills much of the frame exactly when it reaches the line.
    # Copying its whole region (RGB565) needed a 40+ KB block and raised
    # MemoryError on the board; only the band past the line may be copied.
    copies = []

    class RecordingFrame(Openmv5Frame):
        def copy(self, roi):
            copies.append(roi)
            return super().copy(roi)

    image = np.full((240, 320, 3), 140, np.uint8)
    image[60:235, 60:260] = (48, 79, 120)
    cfg = SimpleNamespace(APPROACH_CONTROL={}, TEMPORAL_WINDOW=5, TEMPORAL_MIN_HITS=3,
                          TEMPORAL_MAX_DISTANCE_PX=32)
    drive = RollerDrive(SimpleNamespace(), ((40, 200), (280, 200), 0, 8), cfg, approach_control)
    assert drive._reached(RecordingFrame(image), (60, 60, 200, 175))
    (x, y, w, h), = copies
    assert (y, h) == (200, 35) and w == 200
    assert w * h * 2 < 16 * 1024


def test_one_jittery_frame_does_not_interrupt_driving_or_arrival():
    # The real stool box centre jitters by about +-10 px. One frame past the
    # 18 px tolerance must not turn FORWARD into STOP, nor ARRIVED into a turn.
    centred, jitter = (150, 80, 20, 40), (172, 80, 20, 40)            # cx 160 / 182
    sigs = drive_sequence([(centred, 12), (jitter, 1), (centred, 4)])
    assert sigs[11:] == [approach_control.FORWARD] * 6
    at_line, jitter_line = (150, 170, 20, 50), (172, 170, 20, 50)
    sigs = drive_sequence([(at_line, 12), (jitter_line, 1), (at_line, 3)])
    assert sigs[11:] == [approach_control.ARRIVED] * 5
    # A stool that really moved (two frames in a row) is still turned toward.
    sigs = drive_sequence([(centred, 12), (jitter, 6)])
    assert approach_control.RIGHT in sigs[12:]
