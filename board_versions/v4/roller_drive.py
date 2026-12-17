"""Optional OpenMV drive mode for a calibrated roller line."""

import gc

from roller_calibration import load_calibration
from stool_regions import STOOL_REGION_LAB, blob_field, stool_regions
from tinyml_roi import TemporalConsensus


class RollerDrive:
    # The stool box centre jitters by about +-10 px between frames. Act on a
    # lateral change only after it holds for this many frames in a row, so one
    # jittery frame cannot stop forward driving or break up an arrival.
    SIDE_CONFIRM = 2
    # Send LEFT/RIGHT only after the same turn was decided this many frames in
    # a row (STOP until then): each turn costs the UNO a 120 ms pulse plus a
    # 450 ms pause, so a one-frame turn makes the vehicle twitch.
    TURN_CONFIRM = 2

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
        self.side = None             # confirmed lateral position: 0 centred, LEFT or RIGHT
        self.side_pending, self.side_n = None, 0
        self.turn_wish, self.turn_n = None, 0
        self.candidates = []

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
        self.candidates = candidates      # raw FOMO hits, for the live view only
        objects = self.temporal.update(stool_regions(frame, candidates,
            detector.roi_sizes.get("stool", detector.default_roi), detector.min_pixels.get("stool", 120)))
        if not objects:
            self._reset_lateral()
            self.controller.update([], now_ms)
            return objects, codes.STOP

        # Keep the v3 target lock and lateral steering. Longitudinal position
        # comes from the calibrated contact line rather than the box center.
        steering_objects = [dict(item, refined=False) for item in objects]
        direction = self.controller.update(steering_objects, now_ms)
        if self.controller.phase != "track":
            self._reset_lateral()
            return objects, codes.STOP

        lock_x, lock_y = self.controller.pos
        target = min(objects, key=lambda item: (item["cx"] - lock_x) ** 2 + (item["cy"] - lock_y) ** 2)
        try:
            reached = self._reached(frame, target["region"])
        except MemoryError:
            # Not knowing whether the stool is at the line: hold still this
            # frame rather than drive on or crash the main loop.
            gc.collect()
            self.settled = 0
            return objects, self._turn(None)
        command = codes.LEFT if target["cx"] < width / 2 else codes.RIGHT
        side = self._confirm_side(command if abs(target["cx"] - width / 2) > self.lateral else 0)
        if reached:
            # An off-center object that has reached the line must not trigger
            # pickup or forward motion, but turn in place toward it: a plain
            # STOP here would hold the vehicle still for good.
            if side:
                self.settled = 0
                return objects, self._turn(direction if direction == side else None)
            self.settled += 1
            self._turn(None)
            return objects, codes.ARRIVED if self.settled >= self.arrive_frames else codes.STOP

        self.settled = 0
        if side:
            return objects, self._turn(direction if direction == side else None)
        # Inside the tolerance the controller keeps a turn going until its
        # narrower exit band (x_exit_ratio). Follow that turn: a STOP here
        # leaves the vehicle still while the controller waits for it forever.
        if direction == command:
            return objects, self._turn(direction)
        self._turn(None)
        if target["near_edge_visible"] and direction not in (codes.LEFT, codes.RIGHT):
            return objects, codes.FORWARD
        return objects, codes.STOP

    def _reset_lateral(self):
        self.settled = 0
        self.side, self.side_pending, self.side_n = None, None, 0
        self.turn_wish, self.turn_n = None, 0

    def _confirm_side(self, raw):
        """0 / LEFT / RIGHT, changed only after SIDE_CONFIRM frames in a row agree."""
        if self.side is None or raw == self.side:
            self.side, self.side_pending, self.side_n = raw, None, 0
            return self.side
        if raw == self.side_pending:
            self.side_n += 1
        else:
            self.side_pending, self.side_n = raw, 1
        if self.side_n >= self.SIDE_CONFIRM:
            self.side, self.side_pending, self.side_n = raw, None, 0
        return self.side

    def _turn(self, command):
        """Pass LEFT/RIGHT on only after TURN_CONFIRM frames in a row asked for it."""
        if command is None:
            self.turn_wish, self.turn_n = None, 0
            return self.steering.STOP
        if command == self.turn_wish:
            self.turn_n += 1
        else:
            self.turn_wish, self.turn_n = command, 1
        return command if self.turn_n >= self.TURN_CONFIRM else self.steering.STOP

    def _reached(self, frame, region):
        """Check a connected LAB run at or beyond the angled line inside the target."""
        bx, by, bw, bh = region
        lx, ly = self.left
        rx, ry = self.right
        x0, x1 = max(bx, lx), min(bx + bw - 1, rx)
        if x1 - x0 + 1 < self.min_span or by + bh - 1 < min(ly, ry) - self.lead:
            return False
        # Only the part of the target at or beyond the line can count, so copy
        # just that band: the columns over the roller, from the highest line
        # point down to the target's bottom. Copying the whole target made a
        # near stool (the moment it reaches the line) need a 40+ KB block,
        # which failed on the board with MemoryError.
        bottom = by + bh
        cuts = [max(by, min(bottom, round(ly + (x - lx) * (ry - ly) / (rx - lx)) - self.lead))
                for x in range(x0, x1 + 1)]
        top = min(cuts)
        if top >= bottom:
            return False
        mask = frame.copy(roi=(x0, top, x1 - x0 + 1, bottom - top)).binary(STOOL_REGION_LAB, to_bitmap=True)
        for i, cut in enumerate(cuts):
            if cut > top:   # clear this column above the line (OpenMV 5 takes one tuple)
                mask.draw_line((i, 0, i, cut - top - 1), color=0)
        contacts = mask.find_blobs([(1, 1)], x_stride=1, y_stride=1, merge=False,
                                   pixels_threshold=self.min_span, area_threshold=self.min_span)
        return any(blob_field(blob, "w") >= self.min_span for blob in contacts)
