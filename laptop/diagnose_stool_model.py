"""Offline replica of the Nicla stool pipeline, for diagnosing missed / false detections.

FOMO (models/fomo_stool_v1.tflite, run with LiteRT) -> the board's own
tinyml_roi colour check (via tests/board_shim) -> match against the reviewed
YOLO labels of datasets/stool_public/v1.  Then the same images are re-run with
the object made smaller (camera higher / farther away), darker or brighter,
and with lower FOMO thresholds.

    pip install ai-edge-litert opencv-python numpy    # Python <= 3.13
    python laptop/diagnose_stool_model.py             # dataset report
    python laptop/diagnose_stool_model.py --image f.png [--out heat.png]
        # 12x12 stool heatmap of one QVGA frame (e.g. saved by range_test.py)

Board check (2026-12-05): the Nicla's FOMO scores on a captured frame matched
this script's to within ~0.05, so results here carry over to the board.
"""
import argparse
import json
import os
import sys

import cv2
import numpy as np
from ai_edge_litert.interpreter import Interpreter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))
sys.path.insert(0, os.path.join(ROOT, "nicla"))
import board_shim  # noqa: E402

board_shim.install()
import detection_config as cfg  # noqa: E402
import tinyml_roi  # noqa: E402

DATA = os.path.join(ROOT, "datasets", "stool_public", "v1")
interp = Interpreter(os.path.join(ROOT, "models", "fomo_stool_v1.tflite"))
interp.allocate_tensors()
IN = interp.get_input_details()[0]
OUT = interp.get_output_details()[0]
OSCALE, OZERO = OUT["quantization"]
GRID = OUT["shape"][1]


def heatmap(bgr):
    """Stool probability per FOMO cell (GRID x GRID).  Same resize as training."""
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    x = cv2.resize(rgb, (96, 96), interpolation=cv2.INTER_AREA)
    interp.set_tensor(IN["index"], x[None].astype(np.uint8))
    interp.invoke()
    q = interp.get_tensor(OUT["index"])[0].astype(np.float32)
    return ((q - OZERO) * OSCALE)[..., 1]


class TfliteModel:
    """Stands in for tinyml_roi.FomoModel: cells >= thr, 8-connected, max score."""
    api = "litert"
    model_path = "fomo_stool_v1.tflite"

    def __init__(self, thr):
        self.thr = thr

    def predict(self, img):
        h, w = img.height(), img.width()
        p = heatmap(img.bgr)
        n, lab, st, _ = cv2.connectedComponentsWithStats((p >= self.thr).astype(np.uint8),
                                                         connectivity=8)
        cw, ch = w / GRID, h / GRID
        out = []
        for i in range(1, n):
            gx, gy, gw, gh = st[i][:4]
            out.append({"cls": "stool", "class_id": 1,
                        "fomo_bbox": [int(gx * cw), int(gy * ch), int(gw * cw), int(gh * ch)],
                        "cx": int((gx + gw / 2) * cw), "cy": int((gy + gh / 2) * ch),
                        "conf": float(p[lab == i].max()), "source": "fomo"})
        return out


def make_detector(thr, require_color):
    return tinyml_roi.TinyMlRoiDetector(
        TfliteModel(thr), aliases=cfg.CLASS_ALIASES, roi_sizes=cfg.ROI_SIZES,
        default_roi=cfg.DEFAULT_ROI_SIZE, stool_thresholds=cfg.STOOL_LAB_THRESHOLDS,
        stool_min_pixels=cfg.STOOL_MIN_PIXELS, padding=cfg.BBOX_PADDING_PX,
        require_color_confirm=require_color)


def load(split_dir):
    """(image, GT boxes xyxy, mask) per sample.  GT = the reviewed YOLO label file
    (46 training rows have no segmentation_bbox_xyxy_px in metadata)."""
    out = []
    for line in open(os.path.join(split_dir, "metadata.jsonl"), encoding="utf-8"):
        r = json.loads(line)
        W, H = r.get("image_size", [320, 240])
        boxes = []
        with open(os.path.join(split_dir, r["label"])) as f:
            for row in f:
                p = row.split()
                if len(p) == 5:
                    cx, cy, bw, bh = (float(v) for v in p[1:])
                    boxes.append([(cx - bw / 2) * W, (cy - bh / 2) * H,
                                  (cx + bw / 2) * W, (cy + bh / 2) * H])
        mask = cv2.imread(os.path.join(split_dir, r["mask"]), cv2.IMREAD_GRAYSCALE)
        out.append((cv2.imread(os.path.join(split_dir, r["image"])), boxes, mask))
    return out


def transform(bgr, boxes, scale=1.0, gain=1.0):
    """gain: brightness factor.  scale < 1: shrink the frame around its centre and
    fill the border with the floor's median colour (object looks as from farther)."""
    img = bgr
    if gain != 1.0:
        img = np.clip(img.astype(np.float32) * gain, 0, 255).astype(np.uint8)
    if scale == 1.0:
        return img, boxes
    h, w = img.shape[:2]
    sw, sh = int(w * scale), int(h * scale)
    small = cv2.resize(img, (sw, sh), interpolation=cv2.INTER_AREA)
    x0, y0 = (w - sw) // 2, (h - sh) // 2
    fill = [int(v) for v in np.median(img.reshape(-1, 3), axis=0)]
    canvas = cv2.copyMakeBorder(small, y0, h - sh - y0, x0, w - sw - x0,
                                cv2.BORDER_CONSTANT, value=fill)
    canvas = cv2.GaussianBlur(canvas, (0, 0), 0.6)
    return canvas, [[x0 + b[0] * scale, y0 + b[1] * scale,
                     x0 + b[2] * scale, y0 + b[3] * scale] for b in boxes]


