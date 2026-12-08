"""Connected LAB regions and display tracking for the v3 bench diagnostic."""

from tinyml_roi import center_roi, padded_rect


def blob_field(blob, name):
    """Blob field on any firmware: OpenMV 4.x and the PC replay use methods
    (blob.pixels()), OpenMV 5.x uses plain values (blob.pixels)."""
    value = getattr(blob, name)
    return value() if callable(value) else value


def blob_rect(blob):
    if hasattr(blob, "rect"):
        return tuple(int(v) for v in blob_field(blob, "rect"))
    return tuple(int(blob_field(blob, n)) for n in ("x", "y", "w", "h"))


# OpenMV LAB. The lower B bound rejects neutral floor/shadow pixels, and
# the higher L ceiling covers lit ends of the brown test pieces.
STOOL_REGION_LAB = ((8, 57, -8, 35, 8, 45),)
ROI_STEP_PX = 24
ROI_MAX_STEPS = 3
ROI_EDGE_MARGIN_PX = 3
MAX_COMPONENT_SHARE = 0.32
DISPLAY_LAG_PX = 5
STOOL_DISPLAY_PADDING_PX = 4


def edges(rect):
    x, y, w, h = rect
    return x, y, x + w, y + h


def bounding_rect(a, b):
    ax, ay, ar, ab = edges(a)
    bx, by, br, bb = edges(b)
    x, y = min(ax, bx), min(ay, by)
    return x, y, max(ar, br) - x, max(ab, bb) - y


def intersection(a, b):
    ax, ay, ar, ab = edges(a)
    bx, by, br, bb = edges(b)
    return max(0, min(ar, br) - max(ax, bx)) * max(0, min(ab, bb) - max(ay, by))


def _join_search_windows(windows):
    """Combine intersecting search windows; object identity still depends on LAB."""
    groups = []
    for roi, window_seeds in windows:
        seeds = window_seeds[:]
        while True:
            index = next((i for i, group in enumerate(groups) if intersection(roi, group[0])), None)
            if index is None:
                break
            previous_roi, previous_seeds = groups.pop(index)
            roi = bounding_rect(roi, previous_roi)
            seeds.extend(previous_seeds)
        groups.append((roi, seeds))
    return groups


def _assigned_components(frame, thresholds, minimum, roi, seeds, max_area):
    blobs = frame.find_blobs(thresholds, roi=roi, pixels_threshold=minimum,
                             area_threshold=minimum, merge=False)
    components = []
    for blob in blobs:
        rect = blob_rect(blob)
        if rect[2] * rect[3] <= max_area:
            components.append((rect, int(blob_field(blob, "pixels")), [],
                               (blob_field(blob, "cx"), blob_field(blob, "cy"))))

    for seed in seeds:
        sx, sy, sw, sh = seed['fomo_bbox']
        best, best_key = None, None
        for component in components:
            x, y, w, h = component[0]
            overlap = intersection((sx, sy, sw, sh), component[0])
            if overlap == 0:
                continue
            cx, cy = seed['cx'], seed['cy']
            dx = max(x - cx, 0, cx - (x + w - 1))
            dy = max(y - cy, 0, cy - (y + h - 1))
            mx, my = component[3]
            key = (dx * dx + dy * dy, -overlap, (cx - mx) ** 2 + (cy - my) ** 2, -component[1])
            if best_key is None or key < best_key:
                best, best_key = component, key
        if best is not None:
            best[2].append(seed)
    return [(rect, pixels, group) for rect, pixels, group, _ in components if group]


def _extend_roi(roi, components, width, height):
    x, y, right, bottom = edges(roi)
    left_hit = top_hit = right_hit = bottom_hit = False
    for rect, _, _ in components:
        x0, y0, x1, y1 = edges(rect)
        left_hit = left_hit or x0 - x <= ROI_EDGE_MARGIN_PX
        top_hit = top_hit or y0 - y <= ROI_EDGE_MARGIN_PX
        right_hit = right_hit or right - x1 <= ROI_EDGE_MARGIN_PX
        bottom_hit = bottom_hit or bottom - y1 <= ROI_EDGE_MARGIN_PX
    next_x = max(0, x - ROI_STEP_PX) if left_hit else x
    next_y = max(0, y - ROI_STEP_PX) if top_hit else y
    next_right = min(width, right + ROI_STEP_PX) if right_hit else right
    next_bottom = min(height, bottom + ROI_STEP_PX) if bottom_hit else bottom
    return next_x, next_y, next_right - next_x, next_bottom - next_y


