"""Hand-held range test: FOMO score vs ToF distance on the real Nicla.

Runs a RAM-only program on the board (nothing written to the board drive):
auto exposure, FOMO threshold lowered to LOW_THR so near-misses show up, colour
check computed but not enforced.  Keep the sample in the image centre (inside
the circle = ToF zone) and slowly move the camera from ~10 cm to ~50 cm.

  python laptop/range_test.py OUTDIR [--seconds 240]
Window: Q/Esc quit.  Writes OUTDIR/frames.csv, OUTDIR/f_*.png (every 3rd frame)
and prints a distance-binned summary at the end.  Saved frames can be fed to
laptop/diagnose_stool_model.py --image.  The board's main.py is interrupted while
this runs; press reset (or power-cycle) afterwards to start it again.
"""
import argparse, csv, os, sys, time
import cv2, numpy as np, serial

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import live_detect as v  # start_board / next_message / stop_board / find_port

LOW_THR = 0.15
PASS = 0.60
CENTRE_R = 80          # px from image centre that counts as "the sample"
TOF_R = 57             # ToF cone radius at QVGA (from the viewer)

BOARD = b"""import sys, gc
for _m in ("camlib", "tinyml_roi", "detection_config"):
    if _m in sys.modules:
        del sys.modules[_m]
gc.collect()
import camlib, tinyml_roi, struct, time, pyb, json
import detection_config as cfg
cam = camlib.Camera(framesize="QVGA", pixformat="RGB565", warmup_ms=1500)
model = tinyml_roi.FomoModel(cfg.FOMO_MODEL_PATH, cfg.FOMO_LABELS_PATH,
                             threshold=LOW_THR, load_to_fb=cfg.FOMO_LOAD_TO_FB)
det = tinyml_roi.TinyMlRoiDetector(model, aliases=cfg.CLASS_ALIASES, roi_sizes=cfg.ROI_SIZES,
    default_roi=cfg.DEFAULT_ROI_SIZE, stool_thresholds=cfg.STOOL_LAB_THRESHOLDS,
    stool_min_pixels=cfg.STOOL_MIN_PIXELS, padding=cfg.BBOX_PADDING_PX,
    require_color_confirm=False)
tof = camlib.open_tof()
usb = pyb.USB_VCP()
def wa(d):
    m = memoryview(d)
    while len(m):
        n = usb.write(m)
        if not n:
            time.sleep_ms(5)
            continue
        m = m[n:]
seq = 0
fps = 0.0
tp = time.ticks_ms()
while True:
    img = cam.snapshot()
    t = time.ticks_ms()
    c = det.detect(img, refine=False)          # colour check only for the centre one (speed)
    c.sort(key=lambda d: -d["conf"])
    best = None
    for d in c:
        d["refined"] = -1
        if (d["cx"] - 160) ** 2 + (d["cy"] - 120) ** 2 <= CR * CR and best is None:
            best = d
    if best is not None:
        bl = img.find_blobs(cfg.STOOL_LAB_THRESHOLDS, roi=tuple(best["roi"]),
                            pixels_threshold=cfg.STOOL_MIN_PIXELS,
                            area_threshold=cfg.STOOL_MIN_PIXELS, merge=True)
        best["refined"] = 1 if bl else 0
    L = tinyml_roi._val(img.get_statistics(), "l_mean")
    exp, gain, wb = cam.state()
    dt = time.ticks_diff(t, tp)
    tp = t
    if dt > 0:
        fps = 0.8 * fps + 0.2 * 1000.0 / dt
    hdr = {"seq": seq, "ms": t, "tof": camlib.tof_read(tof), "L": L, "exp": exp,
           "gain": gain, "fps": round(fps, 1),
           "c": [[d["cx"], d["cy"], round(d["conf"], 3), d["refined"]]
                 + list(d.get("fomo_bbox") or [0, 0, 0, 0]) for d in c[:12]]}
    h = json.dumps(hdr).encode()
    try:
        j = camlib.jpeg_bytes(img, 70)
    except Exception:
        gc.collect()
        j = camlib.jpeg_bytes(img, 35)
    wa(b"NVD1")
    wa(struct.pack("<III", seq, len(h), len(j)))
    wa(h)
    wa(j)
    seq += 1
"""

BINS = [(0, 80), (80, 120), (120, 160), (160, 200), (200, 250), (250, 300), (300, 400), (400, 600)]


def centre_best(cands, w=320, h=240):
    best = None
    for cx, cy, conf, ref, *_ in cands:
        if (cx - w / 2) ** 2 + (cy - h / 2) ** 2 <= CENTRE_R ** 2 and (best is None or conf > best[2]):
            best = (cx, cy, conf, ref == 1)
    return best


