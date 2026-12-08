"""Evaluate a calibrated roller threshold against a connected LAB region."""

from dataclasses import dataclass, replace
import json
from math import atan2, degrees, radians, tan

import cv2
import numpy as np

from roller_calibration import decode_calibration


def camera_lab(bgr):
    return cv2.cvtColor(bgr.astype(np.float32) / 255, cv2.COLOR_BGR2LAB)


def lab_components(lab, thresholds):
    mask = np.zeros(lab.shape[:2], np.uint8)
    for low_l, high_l, low_a, high_a, low_b, high_b in thresholds:
        mask |= cv2.inRange(lab, (low_l, low_a, low_b), (high_l, high_a, high_b))
    return cv2.connectedComponentsWithStats(mask, connectivity=4)


@dataclass(frozen=True)
class RollerThreshold:
    left: tuple[int, int]
    right: tuple[int, int]
    lead_px: int = 0
    min_span_px: int = 6

    def __post_init__(self):
        if self.right[0] <= self.left[0] or not 1 <= self.min_span_px <= self.right[0] - self.left[0] + 1:
            raise ValueError("Roller endpoints must be ordered left to right and cover the minimum span")
        if self.lead_px < 0 or self.lead_px > min(self.left[1], self.right[1]):
            raise ValueError("Roller lead must keep the trigger line inside the frame")

    @property
    def trigger(self):
        return tuple((x, y - self.lead_px) for x, y in (self.left, self.right))

    def save(self, path):
        data = {"version": 1, "left": self.left, "right": self.right, "lead_px": self.lead_px,
                "min_span_px": self.min_span_px}
        decode_calibration(data)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(json.dumps(data) + "\n", encoding="utf-8")
        temporary.replace(path)

    def with_lead(self, pixels):
        lead = max(0, min(int(pixels), self.left[1], self.right[1]))
        return replace(self, lead_px=lead)

    def shift_height(self, pixels, frame_height):
        """Move both endpoints equally while keeping the lines in frame."""
        left_x, left_y = self.left
        right_x, right_y = self.right
        minimum = self.lead_px - min(left_y, right_y)
        maximum = frame_height - 1 - max(left_y, right_y)
        delta = max(minimum, min(maximum, pixels))
        return replace(self, left=(left_x, left_y + delta), right=(right_x, right_y + delta))

    @classmethod
    def across_frame(cls, width, height, center_y, angle=0, lead_px=0, min_span_px=6):
        """Keep the line anchored at its center and extend it to both frame edges."""
        if not 0 <= lead_px <= center_y < height or not -45 <= angle <= 45:
            raise ValueError("Roller center and lead must fit the frame and angle must be within ±45 degrees")
        limit = min(center_y - lead_px, height - 1 - center_y)
        offset = round(tan(radians(angle)) * (width - 1) / 2)
        offset = max(-limit, min(limit, offset))
        return cls((0, center_y - offset), (width - 1, center_y + offset), lead_px, min_span_px)

    @property
    def angle(self):
        return degrees(atan2(self.right[1] - self.left[1], self.right[0] - self.left[0]))

    def evaluate(self, lab, objects, thresholds, *, min_blob_pixels=120):
        """Find a run of connected-object pixels at or beyond the trigger line."""
        x0, y0 = self.trigger[0]
        x1, y1 = self.trigger[1]
        width = lab.shape[1]
        if not (0 <= x0 < x1 < width and 0 <= min(y0, y1)
                and max(self.left[1], self.right[1]) < lab.shape[0]):
            raise ValueError("Roller endpoints must be inside the video frame")

        profiles = self.edge_profiles(lab, objects, thresholds, min_blob_pixels=min_blob_pixels)
        matched = [self._measure(profile, x0, y0, x1, y1) for profile in profiles]
        return {"contact_line": (self.left, self.right), "trigger_line": self.trigger,
                "lead_px": self.lead_px, "min_span_px": self.min_span_px,
                "stop_requested": any(result["reached"] for result in matched),
                "targets": matched}

    @staticmethod
    def edge_profiles(lab, objects, thresholds, *, min_blob_pixels=120):
        """Get the lowest pixel per column for each matched target in image coordinates."""
        profiles, cache = [], {}
        for item in objects:
            rx, ry, rw, rh = roi = tuple(item['roi'])
            bx, by, bw, bh = item['region']
            if roi not in cache:
                _, labels, stats, _ = lab_components(lab[ry:ry + rh, rx:rx + rw], thresholds)
                cache[roi] = labels, stats
            labels, stats = cache[roi]
            ix = np.maximum(0, np.minimum(bx + bw, rx + stats[:, 0] + stats[:, 2])
                            - np.maximum(bx, rx + stats[:, 0]))
            iy = np.maximum(0, np.minimum(by + bh, ry + stats[:, 1] + stats[:, 3])
                            - np.maximum(by, ry + stats[:, 1]))
            common = ix * iy
            iou = common / (bw * bh + stats[:, 2] * stats[:, 3] - common)
            iou[(stats[:, 4] < min_blob_pixels) | (stats[:, 2] * stats[:, 3] < min_blob_pixels)] = 0
            iou[0] = 0
            component = int(iou.argmax())
            if iou[component] >= 0.50:
                ys, xs = np.nonzero(labels == component)
                start_x = int(xs.min())
                lowest = np.full(int(xs.max()) - start_x + 1, -1)
                np.maximum.at(lowest, xs - start_x, ys + ry)
                profiles.append({"id": item["id"], "x": rx + start_x, "rows": lowest.tolist(),
                                 "near_edge_visible": item.get("near_edge_visible", True)})
        return profiles

    def _measure(self, profile, x0, y0, x1, y1):
        start_x = profile["x"]
        low = max(x0, start_x)
        high = min(x1, start_x + len(profile["rows"]) - 1)
        result = {"id": profile["id"], "reached": False, "gap_px": None, "span": None}
        if high - low + 1 < self.min_span_px:
            return result

        cols = np.arange(low, high + 1)
        line_y = np.rint(y0 + (cols - x0) * (y1 - y0) / (x1 - x0)).astype(int)
        rows = np.asarray(profile["rows"][low - start_x:high - start_x + 1])
        gaps = np.where(rows >= 0, line_y - rows, np.inf)

        # A contiguous run of columns prevents a single stray pixel from
        # triggering a stop. The maximum gap is the last column to reach it.
        spans = np.lib.stride_tricks.sliding_window_view(gaps, self.min_span_px).max(axis=1)
        start = int(spans.argmin())
        gap = spans[start]
        if not np.isfinite(gap):
            return result
        reached = bool(gap <= 0)
        return {"id": profile["id"], "reached": reached,
                "gap_px": int(gap) if profile["near_edge_visible"] else None,
                "span": (low + start, low + start + self.min_span_px - 1) if reached else None}


