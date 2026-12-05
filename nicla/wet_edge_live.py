"""Standalone OpenMV USB preview. Can also run in RAM from laptop/wet_edge_viewer.py."""

import gc
import struct
import time
import pyb

try:
    import ujson as json
except ImportError:
    import json

if "camlib" not in globals():
    import camlib

if "GRID_W" not in globals():
    from wet_edge_core import GRID_W, GRID_H, COEF_SCALE, infer, region_geometry, sample, score_percent


def write_all(usb, data):
    view = memoryview(data)
    while len(view):
        written = usb.send(view, timeout=2000)
        if not written:
            raise OSError("USB frame send timed out")
        view = view[written:]


def sample_frame(frame, width, height):
    # Linear indexing returns an RGB tuple or a packed RGB565 word by firmware.
    if isinstance(frame[0], tuple):
        return sample(lambda x, y: frame[y * width + x], width, height)
    def rgb565(x, y):
        word = frame[y * width + x]
        return ((word >> 11) << 3, ((word >> 5) & 63) << 2, (word & 31) << 3)
    return sample(rgb565, width, height)


def wait_command(usb, expected):
    started = time.ticks_ms()
    line = bytearray()
    while usb.isconnected() and time.ticks_diff(time.ticks_ms(), started) < 6000:
        part = usb.read(1)
        if part == b"\n":
            if line == expected:
                return
            raise ValueError("Unexpected USB capture command")
        if part:
            line.extend(part)
            if len(line) > 12:
                raise ValueError("USB capture command too long")
        else:
            time.sleep_ms(1)
    raise OSError("Host did not send " + expected.decode())


def snap(cam, settle):
    for _ in range(settle):
        cam.snapshot()
    return cam.snapshot()


def wet_live(model, mode="single", led_pin=None, settle=1, limit=0, host_led=False):
    if model.get("grid") != [GRID_W, GRID_H] or model.get("scale") != COEF_SCALE:
        raise ValueError("Model and runtime grid or coefficient scale differ")
    if mode == "pair" and bool(led_pin) == bool(host_led):
        raise ValueError("Pair mode needs exactly one LED controller")
    illum = camlib.Illuminator(led_pin) if mode == "pair" and not host_led else None
    if illum and not illum.available():
        raise RuntimeError("LED control pin unavailable")
    weights = model["models"][mode]
    usb = pyb.USB_VCP()
    cam = camlib.Camera("QVGA", "RGB565", warmup_ms=1200)
    if host_led:
        write_all(usb, b"WET EDGE WARMUP\n")
        wait_command(usb, b"LOCK")
        started = time.ticks_ms()
        while time.ticks_diff(time.ticks_ms(), started) < 450:
            cam.snapshot()
    lock_errors = cam.lock()
    write_all(usb, b"WET EDGE READY\n")
    seq, fps = 0, 0.0
    last = time.ticks_ms()
    try:
        while not limit or seq < limit:
            if not usb.isconnected():
                time.sleep_ms(30)
                continue
            start = time.ticks_ms()
            if host_led:
                wait_command(usb, b"OFF")
            elif illum:
                illum.set(False)
            frame = snap(cam, settle if mode == "pair" else 0)
            off_time = time.ticks_ms()
            if host_led:
                write_all(usb, b"WET OFF CAPTURED\n")
            width, height = frame.width(), frame.height()
            primary = sample_frame(frame, width, height)
            secondary = None
            off_jpeg = None
            pair_gap = None
            if host_led:
                # Hold an independent copy across the next sensor capture.
                off_jpeg = bytes(camlib.jpeg_bytes(frame, 45))
                wait_command(usb, b"ON")
                frame = snap(cam, settle)
                pair_gap = time.ticks_diff(time.ticks_ms(), off_time)
                write_all(usb, b"WET ON CAPTURED\n")
                secondary = sample_frame(frame, width, height)
            elif illum:
                illum.set(True)
                frame = snap(cam, settle)
                pair_gap = time.ticks_diff(time.ticks_ms(), off_time)
                secondary = sample_frame(frame, width, height)
                illum.set(False)
            ready = time.ticks_ms()
            logit, mask = infer(primary, weights, secondary)
            geometry = region_geometry(mask, width, height)
            inferred = time.ticks_ms()
            lit = bool(geometry) if weights.get("region_only", False) else logit >= weights["threshold"]
            det = []
            if lit and geometry:
                det = [{"cls": "liquid", "bbox": geometry[:4], "cx": geometry[4],
                        "cy": geometry[5], "refined": True}]
            jpeg = camlib.jpeg_bytes(frame, 50)
            header = {"v": 1, "w": width, "h": height, "det": det,
                      "pipeline": "nicla_wet_" + mode, "detector": "wet_fixed_point",
                      "decision": "region" if weights.get("region_only", False) else "scene",
                      "wet": lit, "wet_score": score_percent(logit), "score_logit": logit,
                      "grid": [GRID_W, GRID_H], "fps": round(fps, 1),
                      "capture_ms": time.ticks_diff(ready, start),
                      "inference_ms": time.ticks_diff(inferred, ready), "lock_errors": lock_errors,
                      "pair_gap_ms": pair_gap, "led_control": "uno_usb" if host_led else ("nicla_gpio" if illum else "fixed"),
                      "off_jpeg_size": len(off_jpeg) if off_jpeg is not None else 0,
                      "mask": "".join("1" if cell else "0" for cell in mask)}
            encoded = json.dumps(header).encode()
            write_all(usb, b"NVU2" + struct.pack("<III", seq, len(encoded), len(jpeg)))
            write_all(usb, encoded)
            write_all(usb, jpeg)
            if off_jpeg is not None:
                write_all(usb, off_jpeg)
            seq += 1
            now = time.ticks_ms()
            interval = time.ticks_diff(now, last)
            if interval > 0:
                fps = (0.82 * fps + 0.18 * (1000 / interval)) if fps else 1000 / interval
            last = now
            if seq % 20 == 0:
                gc.collect()
    finally:
        if illum:
            illum.set(False)


if __name__ == "__main__":
    with open("wet_edge_model.json") as model_file:
        wet_live(json.load(model_file))