def match(dets, boxes, pad=8):
    used, tp = set(), 0
    for d in dets:
        for i, b in enumerate(boxes):
            if i not in used and b[0] - pad <= d["cx"] <= b[2] + pad \
                    and b[1] - pad <= d["cy"] <= b[3] + pad:
                used.add(i)
                tp += 1
                break
    return tp, len(dets) - tp, len(boxes) - len(used)


def run(data, thr=None, scale=1.0, gain=1.0):
    thr = cfg.FOMO_CONFIDENCE if thr is None else thr
    res = {}
    for name, req in (("FOMO", False), ("FOMO+colour", True)):
        det = make_detector(thr, req)
        TP = FP = FN = 0
        for bgr, boxes, _ in data:
            img, nb = transform(bgr, boxes, scale, gain)
            tp, fp, fn = match(det.detect(board_shim.Image(img), refine=True), nb)
            TP, FP, FN = TP + tp, FP + fp, FN + fn
        res[name] = (TP, FP, FN)
    return res


def fmt(res):
    return "   ".join("%s: recall %3.0f%% precision %3.0f%% (TP %d FP %d FN %d)" % (
        k, 100.0 * tp / max(1, tp + fn), 100.0 * tp / max(1, tp + fp), tp, fp, fn)
        for k, (tp, fp, fn) in res.items())


def colour_report(data):
    lmin, lmax, amin, amax, bmin, bmax = cfg.STOOL_LAB_THRESHOLDS[0]
    frac, Ls = [], []
    for bgr, boxes, mask in data:
        if mask is None or not boxes or mask.max() == 0:
            continue
        lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
        m = mask > 0
        L = lab[..., 0][m] * 100 / 255
        A, B = lab[..., 1][m] - 128, lab[..., 2][m] - 128
        frac.append(((L >= lmin) & (L <= lmax) & (A >= amin) & (A <= amax)
                     & (B >= bmin) & (B <= bmax)).mean())
        Ls.append(np.median(L))
    return "stool pixels inside %s: median %.0f%%, stool L (5-95%%) %.0f-%.0f" % (
        cfg.STOOL_LAB_THRESHOLDS[0], 100 * np.median(frac),
        np.percentile(Ls, 5), np.percentile(Ls, 95))


def dataset_report():
    train = load(os.path.join(DATA, "train"))
    ev = load(os.path.join(DATA, "evaluation", "inference_e01"))
    alld = train + ev
    sizes = [max(b[2] - b[0], b[3] - b[1]) for _, boxes, _ in alld for b in boxes]
    print("threshold %.2f, ROI colour check %s" % (cfg.FOMO_CONFIDENCE, cfg.STOOL_LAB_THRESHOLDS))
    print("\n[1] as captured")
    print("  train (%d): %s" % (len(train), fmt(run(train))))
    print("  eval  (%d):  %s" % (len(ev), fmt(run(ev))))
    print("\n[2] colour:", colour_report(alld))
    print("\n[3] object smaller in the frame (training objects: median %d px, 10-90%% %d-%d px)"
          % (np.median(sizes), np.percentile(sizes, 10), np.percentile(sizes, 90)))
    for s in (0.8, 0.6, 0.45, 0.35, 0.25):
        print("  ~%3d px: %s" % (np.median(sizes) * s, fmt(run(alld, scale=s))))
    print("\n[4] brightness")
    for g in (0.6, 0.8, 1.25, 1.5):
        print("  x%.2f: %s" % (g, fmt(run(alld, gain=g))))
    print("\n[5] lower FOMO threshold")
    for t in (0.5, 0.4):
        print("  %.2f: %s" % (t, fmt(run(alld, thr=t))))


def image_report(path, out=None):
    bgr = cv2.imread(path)
    p = heatmap(bgr)
    np.set_printoptions(precision=1, suppress=True, linewidth=150)
    print("stool heat %dx%d (top row first):" % p.shape)
    print(p)
    if out:
        h, w = bgr.shape[:2]
        heat = cv2.resize((p * 255).astype(np.uint8), (w, h), interpolation=cv2.INTER_NEAREST)
        over = cv2.addWeighted(bgr, 0.45, cv2.applyColorMap(heat, cv2.COLORMAP_JET), 0.55, 0)
        for gy in range(GRID):
            for gx in range(GRID):
                cv2.putText(over, "%.1f" % p[gy, gx], (int((gx + 0.15) * w / GRID), int((gy + 0.65) * h / GRID)),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.28, (255, 255, 255), 1)
        cv2.imwrite(out, np.hstack([bgr, over]))
        print("saved", out)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", help="one QVGA frame: print (and --out: draw) its stool heatmap")
    ap.add_argument("--out")
    a = ap.parse_args()
    if a.image:
        image_report(a.image, a.out)
    else:
        dataset_report()
