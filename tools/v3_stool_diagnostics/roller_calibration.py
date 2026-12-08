"""Integer QVGA roller calibration shared by desktop and OpenMV."""

import json


CALIBRATION_FILE = "roller_calibration.json"


def decode_calibration(data):
    left, right = tuple(data["left"]), tuple(data["right"])
    lead, span = data["lead_px"], data["min_span_px"]
    x0, y0 = left
    x1, y1 = right
    if (data.get("version") != 1 or any(type(v) is not int for v in left + right + (lead, span))
            or not 0 <= x0 < x1 < 320 or not 0 <= lead <= min(y0, y1)
            or max(y0, y1) >= 240 or not 1 <= span <= x1 - x0 + 1):
        raise ValueError("Invalid 320x240 roller calibration")
    return left, right, lead, span


def load_calibration(path=CALIBRATION_FILE):
    with open(path, "r") as file:
        return decode_calibration(json.load(file))