def _member_ids(components):
    return {seed['id'] for _, _, group in components for seed in group}


def _scan_group(frame, thresholds, minimum, roi, seeds, max_area, width, height):
    components = _assigned_components(frame, thresholds, minimum, roi, seeds, max_area)
    for _ in range(ROI_MAX_STEPS):
        extended = _extend_roi(roi, components, width, height)
        if extended == roi:
            break
        expanded = _assigned_components(frame, thresholds, minimum, extended, seeds, max_area)
        # Keep the last supported result if expansion loses a previously
        # matched seed, for example when a component grows into the floor.
        if _member_ids(components) - _member_ids(expanded):
            break
        roi, components = extended, expanded
    return roi, seeds, components


def stool_regions(frame, candidates, roi_size, minimum, padding=STOOL_DISPLAY_PADDING_PX,
                  thresholds=STOOL_REGION_LAB):
    """Return one box per seeded connected component within the expanded ROIs."""
    width, height = int(frame.width()), int(frame.height())
    max_area = width * height * MAX_COMPONENT_SHARE
    windows = [(center_roi(seed['cx'], seed['cy'], roi_size, width, height), [seed])
               for seed in candidates]
    scanned = [_scan_group(frame, thresholds, minimum, roi, seeds, max_area, width, height)
               for roi, seeds in _join_search_windows(windows)]
    # Initially separate windows can meet when both see a clipped component.
    # Rescan the common window once so the same object can get one label.
    joined = _join_search_windows([(roi, seeds) for roi, seeds, _ in scanned])
    if len(joined) < len(scanned):
        rescanned = []
        for roi, seeds in joined:
            group_ids = {seed['id'] for seed in seeds}
            sources = [group for group in scanned if group[1][0]['id'] in group_ids]
            if len(sources) == 1:
                rescanned.extend(sources)
                continue
            components = _assigned_components(frame, thresholds, minimum, roi, seeds, max_area)
            matched = _member_ids(components)
            if any(_member_ids(parts) - matched for _, _, parts in sources):
                rescanned.extend(sources)
            else:
                rescanned.append((roi, seeds, components))
        scanned = rescanned

    objects = []
    for roi, _, components in scanned:
        for rect, pixels, group in components:
            item = dict(max(group, key=lambda seed: seed['conf']))
            x, y, w, h = rect
            near_y = y + h - 1
            bbox = padded_rect(rect, padding, width, height)
            item.update(region=rect, region_pixels=pixels, roi=roi, bbox=bbox, bbox_raw=bbox,
                        cx=x + w // 2, cy=y + h // 2, refined=True,
                        member_ids=sorted(seed['id'] for seed in group), near_y=near_y,
                        near_edge_visible=roi[1] + roi[3] - (near_y + 1) > ROI_EDGE_MARGIN_PX)
            objects.append(item)
    return objects


class BoxSmoother:
    """Smooth visible boxes only. Use each previous box once, without holding misses."""

    def __init__(self, max_distance=32, alpha=0.55):
        self.max_distance_sq = max_distance * max_distance
        self.alpha = alpha
        self.previous = []

    def update(self, objects):
        available = self.previous[:]
        current = []
        for item in sorted(objects, key=lambda obj: -obj['conf']):
            raw = item['bbox_raw']
            match, best_distance = None, self.max_distance_sq
            for index, old in enumerate(available):
                if old['cls'] != item['cls'] or not intersection(raw, old['bbox_raw']):
                    continue
                dx, dy = item['cx'] - old['cx'], item['cy'] - old['cy']
                distance = dx * dx + dy * dy
                if distance < best_distance:
                    match, best_distance = index, distance
            result = dict(item)
            if match is not None:
                before = edges(available.pop(match)['bbox'])
                smoothed = []
                for old_edge, edge in zip(before, edges(raw)):
                    blended = old_edge + self.alpha * (edge - old_edge)
                    smoothed.append(int(round(max(edge - DISPLAY_LAG_PX,
                                                  min(edge + DISPLAY_LAG_PX, blended)))))
                x, y, right, bottom = smoothed
                if x < right and y < bottom:
                    result['bbox'] = x, y, right - x, bottom - y
            current.append(result)
        self.previous = current
        return current
