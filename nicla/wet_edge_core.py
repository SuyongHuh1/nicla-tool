"""Fixed-point liquid inference shared by desktop training and Nicla MicroPython."""

from array import array


GRID_W = 40
GRID_H = 30
COUNT = GRID_W * GRID_H
COEF_SCALE = 4096
MODES = ("single", "pair")


def sample(get_pixel, width, height):
    """Sample three RGB565-derived cues at the centers of a fixed spatial grid."""
    grid = array("h", [0] * (COUNT * 3))
    columns = [((2 * x + 1) * width) // (2 * GRID_W) for x in range(GRID_W)]
    i = 0
    for y in range(GRID_H):
        py = ((2 * y + 1) * height) // (2 * GRID_H)
        for px in columns:
            r, g, b = get_pixel(px, py)
            r, g, b = (r >> 3) << 3, (g >> 2) << 2, (b >> 3) << 3
            grid[i] = (r + 2 * g + b) >> 2
            grid[i + 1] = ((r + g) >> 1) - b
            grid[i + 2] = g - r
            i += 3
    return grid


def grid_stats(grid):
    n = len(grid) // 3
    yc = sorted(grid[i] for i in range(1, 3 * n, 3))
    gc = sorted(grid[i] for i in range(2, 3 * n, 3))
    light = sorted(grid[i] for i in range(0, 3 * n, 3))
    return (yc[n // 2], gc[n // 2], light[n // 2], yc[n * 19 // 20] - yc[n // 5],
            gc[n * 19 // 20] - gc[n // 5], light[n * 19 // 20] - light[n // 5],
            yc[n * 19 // 20], gc[n * 19 // 20])


def scene_features(first, first_stats, second=None, second_stats=None):
    primary = first_stats + (first_stats[0] + first_stats[1],)
    if second is None:
        return primary
    d = sorted(second[i] - first[i] for i in range(0, len(first), 3))
    return primary + second_stats + (d[COUNT // 2], d[COUNT * 19 // 20] - d[COUNT // 5])


def local_features(grid, stats, index):
    i = 3 * index
    x, y = index % GRID_W, index // GRID_W
    west = i - 3 if x else i
    east = i + 3 if x + 1 < GRID_W else i
    north = i - 3 * GRID_W if y else i
    south = i + 3 * GRID_W if y + 1 < GRID_H else i
    yellow = (grid[i + 1] + grid[west + 1] + grid[east + 1] + grid[north + 1] + grid[south + 1]) // 5
    green = (grid[i + 2] + grid[west + 2] + grid[east + 2] + grid[north + 2] + grid[south + 2]) // 5
    light = grid[i]
    local = (grid[west] + grid[east] + grid[north] + grid[south]) // 4
    return yellow, green, yellow - stats[0], green - stats[1], light - local, light - stats[2]


def cell_features(first, first_stats, index, second=None, second_stats=None):
    primary = local_features(first, first_stats, index)
    if second is None:
        return primary
    both = local_features(second, second_stats, index)
    i = index * 3
    return primary + both + (second[i] - first[i], both[2] - primary[2])


def logit(features, weights):
    score = weights[-1]
    for index, value in enumerate(features):
        score += value * weights[index]
    return score


def score_percent(value):
    # Logistic score used only for telemetry, not for pixel inference.
    from math import exp
    return round(100 / (1 + exp(-max(-12, min(12, value / COEF_SCALE)))))


def predicted_region(first, stats, weights, second=None, second_stats=None):
    raw = bytearray(COUNT)
    for i in range(COUNT):
        raw[i] = logit(cell_features(first, stats, i, second, second_stats), weights) >= 0
    # Three-neighbor support removes isolated grid points with little cost.
    mask = bytearray(COUNT)
    for i in range(COUNT):
        if raw[i]:
            x, y = i % GRID_W, i // GRID_W
            neighbors = (int(x > 0 and raw[i - 1]) + int(x + 1 < GRID_W and raw[i + 1])
                         + int(y > 0 and raw[i - GRID_W]) + int(y + 1 < GRID_H and raw[i + GRID_W]))
            mask[i] = neighbors >= 2
    return mask


def region_geometry(mask, width, height):
    x0, x1, y0, y1 = GRID_W, -1, GRID_H, -1
    count, sum_x, sum_y = 0, 0, 0
    for index, value in enumerate(mask):
        if value:
            x, y = index % GRID_W, index // GRID_W
            x0, x1, y0, y1 = min(x0, x), max(x1, x), min(y0, y), max(y1, y)
            count, sum_x, sum_y = count + 1, sum_x + x, sum_y + y
    if count < 4:
        return None
    left, top = x0 * width // GRID_W, y0 * height // GRID_H
    right, bottom = (x1 + 1) * width // GRID_W, (y1 + 1) * height // GRID_H
    return (left, top, right - left, bottom - top,
            (2 * sum_x + count) * width // (2 * count * GRID_W),
            (2 * sum_y + count) * height // (2 * count * GRID_H), count)


def infer(first, weights, second=None):
    first_stats = grid_stats(first)
    second_stats = grid_stats(second) if second is not None else None
    score = logit(scene_features(first, first_stats, second, second_stats), weights["scene"])
    if not weights.get("region_only", False) and score < weights["threshold"]:
        return score, bytearray(COUNT)
    return score, predicted_region(first, first_stats, weights["cell"], second, second_stats)