def draw(img, hdr):
    out = img.copy()
    cv2.circle(out, (160, 120), TOF_R, (255, 0, 255), 1)
    cv2.circle(out, (160, 120), CENTRE_R, (120, 120, 120), 1)
    for cx, cy, conf, ref, fx, fy, fw, fh in hdr["c"]:
        col = (0, 255, 0) if conf >= PASS and ref == 1 else ((0, 200, 255) if conf >= PASS else (160, 160, 160))
        cv2.rectangle(out, (fx, fy), (fx + fw, fy + fh), col, 1)
        cv2.putText(out, "%.2f%s" % (conf, "x" if ref == 0 else ""), (fx, max(10, fy - 2)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.35, col, 1)
    b = centre_best(hdr["c"])
    txt = "centre %.2f  ToF %s  L %s  exp %s  %.1ffps" % (
        b[2] if b else 0.0, hdr["tof"], hdr["L"], hdr["exp"], hdr["fps"])
    cv2.putText(out, txt, (3, 12), cv2.FONT_HERSHEY_SIMPLEX, 0.38, (0, 255, 255), 1)
    return cv2.resize(out, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST)


def summary(rows):
    print("\n거리(ToF)별 결과 - 화면 가운데(반경 %dpx) 후보 기준" % CENTRE_R)
    print("%-11s %6s %10s %10s %10s %8s" % ("ToF mm", "frames", "점수 중앙값", "통과(>=0.6)", "색확인", "밝기L"))
    for lo, hi in BINS:
        rs = [r for r in rows if r["tof"] is not None and lo <= r["tof"] < hi]
        if not rs:
            continue
        sc = [r["centre_conf"] for r in rs]
        ok = [r for r in rs if r["centre_conf"] >= PASS]
        print("%4d-%-6d %6d %10.2f %9.0f%% %9.0f%% %8.0f" % (
            lo, hi, len(rs), float(np.median(sc)), 100.0 * len(ok) / len(rs),
            100.0 * sum(1 for r in ok if r["centre_ref"]) / max(1, len(ok)),
            float(np.median([r["L"] for r in rs if r["L"] is not None] or [0]))))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("outdir")
    ap.add_argument("--seconds", type=float, default=240)
    a = ap.parse_args()
    os.makedirs(a.outdir, exist_ok=True)
    port = serial.Serial(v.find_port(), 115200, timeout=1)
    v.start_board(port, b"LOW_THR = %r\nCR = %d\n" % (LOW_THR, CENTRE_R) + BOARD)
    rows = []
    f = open(os.path.join(a.outdir, "frames.csv"), "w", newline="")
    wr = csv.writer(f)
    wr.writerow(["t", "seq", "tof", "L", "exp", "gain", "fps", "centre_conf", "centre_ref",
                 "max_conf", "n_cands", "cands"])
    t0 = time.time()
    try:
        while time.time() - t0 < a.seconds:
            hdr, img = v.next_message(port)
            b = centre_best(hdr["c"])
            row = {"tof": hdr["tof"], "L": hdr["L"], "centre_conf": b[2] if b else 0.0,
                   "centre_ref": bool(b and b[3])}
            rows.append(row)
            wr.writerow([round(time.time() - t0, 2), hdr["seq"], hdr["tof"], hdr["L"], hdr["exp"],
                         hdr["gain"], hdr["fps"], row["centre_conf"], int(row["centre_ref"]),
                         max([c[2] for c in hdr["c"]] or [0]), len(hdr["c"]), hdr["c"]])
            if hdr["seq"] % 3 == 0:
                cv2.imwrite(os.path.join(a.outdir, "f_%05d_tof%s.png" % (hdr["seq"], hdr["tof"])), img)
            if hdr["seq"] % 10 == 0:
                print("[%4d] ToF %4s mm  가운데 점수 %.2f%s  밝기 L %s  노출 %s us" % (
                    hdr["seq"], hdr["tof"], row["centre_conf"],
                    "" if row["centre_ref"] or not b else " (색X)", hdr["L"], hdr["exp"]), flush=True)
            cv2.imshow("Nicla range test (Q to quit)", draw(img, hdr))
            if cv2.waitKey(1) & 0xFF in (ord("q"), 27):
                break
    finally:
        v.stop_board(port)
        port.close()
        f.close()
        cv2.destroyAllWindows()
        summary(rows)


if __name__ == "__main__":
    main()
