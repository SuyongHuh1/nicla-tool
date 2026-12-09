"""Turn detections into discrete approach signals for the vehicle.

Goal: bring the centre of ONE chosen stool detection to a fixed target point
at the bottom-centre of the camera image.

    0 = stop (nothing locked, acquiring, lost, or briefly between moves)
    1 = left        2 = right        3 = forward        4 = backward
    5 = arrived: the locked object has sat inside the target tolerance for
        ARRIVE_FRAMES consecutive tracked frames.  Only 5 may start a pickup;
        0 never means "arrived", so losing the object can't trigger one.

Detections flicker, so this module never maps "the current frame" straight to
a signal.  Four layers sit between the detector and the output:

1. Target lock   - one object is chosen and followed.  Other detections are
                   ignored until the locked one has been lost for a while, so
                   the vehicle never switches to a neighbouring object because
                   of one noisy frame.
2. Smoothing     - the locked centre is an EMA, so bbox jitter does not move
                   the decision point frame to frame.
3. Hysteresis    - a move starts only beyond an "enter" distance and stops
                   only inside a smaller "exit" distance (Schmitt trigger).
4. Debounce      - a new signal must be requested for several frames and the
                   previous signal must have been held for a minimum time.
                   Direct reversals (left<->right, forward<->backward) pass
                   through stop first.

Short detection drop-outs keep the last signal for COAST_MS so motion does not
stutter; longer drop-outs stop immediately, and the lock is released only
after LOCK_TIMEOUT_MS.

Pure Python without CPython-only helpers: runs on OpenMV MicroPython and is
testable on a PC.  Pass board time (time.ticks_ms()) as now_ms.
"""

STOP, LEFT, RIGHT, FORWARD, BACKWARD, ARRIVED = 0, 1, 2, 3, 4, 5
SIGNAL_NAMES = {STOP: "stop", LEFT: "left", RIGHT: "right",
                FORWARD: "forward", BACKWARD: "backward", ARRIVED: "arrived"}
_OPPOSITE = {LEFT: RIGHT, RIGHT: LEFT, FORWARD: BACKWARD, BACKWARD: FORWARD}

# Default tuning for a 320x240 (QVGA) frame.  All pixel values scale with the
# frame width when the controller is created with another size.
DEFAULTS = {
    "target_classes": ("stool",),
    "target_y_from_bottom": 40,  # target row = h - this.  Not 0: a bbox whose
                                 # centre sits on the bottom edge is half cut off.
    # Lock
    "acquire_frames": 3,         # same object seen N frames in a row before locking
    "gate_px": 40,               # max jump of the locked centre between frames
    "gate_grow_px": 15,          # gate widening per missed frame
    "gate_max_px": 90,
    "ema_alpha": 0.5,            # 1.0 = no smoothing
    # Loss handling
    "coast_ms": 300,             # keep the last signal through short drop-outs
    "lock_timeout_ms": 1500,     # release the lock after this long unseen
    # Hysteresis (pixels from the target point)
    "x_enter_near": 18,          # lateral tolerance at the target row
    "x_enter_far": 40,           # lateral tolerance at the top of the image
    "x_exit_ratio": 0.5,         # stop turning when |ex| < enter * ratio
    "y_enter": 16,
    "y_exit": 8,
    # Debounce
    "confirm_frames": 2,         # frames a new signal must be requested
    "min_hold_ms": 200,          # minimum time a signal is kept
    "reverse_via_stop": True,
    # Arrival
    "arrive_frames": 3,          # tracked frames inside tolerance before 5
}


