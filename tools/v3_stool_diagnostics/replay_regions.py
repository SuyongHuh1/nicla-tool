"""Replay connected regions on recorded camera JPEGs with saved board candidates."""

import argparse
import json
from pathlib import Path
import sys
from zipfile import ZipFile

import cv2
import numpy as np

from roller_contact import add_roller_arguments, camera_lab, draw_roller_threshold, lab_components, roller_from_args

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "nicla"))

from stool_regions import BoxSmoother, STOOL_REGION_LAB, stool_regions
from tinyml_roi import TemporalConsensus


class Blob:
    def __init__(self, rect, count, center):
        self.box, self.count, self.center = rect, int(count), center

    def rect(self):
        return self.box

    def pixels(self):
        return self.count

    def cx(self):
        return int(round(self.center[0]))

    def cy(self):
        return int(round(self.center[1]))


class RecordedFrame:
    """OpenMV-compatible blob calls backed by OpenCV CIE Lab on JPEG frames."""

    def __init__(self, bgr):
        self.lab = camera_lab(bgr)

    def width(self):
        return self.lab.shape[1]

    def height(self):
        return self.lab.shape[0]

    def find_blobs(self, thresholds, *, roi, pixels_threshold, area_threshold, merge):
        if merge:
            raise ValueError("The replay expects unmerged color components")
        x, y, w, h = roi
        _, _, stats, centers = lab_components(self.lab[y:y + h, x:x + w], thresholds)
        blobs = []
        for (bx, by, bw, bh, pixels), (cx, cy) in zip(stats[1:], centers[1:]):
            if pixels >= pixels_threshold and bw * bh >= area_threshold:
                blobs.append(Blob(tuple(int(v) for v in (x + bx, y + by, bw, bh)), pixels,
                                  (x + cx, y + cy)))
        return blobs


def compare_recording(log_path, raw_path, roller=None):
    """Yield replay results paired to original v3 output by sequence number."""
    temporal = smoother = None
    previous_seq = None
    with log_path.open(encoding="utf-8") as log, ZipFile(raw_path) as archive:
        names = set(archive.namelist())
        for line in log:
            row = json.loads(line)
            seq = row["seq"]
            name = f"{seq:06d}.jpg"
            if name not in names:
                continue
            bgr = cv2.imdecode(np.frombuffer(archive.read(name), np.uint8), cv2.IMREAD_COLOR)
            if bgr is None:
                raise ValueError(f"Invalid JPEG {name} in {raw_path}")
            settings = row.get("settings", {})
            if previous_seq is None or seq != previous_seq + 1:
                temporal = TemporalConsensus(settings.get("window", 5), settings.get("hits", 3),
                                             settings.get("radius_px", 32))
                smoother = BoxSmoother(settings.get("radius_px", 32))
            previous_seq = seq
            source = "fomo" if "fomo" in row else "det"
            seeds = [dict(item, id=item.get("id", i)) for i, item in enumerate(row[source], 1)
                     if item["cls"] == "stool" and item.get("fomo_bbox")]
            frame = RecordedFrame(bgr)
            minimum = settings.get("min_blob_pixels", 120)
            thresholds = settings.get("region_lab", STOOL_REGION_LAB)
            objects = stool_regions(frame, seeds, settings.get("roi_size", (112, 112)), minimum,
                                    thresholds=thresholds)
            result = {"seq": seq, "seed_source": source, "seeds": len(seeds),
                      "baseline": row.get("baseline", row.get("selected", [])),
                      "regions": objects, "confirmed": smoother.update(temporal.update(objects))}
            if roller is not None:
                result["roller_contact"] = roller.evaluate(frame.lab, result["confirmed"], thresholds,
                                                           min_blob_pixels=minimum)
            yield result, bgr


def save_sheet(path, examples):
    if not examples:
        raise ValueError("None of the requested frame numbers were found")
    colors = [(228, 231, 236), (90, 195, 250), (128, 232, 148)]
    rows = []
    for result, image in examples:
        baseline, confirmed = result["baseline"], result["confirmed"]
        tiles = []
        for index, (label, detections, color) in enumerate(zip(
            (f"Frame {result['seq']}  |  Camera", f"v3 recorded  |  {len(baseline)}",
             f"New replay  |  {len(confirmed)}"), ([], baseline, confirmed), colors
        )):
            tile = image.copy()
            for item in detections:
                x, y, w, h = item["bbox"]
                cv2.rectangle(tile, (x, y), (x + w - 1, y + h - 1), color, 2)
            if index == 2 and "roller_contact" in result:
                draw_roller_threshold(tile, result["roller_contact"])
            tile = cv2.copyMakeBorder(tile, 28, 0, 0, 0, cv2.BORDER_CONSTANT, value=(28, 30, 34))
            cv2.putText(tile, label, (9, 19), cv2.FONT_HERSHEY_SIMPLEX, .52, color, 1, cv2.LINE_AA)
            tiles.append(tile)
        rows.append(np.hstack(tiles))
    ok, encoded = cv2.imencode(path.suffix, np.vstack(rows))
    if not ok:
        raise ValueError(f"Cannot encode {path}")
    path.write_bytes(encoded.tobytes())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("--frames", type=int, nargs="+", required=True, help="Camera sequence numbers")
    parser.add_argument("--sheet", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="New JSONL file with the results for all frames")
    add_roller_arguments(parser)
    args = parser.parse_args()
    try:
        roller = roller_from_args(args)
    except ValueError as error:
        parser.error(str(error))
    if roller is None and args.roller_line_angle:
        parser.error("Roller angle requires --roller-line-y for replay")
    raw = args.log.with_name(args.log.stem + "_raw.zip")
    requested = set(args.frames)
    examples = []
    with args.out.open("x", encoding="utf-8") as out:
        for result, image in compare_recording(args.log, raw, roller):
            out.write(json.dumps(result) + "\n")
            if result["seq"] in requested:
                examples.append((result, image))
    missing = requested - {result["seq"] for result, _ in examples}
    if missing:
        parser.error(f"No camera JPEG for frames {sorted(missing)}")
    save_sheet(args.sheet, examples)


if __name__ == "__main__":
    main()
