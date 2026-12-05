"""Reproduce the Nicla urine area model using released OFF/ON pairs and AI masks."""

import argparse
from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import sys

import cv2
import numpy as np


ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "datasets" / "urine_public" / "v1"
sys.path.insert(0, str(ROOT / "nicla"))
import wet_edge_core as core


@dataclass
class Bundle:
    name: str
    puddle: str
    concentration: str
    sample: int
    wet: bool
    visible: bool
    off: np.ndarray
    on: np.ndarray
    mask: np.ndarray

    @property
    def shape(self):
        return self.off.shape[:2]


def verify_dataset(root):
    checksums = (root / "checksums.sha256").read_text(encoding="ascii")
    for line in checksums.splitlines():
        expected, relative = line.split("  ", maxsplit=1)
        actual = sha256((root / relative).read_bytes()).hexdigest()
        if actual != expected:
            raise ValueError(f"Dataset checksum mismatch: {relative}")


def load_dataset(root):
    manifest = (root / "manifest.jsonl").read_text(encoding="utf-8")
    records = []
    names = set()
    for line in manifest.splitlines():
        row = json.loads(line)
        name = row["bundle_id"]
        if name in names:
            raise ValueError(f"Duplicate capture bundle: {name}")
        names.add(name)
        off = read_image(root / row["off"])
        on = read_image(root / row["on"])
        mask = read_image(root / row["ai_mask"])[..., 0] > 0
        if off.shape != on.shape or off.shape[:2] != mask.shape:
            raise ValueError(f"OFF, ON or mask has a different size: {name}")
        wet, visible = row["wet"], row["visible_boundary"]
        if (not wet and (visible or mask.any())) or (visible and not mask.any()):
            raise ValueError(f"AI reference conflicts with capture metadata: {name}")
        records.append(Bundle(name, row["puddle_id"], row["concentration_id"], row["sample"],
                              wet, visible, off, on, mask))
    # The released manifest order matches the original directory traversal.
    return records


def read_image(path):
    encoded = np.fromfile(str(path), dtype=np.uint8)
    image = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
    if image is None:
        raise RuntimeError("cannot decode image: %s" % path)
    return image


def write_image(path, image):
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, encoded = cv2.imencode(path.suffix, image)
    if not ok:
        raise RuntimeError("cannot encode image: %s" % path)
    encoded.tofile(str(path))


def probability(x, coef):
    z = x @ coef[:-1] + coef[-1]
    return 1 / (1 + np.exp(-np.clip(z, -40, 40)))


def fit(features, labels, regularization):
    """Class-balanced ridge logistic regression with train-only scaling."""
    mean = features.mean(axis=0)
    scale = np.maximum(features.std(axis=0), 0.25)
    x = (features - mean) / scale
    design = np.column_stack((x, np.ones(len(x))))
    positives = labels.sum()
    negatives = len(labels) - positives
    if not positives or not negatives:
        raise ValueError("Both classes are required to fit")
    sample_weight = np.where(labels, 0.5 / positives, 0.5 / negatives)
    penalty = np.eye(design.shape[1]) * regularization
    penalty[-1, -1] = 0
    coef = np.zeros(design.shape[1])
    for _ in range(12):
        p = probability(x, coef)
        grad = design.T @ ((p - labels) * sample_weight) + penalty @ coef
        hessian = (design.T * (p * (1 - p) * sample_weight)) @ design + penalty
        step = np.linalg.solve(hessian, grad)
        coef -= step
        if np.max(abs(step)) < 1e-7:
            break
    return mean, scale, coef


def export_weights(x, y, ridge):
    mean, scale, coef = fit(np.asarray(x), np.asarray(y), regularization=ridge)
    weights = coef[:-1] / scale
    bias = coef[-1] - mean @ weights
    return [int(v) for v in np.rint(np.append(weights, bias) * core.COEF_SCALE)]


def frame_grid(frame):
    height, width = frame.shape[:2]
    return core.sample(lambda x, y: (int(v) for v in frame[y, x, ::-1]), width, height)


def inputs(grids, mode):
    off, both = grids
    if mode == "single":
        return [(off, None), (both, None)]
    return [(off, both)]


def train_arm(records, grids, masks, train, mode, seed, threshold):
    rng = np.random.default_rng(seed)
    scene_x, scene_y, cell_x, cell_y = [], [], [], []
    for index in train:
        row, mask = records[index], masks[index]
        for first, second in inputs(grids[index], mode):
            s1, s2 = core.grid_stats(first), core.grid_stats(second) if second is not None else None
            scene_x.append(core.scene_features(first, s1, second, s2))
            scene_y.append(row.wet)
            if row.wet and not row.visible:
                continue
            for target in (False, True):
                candidates = np.flatnonzero(mask == target)
                for cell in rng.choice(candidates, min(160, len(candidates)), replace=False):
                    cell_x.append(core.cell_features(first, s1, int(cell), second, s2))
                    cell_y.append(target)
    return {"scene": export_weights(scene_x, scene_y, 0.35),
            "cell": export_weights(cell_x, cell_y, 0.15), "threshold": threshold}


