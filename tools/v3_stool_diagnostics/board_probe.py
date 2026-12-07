"""Temporary Nicla probe using the detector and settings installed on the board."""

import gc
import json
import struct
import time

import pyb

import camlib
import detection_config as cfg
import tinyml_roi


MAGIC = b"NVS3"
DEMO = globals().get("DEMO", False)
ROI_STEP_PX = 24
ROI_MAX_STEPS = 3
ROI_EDGE_MARGIN_PX = 3
MAX_EXPANDED_FRAME_SHARE = 0.32
DUPLICATE_IOU = 0.70


def make_detector():
    detector = tinyml_roi.create_detector(cfg)
    if detector.name != "tinyml_roi":
        raise RuntimeError("FOMO did not load: %s" % detector.describe())
    return detector


def find_color_blob(detector, frame, item, roi, merge=True):
    label = item["cls"]
    minimum = detector.min_pixels.get(label, 80)
    blobs = frame.find_blobs(detector.thresholds[label], roi=roi,
                             pixels_threshold=minimum, area_threshold=minimum,
                             merge=merge)
    return tinyml_roi.choose_blob(blobs, item["cx"], item["cy"])


def blob_pixels(blob):
    pixels = blob.pixels
    return int(pixels() if callable(pixels) else pixels)


def expand_roi(roi, rect, width, height):
    x, y, rw, rh = roi
    bx, by, bw, bh = rect
    left = max(0, x - ROI_STEP_PX) if bx - x <= ROI_EDGE_MARGIN_PX else x
    top = max(0, y - ROI_STEP_PX) if by - y <= ROI_EDGE_MARGIN_PX else y
    right = min(width, x + rw + ROI_STEP_PX) if x + rw - bx - bw <= ROI_EDGE_MARGIN_PX else x + rw
    bottom = min(height, y + rh + ROI_STEP_PX) if y + rh - by - bh <= ROI_EDGE_MARGIN_PX else y + rh
    return left, top, right - left, bottom - top


def intersection(previous, current):
    px, py, pw, ph = previous
    cx, cy, cw, ch = current
    overlap_w = max(0, min(px + pw, cx + cw) - max(px, cx))
    overlap_h = max(0, min(py + ph, cy + ch) - max(py, cy))
    return overlap_w * overlap_h


def supported_growth(previous, current, old_pixels, new_pixels, width, height):
    old_area = previous[2] * previous[3]
    new_area = current[2] * current[3]
    added_area = new_area - old_area
    added_pixels = new_pixels - old_pixels
    return (4 * intersection(previous, current) >= 3 * old_area
            and 0 < added_area <= old_area
            and new_area <= width * height * MAX_EXPANDED_FRAME_SHARE
            and added_pixels >= max(12, added_area * 0.20))


def refine_candidate(detector, frame, item, width, height):
    roi = tinyml_roi.center_roi(item["cx"], item["cy"],
                                detector.roi_sizes.get(item["cls"], detector.default_roi),
                                width, height)
    item["roi_initial"] = roi
    item["roi"] = roi
    item["bbox"] = roi
    item["refined"] = False
    if not detector.thresholds.get(item["cls"]):
        return item

    blob = find_color_blob(detector, frame, item, roi)
    if blob is None:
        return item

    rect = tinyml_roi._blob_rect(blob)
    pixel_count = blob_pixels(blob)
    item["bbox_initial"] = tinyml_roi.padded_rect(rect, detector.padding, width, height)
    item["region"] = rect
    if item["cls"] == "stool":
        for _ in range(ROI_MAX_STEPS):
            expanded = expand_roi(roi, rect, width, height)
            if expanded == roi:
                break
            next_blob = find_color_blob(detector, frame, item, expanded, merge=False)
            if next_blob is None:
                break
            next_rect = tinyml_roi._blob_rect(next_blob)
            if next_rect == rect:
                break
            next_pixels = blob_pixels(next_blob)
            if not supported_growth(rect, next_rect, pixel_count, next_pixels, width, height):
                item["growth_blocked"] = True
                break
            roi, rect = expanded, next_rect
            pixel_count = next_pixels
    item["roi"] = roi
    item["bbox"] = tinyml_roi.padded_rect(rect, detector.padding, width, height)
    item["region"] = rect
    item["refined"] = True
    return item


def deduplicate(items):
    selected = []
    for item in sorted(items, key=lambda d: -d["conf"]):
        a = item.get("region", item["bbox"])
        owner = None
        for previous in selected:
            if previous["cls"] != item["cls"]:
                continue
            b = previous.get("region", previous["bbox"])
            overlap = intersection(a, b)
            if overlap >= DUPLICATE_IOU * (a[2] * a[3] + b[2] * b[3] - overlap):
                owner = previous
                break
        if owner is not None:
            item["duplicate_of"] = owner["id"]
        else:
            selected.append(item)
    return selected