def _clamp(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


def detection_center(det):
    """Centre used for steering.

    A refined detection uses its bbox centre.  An unrefined detection's bbox is
    just the FOMO-centred ROI clamped to the frame; near the image edge that
    clamp drags the centre toward the middle, so the FOMO centre is used.
    """
    bbox = det.get("bbox")
    if bbox and det.get("refined") is not False:
        x, y, w, h = bbox
        return (x + w / 2.0, y + h / 2.0)
    return (float(det.get("cx", 0)), float(det.get("cy", 0)))


class ApproachController:
    def __init__(self, image_w=320, image_h=240, **overrides):
        cfg = dict(DEFAULTS)
        for k, v in overrides.items():
            if k not in cfg:
                raise ValueError("unknown approach setting: %s" % k)
            cfg[k] = v
        self.cfg = cfg
        self.w, self.h = int(image_w), int(image_h)
        s = self.w / 320.0
        self._px = lambda key: cfg[key] * s
        self.target = (self.w / 2.0, self.h - self._px("target_y_from_bottom"))
        self.reset()

    # ------------------------------------------------------------------ state
    def reset(self):
        self.phase = "search"         # search | acquire | track | coast | lost
        self.signal = STOP
        self.signal_since = None
        self.pending = None
        self.pending_n = 0
        self.pos = None               # smoothed locked centre
        self.cls = None
        self.misses = 0
        self.last_seen_ms = None
        self.acq_pos = None
        self.acq_cls = None
        self.acq_n = 0
        self.desired = STOP
        self.reason = "reset"
        self.settled_n = 0            # consecutive tracked frames inside tolerance
        self.output = STOP            # what update() last returned (0..5)

    def status(self):
        """Small dict for the stream header / viewer."""
        out = {"sig": self.output, "name": SIGNAL_NAMES[self.output],
               "phase": self.phase, "reason": self.reason,
               "target": [int(self.target[0]), int(self.target[1])],
               "x_tol": int(self._x_enter(self.pos[1]) if self.pos else self._px("x_enter_near")),
               "y_tol": int(self._px("y_enter"))}
        if self.pos is not None:
            out["lock"] = [int(self.pos[0]), int(self.pos[1])]
            out["err"] = [int(self.pos[0] - self.target[0]),
                          int(self.pos[1] - self.target[1])]
        return out

    # ------------------------------------------------------------- main step
    def update(self, detections, now_ms):
        """Return the signal for this frame (0..5)."""
        sig = self._step(detections, now_ms)
        if self.phase == "coast" and self.output == ARRIVED:
            return ARRIVED            # one dropped frame must not break an arrival
        settled =(sig == STOP and self.phase == "track"
                   and self.desired == STOP and self.pending is None)
        self.settled_n = self.settled_n + 1 if settled else 0
        if self.settled_n >= self.cfg["arrive_frames"]:
            self.output = ARRIVED
            self.reason = "arrived"
        else:
            self.output = sig
        return self.output

    def _step(self, detections, now_ms):
        cands = []
        for d in detections or []:
            if d.get("cls") in self.cfg["target_classes"]:
                cx, cy = detection_center(d)
                cands.append((d.get("cls"), cx, cy))

        if self.phase in ("track", "coast", "lost"):
            return self._step_locked(cands, now_ms)
        return self._step_search(cands, now_ms)

    # ------------------------------------------------------------- searching
    def _step_search(self, cands, now_ms):
        if not cands:
            self.phase, self.acq_n, self.acq_pos = "search", 0, None
            return self._force(STOP, now_ms, "no target")

        # Prefer the object nearest the bottom-centre target: it is the one
        # closest to the vehicle and needs the least manoeuvring.
        # A candidate that continues the one being acquired wins, so a second
        # object cannot keep resetting the acquire counter.
        tx, ty = self.target
        gate = self._px("gate_px")
        best = None
        for c in cands:
            cont = (self.acq_pos is not None and c[0] == self.acq_cls
                    and self._d2(c[1], c[2], self.acq_pos) <= gate * gate)
            if cont:
                key = (0, self._d2(c[1], c[2], self.acq_pos))
            else:
                key = (1, self._d2(c[1], c[2], (tx, ty)))
            if best is None or key < best[0]:
                best = (key, c)
        cls, cx, cy = best[1]

        if best[0][0] == 0:
            self.acq_n += 1
        else:
            self.acq_n = 1
            self.acq_cls = cls
        self.acq_pos = (cx, cy)
        self.phase = "acquire"

        if self.acq_n >= self.cfg["acquire_frames"]:
            self.phase = "track"
            self.cls = cls
            self.pos = (cx, cy)
            self.misses = 0
            self.last_seen_ms = now_ms
            self.acq_pos, self.acq_n = None, 0
            return self._decide(now_ms)
        return self._force(STOP, now_ms, "acquiring %d/%d" % (self.acq_n, self.cfg["acquire_frames"]))

    # --------------------------------------------------------------- locked
    def _step_locked(self, cands, now_ms):
        gate = min(self._px("gate_max_px"),
                   self._px("gate_px") + self._px("gate_grow_px") * self.misses)
        best, best_d2 = None, gate * gate
        for cls, cx, cy in cands:
            if cls != self.cls:
                continue
            d2 = self._d2(cx, cy, self.pos)
            if d2 <= best_d2:
                best, best_d2 = (cx, cy), d2

        if best is not None:
            a = self.cfg["ema_alpha"]
            self.pos = (self.pos[0] + a * (best[0] - self.pos[0]),
                        self.pos[1] + a * (best[1] - self.pos[1]))
            self.misses = 0
            self.last_seen_ms = now_ms
            self.phase = "track"
            return self._decide(now_ms)

        # Locked object not seen this frame.  Other detections are ignored on
        # purpose: this is what stops the vehicle switching objects.
        self.misses += 1
        unseen = _ticks_diff(now_ms, self.last_seen_ms)
        if unseen <= self.cfg["coast_ms"]:
            self.phase = "coast"
            self.reason = "coast %dms" % unseen
            return self.signal
        if unseen <= self.cfg["lock_timeout_ms"]:
            self.phase = "lost"
            return self._force(STOP, now_ms, "lost %dms" % unseen)
        self.pos, self.cls = None, None
        self.phase = "search"
        return self._force(STOP, now_ms, "lock released")

    # ------------------------------------------------------------- decision
    def _x_enter(self, y):
        """Lateral tolerance: loose while the object is far (top of image),
        tight near the target row, so the vehicle drives straight while far
        and only fine-aligns at the end."""
        ty = self.target[1]
        far = _clamp((ty - y) / ty, 0.0, 1.0) if ty > 0 else 0.0
        near_px, far_px = self._px("x_enter_near"), self._px("x_enter_far")
        return near_px + (far_px - near_px) * far

    def _raw_desired(self):
        ex = self.pos[0] - self.target[0]
        ey = self.pos[1] - self.target[1]
        x_enter = self._x_enter(self.pos[1])
        x_lim = x_enter * self.cfg["x_exit_ratio"] if self.signal in (LEFT, RIGHT) else x_enter
        if abs(ex) > x_lim:
            return LEFT if ex < 0 else RIGHT
        y_lim = self._px("y_exit") if self.signal in (FORWARD, BACKWARD) else self._px("y_enter")
        if ey < -y_lim:
            return FORWARD           # object above the target row = still ahead
        if ey > y_lim:
            return BACKWARD          # overshot: object below the target row
        return STOP

    def _decide(self, now_ms):
        want = self._raw_desired()
        if self.cfg["reverse_via_stop"] and _OPPOSITE.get(self.signal) == want:
            want = STOP
        self.desired = want
        if want == self.signal:
            self.pending, self.pending_n = None, 0
            self.reason = "in tolerance" if want == STOP else "hold"
            return self.signal

        if want == self.pending:
            self.pending_n += 1
        else:
            self.pending, self.pending_n = want, 1
        held = _ticks_diff(now_ms, self.signal_since) if self.signal_since is not None else 1 << 30
        if self.pending_n >= self.cfg["confirm_frames"] and held >= self.cfg["min_hold_ms"]:
            self._set(want, now_ms)
            self.reason = "switch"
        else:
            self.reason = "pending %s %d/%d" % (SIGNAL_NAMES[want], self.pending_n,
                                               self.cfg["confirm_frames"])
        return self.signal

    # --------------------------------------------------------------- helpers
    def _force(self, sig, now_ms, reason):
        """Immediate change used for safety stops (no debounce)."""
        if sig != self.signal:
            self._set(sig, now_ms)
        self.pending, self.pending_n = None, 0
        self.desired = sig
        self.reason = reason
        return self.signal

    def _set(self, sig, now_ms):
        self.signal = sig
        self.signal_since = now_ms
        self.pending, self.pending_n = None, 0

    @staticmethod
    def _d2(x, y, p):
        dx, dy = x - p[0], y - p[1]
        return dx * dx + dy * dy


def _ticks_diff(a, b):
    try:
        import time
        return time.ticks_diff(a, b)     # wrap-safe on the board
    except AttributeError:
        return a - b                     # CPython tests