BG = (21, 24, 29)


def boundary(mask):
    mask = mask.astype(np.uint8)
    interior = cv2.erode(mask, np.ones((3, 3), np.uint8), borderType=cv2.BORDER_REPLICATE)
    return (mask != 0) & (interior == 0)


def boundary_f1(a, b, tolerance):
    a, b = boundary(a), boundary(b)
    if not a.any() or not b.any():
        return 0.0 if a.any() or b.any() else None
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * tolerance + 1,) * 2)
    near_a = cv2.dilate(a.astype(np.uint8), kernel) != 0
    near_b = cv2.dilate(b.astype(np.uint8), kernel) != 0
    precision = np.count_nonzero(a & near_b) / np.count_nonzero(a)
    recall = np.count_nonzero(b & near_a) / np.count_nonzero(b)
    return float(2 * precision * recall / (precision + recall)) if precision + recall else 0.0


def text(image, line, x, y, color=(240, 240, 240), scale=0.45):
    cv2.putText(image, line, (x, y), cv2.FONT_HERSHEY_SIMPLEX, scale, color, 1, cv2.LINE_AA)


def tile(image, label):
    pane = cv2.copyMakeBorder(image, 24, 0, 0, 0, cv2.BORDER_CONSTANT, value=BG)
    text(pane, label, 8, 17)
    return pane


def mark(image, region, color, alpha=0.55):
    image[region] = np.rint((1 - alpha) * image[region] + alpha * np.array(color)).astype(np.uint8)