def measure(detector, baseline_temporal, temporal, frame):
    candidates, passed_color = [], []
    width, height = int(frame.width()), int(frame.height())
    # One FOMO pass. Start from exactly the v3 candidate positions.
    predictions = detector.model.predict(frame)
    for index, item in enumerate(predictions, 1):
        item["id"] = index
        item["cls"] = detector.aliases.get(item["cls"], item["cls"])
        refine_candidate(detector, frame, item, width, height)
        candidates.append(item)
        needs_color = detector.require_color_confirm and detector.thresholds.get(item["cls"])
        if item["refined"] or not needs_color:
            passed_color.append(item)

    # Same frame and same FOMO/LAB pass for the original fixed-ROI v3 control.
    baseline = [dict(item, bbox=item.get("bbox_initial", item["bbox"]))
                for item in passed_color]
    baseline = baseline_temporal.update(baseline)
    objects = deduplicate(passed_color)
    tracked = []
    for item in objects:
        x, y, w, h = item.get("region", item["bbox"])
        tracked.append(dict(item, cx=x + w // 2, cy=y + h // 2))
    confirmed = temporal.update(tracked)
    for item, point in zip(objects, tracked):
        cls, cx, cy = temporal._point(point)
        item["temporal_hits"] = sum(1 for old in temporal.history
                                   if temporal._frame_matches(old, cls, cx, cy))
        item["temporal_window"] = len(temporal.history)
    # The production filter sees all classes. The diagnostic shows stool.
    return [[item for item in stage if item["cls"] == "stool"]
            for stage in (candidates, passed_color, baseline, confirmed)]


def measure_demo(detector, temporal, controller, control_module, frame, now):
    confirmed = temporal.update(detector.detect(frame, refine=True))
    previous_lock = controller.pos
    controller.update(confirmed, now)
    selected = []
    if controller.phase == "track":
        # When updating an existing lock, v3 breaks equal-distance ties in
        # favor of the last candidate. On acquisition it picks the first.
        anchor = previous_lock if previous_lock is not None else controller.pos
        best_distance = None
        for item in confirmed:
            if item["cls"] != controller.cls:
                continue
            x, y = control_module.detection_center(item)
            d2 = (x - anchor[0]) ** 2 + (y - anchor[1]) ** 2
            if best_distance is None or d2 < best_distance or (previous_lock is not None
                                                               and d2 == best_distance):
                best_distance = d2
                selected = [item]
    return {"selected": selected, "steer": controller.status()}


def send(usb, data):
    remaining = memoryview(data)
    while len(remaining):
        written = usb.send(remaining, timeout=1000)
        if not written:
            raise OSError("Diagnostic USB send timed out")
        remaining = remaining[written:]


def main():
    usb = pyb.USB_VCP()
    camera = camlib.Camera("QVGA")
    lock_errors = camera.lock()              # Same warm-up and lock as v3.
    exposure, gain, white_balance = camera.state()
    detector = make_detector()
    temporal = tinyml_roi.TemporalConsensus(
        cfg.TEMPORAL_WINDOW, cfg.TEMPORAL_MIN_HITS, cfg.TEMPORAL_MAX_DISTANCE_PX)
    controller = None
    if DEMO:
        import approach_control
        controller = approach_control.ApproachController(320, 240, **cfg.APPROACH_CONTROL)
    else:
        baseline_temporal = tinyml_roi.TemporalConsensus(
            cfg.TEMPORAL_WINDOW, cfg.TEMPORAL_MIN_HITS, cfg.TEMPORAL_MAX_DISTANCE_PX)
    settings = {"detector": detector.describe(), "threshold": cfg.FOMO_CONFIDENCE,
                "color_required": detector.require_color_confirm, "lab": cfg.STOOL_LAB_THRESHOLDS,
                "min_blob_pixels": cfg.STOOL_MIN_PIXELS, "hits": temporal.min_hits,
                "window": temporal.window, "radius_px": cfg.TEMPORAL_MAX_DISTANCE_PX,
                "exposure_us": exposure, "gain_db": gain, "white_balance": white_balance,
                "lock_errors": lock_errors, "roi_step_px": ROI_STEP_PX,
                "roi_max_steps": ROI_MAX_STEPS, "max_expanded_frame_share": MAX_EXPANDED_FRAME_SHARE,
                "duplicate_iou": DUPLICATE_IOU, "baseline": "v3 fixed ROI and FOMO center"}
    send(usb, b"STOOL PROBE READY\n")
    previous, fps, seq, previous_usb_ms = time.ticks_ms(), 0.0, 0, 0
    while usb.isconnected():
        frame = camera.snapshot()
        now = time.ticks_ms()
        if DEMO:
            stage_data = measure_demo(detector, temporal, controller, approach_control, frame, now)
        else:
            fomo, color, baseline, confirmed = measure(detector, baseline_temporal, temporal, frame)
            stage_data = {"fomo": fomo, "color": color, "baseline": baseline, "confirmed": confirmed}
        detection_done = time.ticks_ms()
        elapsed = time.ticks_diff(now, previous)
        if elapsed > 0 and seq:
            speed = 1000 / elapsed
            fps = speed if not fps else 0.8 * fps + 0.2 * speed
        previous = now
        header = {"seq": seq, "ms": now, "fps": round(fps, 1), "settings": settings,
                  "detect_ms": time.ticks_diff(detection_done, now),
                  "usb_ms": previous_usb_ms}
        header.update(stage_data)
        try:
            jpeg = camlib.jpeg_bytes(frame, 35)
        except (MemoryError, OSError):
            jpeg = b""
            gc.collect()
        usb_start = time.ticks_ms()
        encoded = json.dumps(header).encode()
        send(usb, MAGIC + struct.pack("<II", len(encoded), len(jpeg)) + encoded + jpeg)
        previous_usb_ms = time.ticks_diff(time.ticks_ms(), usb_start)
        seq += 1
        if seq % 10 == 0:
            gc.collect()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        import sys
        sys.print_exception(error)
        print("STOOL PROBE ERROR")
