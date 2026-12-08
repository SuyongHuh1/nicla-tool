"""Optional OpenMV drive mode for a calibrated roller line."""

from roller_calibration import load_calibration
from stool_regions import STOOL_REGION_LAB, blob_field, stool_regions
from tinyml_roi import TemporalConsensus


class RollerDrive:
    def __init__(self, detector, calibration, cfg, steering):
        self.detector = detector
        self.steering = steering
        self.config = cfg.APPROACH_CONTROL
        self.left, self.right, self.lead, self.min_span = calibration
        self.temporal = TemporalConsensus(cfg.TEMPORAL_WINDOW, cfg.TEMPORAL_MIN_HITS,
                                          cfg.TEMPORAL_MAX_DISTANCE_PX)
        self.lateral = cfg.APPROACH_CONTROL.get("x_enter_near", steering.DEFAULTS["x_enter_near"])
        self.arrive_frames = max(2, cfg.APPROACH_CONTROL.get("arrive_frames", steering.DEFAULTS["arrive_frames"]))
        self.settled = 0
        self.controller = None

    @classmethod
    def load(cls, detector, cfg, steering):
        return cls(detector, load_calibration(), cfg, steering)

    def step(self, frame, now_ms):
        width, height = frame.width(), frame.height()
        codes = self.steering
        if (width, height) != (320, 240):
            raise ValueError("Roller mode requires the calibrated QVGA camera")
        if self.controller is None:
            overrides = dict(self.config)
            overrides["x_enter_far"] = self.lateral
            overrides["x_enter_near"] = self.lateral
            self.controller = codes.ApproachController(width, height, **overrides)
        detector = self.detector
        candidates = []
        for i, item in enumerate(detector.model.predict(frame)):
            if detector.aliases.get(item["cls"], item["cls"]) == "stool":
                candidates.append(dict(item, id=i, cls="stool"))
        objects = self.temporal.update(stool_regions(frame, candidates,
            detector.roi_sizes.get("stool", detector.default_roi), detector.min_pixels.get("stool", 120)))
        if not objects:
            self.settled = 0
            self.controller.update([], now_ms)
            return objects, codes.STOP

        # Keep the v3 target lock and lateral steering. Longitudinal position
        # comes from the calibrated contact line rather than the box center.
        steering_objects = [dict(item, refined=False) for item in objects]
        direction = self.controller.update(steering_objects, now_ms)
        if self.controller.phase != "track":
            self.settled = 0
            return objects, codes.STOP

        lock_x, lock_y = self.controller.pos
        target = min(objects, key=lambda item: (item["cx"] - lock_x) ** 2 + (item["cy"] - lock_y) ** 2)
        if self._reached(frame, target["region"]):
            # An off-center object that has reached the line must not trigger
            # pickup or forward motion, but turn in place toward it: a plain
            # STOP here would hold the vehicle still for good.
            if abs(target["cx"] - width / 2) > self.lateral:
                self.settled = 0
                command = codes.LEFT if target["cx"] < width / 2 else codes.RIGHT
                return objects, direction if direction == command else codes.STOP
            self.settled += 1
            return objects, codes.ARRIVED if self.settled >= self.arrive_frames else codes.STOP

        self.settled = 0
        command = codes.LEFT if target["cx"] < width / 2 else codes.RIGHT
        if abs(target["cx"] - width / 2) > self.lateral:
            return objects, direction if direction == command else codes.STOP
        # Inside the tolerance the controller keeps a turn going until its
        # narrower exit band (x_exit_ratio). Follow that turn: a STOP here
        # leaves the vehicle still while the controller waits for it forever.
        if direction == command:
            return objects, direction
        if target["near_edge_visible"] and direction not in (codes.LEFT, codes.RIGHT):
            return objects, codes.FORWARD
        return objects, codes.STOP

    def _reached(self, frame, region):
        """Check a connected LAB run at or beyond the angled line inside the target."""
        bx, by, bw, bh = region
        lx, ly = self.left
        rx, ry = self.right
        x0, x1 = max(bx, lx), min(bx + bw - 1, rx)
        if x1 - x0 + 1 < self.min_span or by + bh - 1 < min(ly, ry) - self.lead:
            return False
        # Crop only the target. Discard the portion on the far side of the
        # cutoff in the binary crop, so nearby background cannot count alone.
        mask = frame.copy(roi=region).binary(STOOL_REGION_LAB, to_bitmap=True)
        for x in range(bw):
            full_x = x + bx
            cutoff = bh
            if x0 <= full_x <= x1:
                line = round(ly + (full_x - lx) * (ry - ly) / (rx - lx)) - self.lead
                cutoff = max(0, min(bh, line - by))
            if cutoff:
                mask.draw_line((x, 0, x, cutoff - 1), color=0)  # OpenMV 5 needs one tuple
        contacts = mask.find_blobs([(1, 1)], x_stride=1, y_stride=1, merge=False,
                                   pixels_threshold=self.min_span, area_threshold=self.min_span)
        return any(blob_field(blob, "w") >= self.min_span for blob in contacts)