def split_for_area(records, seed):
    """Reserve half the delineable groups and two empty groups before fitting."""
    groups = defaultdict(list)
    for i, row in enumerate(records):
        groups[row.puddle].append(i)
    visible, dry = [], []
    for group, indices in sorted(groups.items()):
        rows = [records[i] for i in indices]
        if not rows[0].wet:
            dry.append(group)
        elif any(row.visible for row in rows):
            visible.append(group)
    if len(visible) < 4 or len(dry) < 3:
        raise ValueError("Need at least four labeled wet capture groups and three dry groups")
    rng = np.random.default_rng(seed)
    held = set(rng.choice(visible, len(visible) // 2, replace=False))
    held.update(rng.choice(dry, 2, replace=False))
    test = [i for i, row in enumerate(records) if row.puddle in held]
    train = [i for i, row in enumerate(records) if row.puddle not in held]
    return train, test


def overlap_scores(predicted, reference):
    shared = int(np.count_nonzero(predicted & reference))
    missed = int(np.count_nonzero(reference & ~predicted))
    extra = int(np.count_nonzero(predicted & ~reference))
    union = shared + missed + extra
    return {"intersection_px": shared, "missed_px": missed, "extra_px": extra,
            "iou": shared / union if union else None,
            "dice": 2 * shared / (2 * shared + missed + extra) if union else None,
            "coverage": shared / (shared + missed) if shared + missed else None,
            "precision": shared / (shared + extra) if shared + extra else None,
            "boundary_f1_4px": boundary_f1(predicted, reference, 4),
            "predicted_fraction": float(predicted.mean())}


def make_overlay(frame, reference, predicted):
    shown = frame.copy()
    mark(shown, reference & predicted, (75, 220, 55))
    mark(shown, reference & ~predicted, (240, 200, 35))
    mark(shown, predicted & ~reference, (20, 115, 255))
    return shown


def mean_metric(rows, key):
    values = [r[key] for r in rows if r[key] is not None]
    return float(np.mean(values)) if values else None


def eval_mode(records, grids, references, train, test, seed, mode, output):
    weights = train_arm(records, grids, references, train, mode, seed, threshold=0)
    # The mask itself defines the predicted area. The scene score remains telemetry.
    weights["region_only"] = True
    predictions = {"off": [], "both": []} if mode == "single" else {"off+both": []}
    pictures = {key: [] for key in predictions}
    for index in test:
        row = records[index]
        if row.wet and not row.visible:
            continue
        off, both = grids[index]
        inputs = ((off, None), (both, None)) if mode == "single" else ((off, both),)
        for light, (first, second) in zip(predictions, inputs):
            score, region = core.infer(first, weights, second)
            grid = np.frombuffer(region, dtype=np.uint8).reshape(core.GRID_H, core.GRID_W)
            mask = cv2.resize(grid, row.shape[::-1], interpolation=cv2.INTER_NEAREST) != 0
            ref = row.mask
            values = overlap_scores(mask, ref)
            values.update({"sample": f"{row.concentration} #{row.sample:03d}", "bundle": row.name,
                           "wet": row.wet, "scene_score": core.score_percent(score),
                           "boxes_present": bool(core.region_geometry(region, *row.shape[::-1]))})
            predictions[light].append(values)
            frame = row.off if light == "off" else row.on
            name = light.replace("+", "_")
            write_image(output / "predicted_masks" / name / f"{row.name}.png", mask.astype(np.uint8) * 255)
            shown = make_overlay(frame, ref, mask)
            if row.wet:
                caption = f"{values['sample']} | IoU {values['iou']:.0%} | Dice {values['dice']:.0%}"
            else:
                caption = f"{values['sample']} dry | painted {values['predicted_fraction']:.0%}"
            ref_shown = frame.copy()
            mark(ref_shown, ref, (240, 200, 35))
            pictures[light].append(np.hstack((tile(frame, caption), tile(ref_shown, "AI reference"),
                                            tile(shown, "Reference vs Nicla prediction"))))
    summary = {}
    for light, rows in predictions.items():
        wet, dry = [r for r in rows if r["wet"]], [r for r in rows if not r["wet"]]
        summary[light] = {"wet_count": len(wet), "dry_count": len(dry),
                          **{key: mean_metric(wet, key) for key in ("iou", "dice", "coverage", "precision", "boundary_f1_4px")},
                          "mean_dry_painted_fraction": mean_metric(dry, "predicted_fraction"),
                          "dry_with_box": sum(r["boxes_present"] for r in dry)}
        width = pictures[light][0].shape[1]
        legend = np.full((40, width, 3), (21, 24, 29), np.uint8)
        text(legend, f"{light.upper()}  |  GREEN: overlap    CYAN: missed by model    ORANGE: extra prediction", 10, 26)
        write_image(output / f"review_{light.replace('+', '_')}.jpg", np.vstack((legend, *pictures[light])))
    return weights, summary, predictions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=DATASET)
    parser.add_argument("--output", type=Path, required=True, help="New directory for model and evaluation")
    args = parser.parse_args()
    verify_dataset(args.dataset)
    expected = json.loads((args.dataset / "reference_metrics.json").read_text(encoding="utf-8"))
    seed = expected["seed"]

    records = load_dataset(args.dataset)
    train, test = split_for_area(records, seed)
    protocol = {
        "training_bundles": [records[i].name for i in train],
        "region_supervision_bundles": [records[i].name for i in train if records[i].visible or not records[i].wet],
        "held_out_bundles": [records[i].name for i in test],
    }
    for field, value in protocol.items():
        if value != expected[field]:
            raise ValueError(f"Reproduced capture split differs from reference: {field}")

    grids = [(frame_grid(row.off), frame_grid(row.on)) for row in records]
    references = []
    for row in records:
        height, width = row.shape
        x = (2 * np.arange(core.GRID_W) + 1) * width // (2 * core.GRID_W)
        y = (2 * np.arange(core.GRID_H) + 1) * height // (2 * core.GRID_H)
        references.append(row.mask[np.ix_(y, x)].reshape(-1))

    args.output.mkdir(parents=True, exist_ok=False)
    models, summary, predictions = {}, {}, {}
    for mode in core.MODES:
        models[mode], summary[mode], predictions[mode] = eval_mode(
            records, grids, references, train, test, seed, mode, args.output)

    model = {"version": 1, "grid": [core.GRID_W, core.GRID_H], "scale": core.COEF_SCALE, "models": models}
    (args.output / "wet_edge_region_model.json").write_text(
        json.dumps(model, separators=(",", ":")) + "\n", encoding="ascii", newline="\n")
    report = {"seed": seed, **protocol, "summary": summary, "predictions": predictions,
              "protocol": expected["protocol"]}
    (args.output / "metrics.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    published_model = json.loads((ROOT / "models" / "wet_edge_region_v1.json").read_text(encoding="ascii"))
    if model != published_model:
        raise ValueError(f"Rebuilt model differs from the published model. See {args.output}")
    if summary != expected["summary"] or predictions != expected["predictions"]:
        raise ValueError(f"Rebuilt metrics differ from the reference. See {args.output}")

    pair = summary["pair"]["off+both"]
    print(f"Matched published model and evaluation: {len(train)} train, {len(test)} held out")
    print(f"OFF/ON mean IoU {pair['iou']:.1%}, Dice {pair['dice']:.1%}, "
          f"dry false positives {pair['dry_with_box']}/{pair['dry_count']}")
    print(f"Outputs: {args.output}")


if __name__ == "__main__":
    main()
