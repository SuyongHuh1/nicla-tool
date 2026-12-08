"""Temporary Nicla probe using the detector and settings installed on the board."""

import gc
import json
import struct
import time

import pyb

import camlib
import detection_config as cfg
import tinyml_roi

# The USB viewer prepends the shared module when uploading this RAM probe.
if "BoxSmoother" not in globals():
    from stool_regions import BoxSmoother, STOOL_REGION_LAB, ROI_STEP_PX, ROI_MAX_STEPS, stool_regions


MAGIC = b"NVS3"
DEMO = globals().get("DEMO", False)


def make_detector():
    detector = tinyml_roi.create_detector(cfg)
    if detector.name != "tinyml_roi":
        raise RuntimeError("FOMO did not load: %s" % detector.describe())
    return detector


def fixed_roi_candidate(detector, frame, item, width, height):
    roi = tinyml_roi.center_roi(item["cx"], item["cy"],
                                detector.roi_sizes.get(item["cls"], detector.default_roi),
                                width, height)
    item["roi_initial"] = roi
    item["roi"] = roi
    item["bbox"] = roi
    item["refined"] = False
    label = item["cls"]
    thresholds = detector.thresholds.get(label)
    if thresholds:
        minimum = detector.min_pixels.get(label, 80)
        blobs = frame.find_blobs(thresholds, roi=roi, pixels_threshold=minimum,
                                 area_threshold=minimum, merge=True)
        blob = tinyml_roi.choose_blob(blobs, item["cx"], item["cy"])
        if blob is not None:
            rect = tinyml_roi._blob_rect(blob)
            item["bbox"] = tinyml_roi.padded_rect(rect, detector.padding, width, height)
            item["refined"] = True
    return item


def measure(detector, baseline_temporal, temporal, smoother, frame):
    candidates, baseline = [], []
    width, height = int(frame.width()), int(frame.height())
    # One FOMO pass. Start from exactly the v3 candidate positions.
    predictions = detector.model.predict(frame)
    for index, item in enumerate(predictions, 1):
        item["id"] = index
        item["cls"] = detector.aliases.get(item["cls"], item["cls"])
        if item["cls"] == "stool":
            candidates.append(dict(item))
        fixed_roi_candidate(detector, frame, item, width, height)
        needs_color = detector.require_color_confirm and detector.thresholds.get(item["cls"])
        if item["refined"] or not needs_color:
            baseline.append(item)

    baseline = baseline_temporal.update(baseline)
    objects = stool_regions(frame, candidates, detector.roi_sizes.get("stool", detector.default_roi),
                            detector.min_pixels.get("stool", 80))
    confirmed = smoother.update(temporal.update(objects))
    return candidates, objects, [item for item in baseline if item["cls"] == "stool"], confirmed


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
        smoother = BoxSmoother(cfg.TEMPORAL_MAX_DISTANCE_PX)
    settings = {"detector": detector.describe(), "threshold": cfg.FOMO_CONFIDENCE,
                "color_required": detector.require_color_confirm, "lab": cfg.STOOL_LAB_THRESHOLDS,
                "min_blob_pixels": cfg.STOOL_MIN_PIXELS, "hits": temporal.min_hits,
                "window": temporal.window, "radius_px": cfg.TEMPORAL_MAX_DISTANCE_PX,
                "exposure_us": exposure, "gain_db": gain, "white_balance": white_balance,
                "lock_errors": lock_errors, "roi_step_px": ROI_STEP_PX,
                "roi_max_steps": ROI_MAX_STEPS, "region_lab": STOOL_REGION_LAB,
                "roi_size": detector.roi_sizes.get("stool", detector.default_roi),
                "baseline": "v3 fixed ROI and FOMO center"}
    send(usb, b"STOOL PROBE READY\n")
    previous, fps, seq, previous_usb_ms = time.ticks_ms(), 0.0, 0, 0
    while usb.isconnected():
        frame = camera.snapshot()
        now = time.ticks_ms()
        if DEMO:
            stage_data = measure_demo(detector, temporal, controller, approach_control, frame, now)
        else:
            fomo, color, baseline, confirmed = measure(detector, baseline_temporal, temporal, smoother, frame)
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
