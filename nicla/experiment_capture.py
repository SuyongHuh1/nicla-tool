"""OpenMV IDE capture: calibration image or locked-exposure LED pairs.
Copy camlib.py alongside this file. Edit MODE, LABEL and LED settings below.
Captures go to a NEW directory on the board; no existing files are overwritten.
"""
import os
import time
import json
import camlib

MODE = "calibration"       # "calibration" or "wet"
LABEL = "floor"            # e.g. floor, water_room_on, water_room_off, dry_pet
LED_PIN = "D0"             # external LED DRIVER input; never power LEDs from GPIO
ACTIVE_HIGH = True
PREVIEW_SECONDS = 10       # arrange scene while watching OpenMV framebuffer
SETTLE_FRAMES = 2          # discard after every illumination change
PAIR_COUNT = 5
JPEG_QUALITY = 90
# Optional manual exposure; None uses the value settled during warmup.
EXPOSURE_US = None
# Record actual mounting measurements when known.
CAMERA_HEIGHT_MM = None
CAMERA_TILT_DEG = None
FLOOR_ID = "unknown"

def new_directory():
    root = "experiment_captures"
    if root not in os.listdir():
        os.mkdir(root)
    for n in range(1, 10000):
        name = "%s_%s_%04d" % (MODE, LABEL, n)
        if name not in os.listdir(root):
            path = root + "/" + name
            os.mkdir(path)
            return path
    raise RuntimeError("No free capture directory")

def stable_frame(cam, light, on):
    light.set(on)
    for _ in range(SETTLE_FRAMES):
        cam.snapshot()
    return cam.snapshot()

def save_frame(path, img):
    with open(path, "wb") as f:
        f.write(camlib.jpeg_bytes(img, JPEG_QUALITY))

def main():
    if MODE not in ("calibration", "wet"):
        raise ValueError("MODE must be calibration or wet")
    if not LABEL or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for c in LABEL):
        raise ValueError("LABEL: use letters, numbers, underscore or hyphen")
    if PAIR_COUNT < 1 or SETTLE_FRAMES < 1:
        raise ValueError("PAIR_COUNT and SETTLE_FRAMES must be >= 1")
    light = camlib.Illuminator(LED_PIN, active_high=ACTIVE_HIGH)
    try:
        if MODE == "wet" and not light.available():
            raise RuntimeError("External LED unavailable; check LED_PIN")
        # Settle auto exposure with illumination ON to reduce lit-frame clipping.
        light.set(MODE == "wet")
        cam = camlib.Camera(framesize="QVGA", warmup_ms=2000)
        errors = cam.lock(exposure_us=EXPOSURE_US)
        if errors:
            raise RuntimeError("Camera lock failed: " + str(errors))
        exp, gain, wb = cam.state()
        print("Locked exposure/gain/WB:", exp, gain, wb)
        print("Preview %d seconds; then keep camera, light and scene STILL." % PREVIEW_SECONDS)
        start = time.ticks_ms()
        while time.ticks_diff(time.ticks_ms(), start) < PREVIEW_SECONDS * 1000:
            cam.snapshot()
        directory = new_directory()
        meta = {
            "mode": MODE, "label": LABEL, "floor": FLOOR_ID,
            "camera_height_mm": CAMERA_HEIGHT_MM, "camera_tilt_deg": CAMERA_TILT_DEG,
            "image_size": [320, 240], "exposure_us": exp, "gain_db": gain,
            "rgb_gain_db": wb, "lock_errors": errors, "led_pin": LED_PIN,
            "active_high": ACTIVE_HIGH, "settle_frames": SETTLE_FRAMES,
            "jpeg_quality": JPEG_QUALITY, "pairs": [], "complete": False,
        }
        # Keep a partial record if capture is interrupted.
        with open(directory + "/session.json", "w") as f:
            json.dump(meta, f)
        if MODE == "calibration":
            filename = "floor.jpg"
            save_frame(directory + "/" + filename, stable_frame(cam, light, False))
            meta["image"] = filename
        else:
            for i in range(PAIR_COUNT):
                on_name = "pair_%03d_on.jpg" % (i + 1)
                off_name = "pair_%03d_off.jpg" % (i + 1)
                save_frame(directory + "/" + on_name, stable_frame(cam, light, True))
                save_frame(directory + "/" + off_name, stable_frame(cam, light, False))
                meta["pairs"].append({"on": on_name, "off": off_name})
                with open(directory + "/session.json", "w") as f:
                    json.dump(meta, f)
                print("Saved pair", i + 1)
        meta["complete"] = True
        with open(directory + "/session.json", "w") as f:
            json.dump(meta, f)
        print("DONE:", directory)
        print("Stop the script, then copy this directory from the board to the PC.")
    finally:
        light.set(False)

main()