def add_roller_arguments(parser):
    endpoints = parser.add_mutually_exclusive_group()
    endpoints.add_argument("--roller-points", nargs=4, type=int, metavar=("X1", "Y1", "X2", "Y2"),
                           help="Measured endpoints of the roller contact line in the 320x240 frame")
    endpoints.add_argument("--roller-line-y", type=int, choices=range(240), metavar="Y",
                           help="Set the center height of the line across the full 320x240 frame")
    parser.add_argument("--roller-line-angle", type=float, default=0, metavar="DEG",
                        help="Tilt of the full-width line, positive when the right side is lower")
    parser.add_argument("--roller-lead-px", type=int, default=0, help="Trigger this many pixels before contact")
    parser.add_argument("--roller-min-span-px", type=int, default=6,
                        help="Minimum contiguous width that must reach the line (default 6)")


def roller_from_args(args):
    points = args.roller_points
    if not -45 <= args.roller_line_angle <= 45:
        raise ValueError("Roller angle must be within ±45 degrees")
    if points is not None and args.roller_line_angle:
        raise ValueError("Use either roller points or the adjustable full-width line")
    if args.roller_line_y is not None:
        return RollerThreshold.across_frame(320, 240, args.roller_line_y, args.roller_line_angle,
                                           args.roller_lead_px, args.roller_min_span_px)
    if points is None:
        if args.roller_min_span_px < 1 or args.roller_lead_px < 0:
            raise ValueError("Roller lead must be non-negative and the minimum span must be positive")
        return None
    x1, y1, x2, y2 = points
    if not (0 <= x1 < x2 < 320 and 0 <= min(y1, y2) <= max(y1, y2) < 240):
        raise ValueError("Roller endpoints must be inside the 320x240 frame, left end first")
    return RollerThreshold((x1, y1), (x2, y2), args.roller_lead_px, args.roller_min_span_px)


def draw_roller_threshold(image, status):
    """Draw the decision line over the camera image."""
    trigger_left, trigger_right = status["trigger_line"]
    line_color = (128, 138, 255) if status["stop_requested"] else (255, 188, 131)
    cv2.line(image, trigger_left, trigger_right, (53, 34, 24), 4, cv2.LINE_AA)
    cv2.line(image, trigger_left, trigger_right, line_color, 2, cv2.LINE_AA)
