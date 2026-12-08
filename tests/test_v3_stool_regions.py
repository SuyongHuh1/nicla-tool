from pathlib import Path
import sys

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "v3_stool_diagnostics"))

from replay_regions import RecordedFrame  # noqa: E402
from roller_contact import RollerThreshold  # noqa: E402
from roller_calibration import load_calibration  # noqa: E402
from stool_regions import BoxSmoother, STOOL_REGION_LAB, edges, stool_regions  # noqa: E402


def seed(index, x, y):
    return {"id": index, "cx": x, "cy": y, "fomo_bbox": (x - 8, y - 8, 16, 16),
            "cls": "stool", "conf": .95 - index * .01}


def brown_on_gray(*regions):
    image = np.full((240, 320, 3), 140, np.uint8)
    for x, y, w, h in regions:
        image[y:y + h, x:x + w] = (48, 79, 120)
    return RecordedFrame(image)


def test_long_piece_connects_candidates_with_separate_starting_windows():
    frame = brown_on_gray((39, 100, 146, 19))
    result = stool_regions(frame, [seed(1, 47, 108), seed(2, 170, 109)], (88, 88), 120)
    assert [item["member_ids"] for item in result] == [[1, 2]]
    assert result[0]["region"] == (39, 100, 146, 19)


def test_two_disjoint_pieces_keep_individual_boxes_when_their_boxes_overlap():
    # A second piece sits inside the first piece's bounding rectangle.
    frame = brown_on_gray((70, 65, 14, 83), (70, 134, 63, 14), (102, 76, 24, 36))
    result = stool_regions(frame, [seed(1, 78, 108), seed(2, 113, 93)], (112, 112), 120)
    assert sorted(item["member_ids"] for item in result) == [[1], [2]]


def test_extends_only_toward_supported_end_and_marks_image_clip():
    frame = brown_on_gray((145, 85, 24, 155))
    result = stool_regions(frame, [seed(1, 156, 123)], (112, 112), 120)[0]
    assert result["region"] == (145, 85, 24, 155)
    assert result["roi"] == (100, 67, 112, 173)
    assert result["near_y"] == 239 and result["near_edge_visible"] is False


def test_smoothing_has_bounded_lag_and_preserves_raw_contact_edge():
    smoother = BoxSmoother()
    old = {"cls": "stool", "cx": 88, "cy": 101, "conf": .9,
           "bbox": (68, 81, 40, 40), "bbox_raw": (68, 81, 40, 40), "near_y": 116}
    new = dict(old, cx=103, cy=113, bbox=(83, 93, 40, 40),
               bbox_raw=(83, 93, 40, 40), near_y=128)
    smoother.update([old])
    result = smoother.update([new])[0]
    assert result["bbox"] != new["bbox"]
    assert max(abs(a - b) for a, b in zip(edges(result["bbox"]), edges(new["bbox"]))) <= 5
    assert result["bbox_raw"] == new["bbox_raw"] and result["near_y"] == 128
    assert smoother.update([]) == []
    assert smoother.update([new])[0]["bbox"] == new["bbox"]


def test_roller_uses_pixels_in_the_span_and_ignores_padded_box_overlap():
    frame = brown_on_gray((100, 100, 70, 30), (152, 130, 18, 43))
    objects = stool_regions(frame, [seed(1, 128, 115)], (112, 112), 120)
    roller = RollerThreshold((105, 133), (145, 133))
    status = roller.evaluate(frame.lab, objects, STOOL_REGION_LAB)
    assert not status["stop_requested"] and status["targets"][0]["gap_px"] == 4
    assert roller.with_lead(4).evaluate(frame.lab, objects, STOOL_REGION_LAB)["stop_requested"]


def test_roller_respects_slope_and_rejects_a_narrow_spike():
    frame = brown_on_gray((95, 110, 87, 45), (129, 155, 2, 25))
    objects = stool_regions(frame, [seed(1, 133, 129)], (112, 112), 120)
    assert not RollerThreshold((100, 155), (175, 164)).evaluate(
        frame.lab, objects, STOOL_REGION_LAB)["stop_requested"]
    assert RollerThreshold((100, 150), (175, 164)).evaluate(
        frame.lab, objects, STOOL_REGION_LAB)["stop_requested"]


def test_roller_preserves_known_crossing_when_lower_tip_is_out_of_frame():
    frame = brown_on_gray((143, 112, 22, 128))
    objects = stool_regions(frame, [seed(1, 154, 183)], (112, 112), 120)
    result = RollerThreshold((120, 200), (190, 200)).evaluate(frame.lab, objects, STOOL_REGION_LAB)
    assert result["stop_requested"] and result["targets"][0]["gap_px"] is None


def test_full_width_tilt_keeps_center_height_and_stays_in_frame():
    roller = RollerThreshold.across_frame(320, 240, 200, angle=8, lead_px=3)
    assert roller.left == (0, 178) and roller.right == (319, 222)
    assert roller.trigger == ((0, 175), (319, 219))
    assert RollerThreshold.across_frame(320, 240, 234, angle=-15).right == (319, 229)


def test_vertical_shift_preserves_angle_at_both_frame_edges():
    roller = RollerThreshold.across_frame(320, 240, 200, angle=8, lead_px=3)
    down = roller.shift_height(50, 240)
    up = roller.shift_height(-250, 240)
    assert down.right == (319, 239)
    assert up.trigger[0] == (0, 0)
    assert down.angle == roller.angle == up.angle


def test_calibration_round_trip_replaces_previous_values(tmp_path):
    path = tmp_path / "roller_calibration.json"
    roller = RollerThreshold.across_frame(320, 240, 190, angle=6, lead_px=3)
    roller.save(path)
    moved = roller.shift_height(4, 240)
    moved.save(path)
    assert RollerThreshold(*load_calibration(path)) == moved
