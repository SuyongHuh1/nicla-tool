import os
import random
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "nicla"))

import approach_control as ac  # noqa: E402

DT = 66  # ~15 fps


def det(cx, cy, cls="stool", size=30):
    return {"cls": cls, "bbox": [cx - size // 2, cy - size // 2, size, size],
            "cx": cx, "cy": cy, "refined": True}


def run(ctrl, frames, t0=0):
    out, t = [], t0
    for dets in frames:
        out.append(ctrl.update(dets, t))
        t += DT
    return out, t


def test_no_detection_is_stop():
    c = ac.ApproachController()
    sig, _ = run(c, [[]] * 5)
    assert sig == [ac.STOP] * 5


def test_waits_for_acquire_then_turns_left():
    c = ac.ApproachController()
    sig, _ = run(c, [[det(60, 120)]] * 6)
    assert sig[:2] == [ac.STOP, ac.STOP]          # still acquiring
    assert sig[-1] == ac.LEFT


def test_forward_when_centered_but_far():
    c = ac.ApproachController()
    sig, _ = run(c, [[det(162, 80)]] * 6)
    assert sig[-1] == ac.FORWARD


def test_backward_when_overshot():
    c = ac.ApproachController()
    sig, _ = run(c, [[det(160, 235)]] * 6)
    assert sig[-1] == ac.BACKWARD


def test_arrives_at_target():
    c = ac.ApproachController()
    sig, _ = run(c, [[det(162, 198)]] * 8)
    assert sig[-1] == ac.ARRIVED and c.phase == "track"
    # locks on the 3rd frame, then needs 3 settled frames (the lock frame counts)
    assert sig[:4] == [ac.STOP] * 4 and sig.index(ac.ARRIVED) == 4


def test_arrival_needs_consecutive_settled_frames():
    c = ac.ApproachController()
    frames = [[det(162, 198)]] * 4 + [[det(162, 150)]] + [[det(162, 198)]] * 2
    sig, _ = run(c, frames)
    assert ac.ARRIVED not in sig


def test_lost_object_sends_zero_not_arrived():
    c = ac.ApproachController()
    sig, t = run(c, [[det(162, 198)]] * 8)
    assert sig[-1] == ac.ARRIVED
    sig2, _ = run(c, [[]] * 15, t)
    assert sig2[-1] == ac.STOP and c.phase in ("lost", "search")


def test_single_dropped_frame_keeps_arrived():
    c = ac.ApproachController()
    sig, t = run(c, [[det(162, 198)]] * 8)
    sig2, _ = run(c, [[]] + [[det(162, 198)]] * 2, t)
    assert sig2 == [ac.ARRIVED] * 3


def test_single_noisy_frame_does_not_flip_signal():
    c = ac.ApproachController()
    frames = [[det(160, 80)]] * 6 + [[det(80, 80)]] + [[det(160, 80)]] * 4
    sig, _ = run(c, frames)
    assert ac.LEFT not in sig


def test_jitter_does_not_chatter():
    random.seed(0)
    c = ac.ApproachController()
    frames = [[det(160 + random.randint(-10, 10), 120 + random.randint(-6, 6))] for _ in range(60)]
    sig, _ = run(c, frames)
    changes = sum(1 for a, b in zip(sig, sig[1:]) if a != b)
    assert changes <= 2


def test_ignores_second_object_while_locked():
    c = ac.ApproachController()
    run_frames = [[det(160, 100)]] * 6
    run_frames += [[det(160, 100), det(40, 190)]] * 20     # new object near the target
    sig, _ = run(c, run_frames)
    assert c.pos[0] > 120                                   # still the first object
    assert ac.LEFT not in sig


def test_short_dropout_keeps_moving_long_dropout_stops():
    c = ac.ApproachController()
    sig, t = run(c, [[det(160, 80)]] * 6)
    assert sig[-1] == ac.FORWARD
    sig2, t = run(c, [[]] * 3, t)                           # ~200 ms gap
    assert sig2 == [ac.FORWARD] * 3
    sig3, t = run(c, [[]] * 3, t)                           # beyond coast_ms
    assert sig3[-1] == ac.STOP and c.phase == "lost"
    sig4, t = run(c, [[]] * 20, t)                          # beyond lock_timeout
    assert c.phase == "search" and c.pos is None


def test_relocks_same_object_after_brief_loss():
    c = ac.ApproachController()
    _, t = run(c, [[det(160, 80)]] * 6)
    _, t = run(c, [[]] * 6, t)                              # lost, lock kept
    sig, t = run(c, [[det(165, 85)]] * 6, t)
    assert sig[-1] == ac.FORWARD and c.phase == "track"


def test_reversal_goes_through_stop():
    c = ac.ApproachController(ema_alpha=1.0)
    sig, t = run(c, [[det(60, 120)]] * 6)
    assert sig[-1] == ac.LEFT
    path = [90, 120, 150, 180, 210, 240] + [260] * 8          # overshoot to the right
    sig2, _ = run(c, [[det(x, 120)] for x in path], t)
    first_change = next(s for s in sig2 if s != ac.LEFT)
    assert first_change == ac.STOP
    assert sig2[-1] == ac.RIGHT


def test_closed_loop_reaches_target():
    """Crude vehicle model: signals move the object in the image."""
    c = ac.ApproachController()
    x, y, t = 70.0, 60.0, 0
    random.seed(1)
    for _ in range(300):
        s = c.update([det(int(x + random.uniform(-4, 4)), int(y + random.uniform(-4, 4)))], t)
        x += {ac.LEFT: 4, ac.RIGHT: -4}.get(s, 0)
        y += {ac.FORWARD: 3, ac.BACKWARD: -3}.get(s, 0)
        t += DT
    assert abs(x - c.target[0]) < 25 and abs(y - c.target[1]) < 20
    assert c.output == ac.ARRIVED


def test_drive_mapping_for_manual_mode():
    # same mapping stream_server uses for WASD
    def m(l, r):
        if l == 0 and r == 0:
            return ac.STOP
        if l > 0 and r > 0:
            return ac.FORWARD
        if l < 0 and r < 0:
            return ac.BACKWARD
        return ac.LEFT if l < r else ac.RIGHT
    assert (m(50, 50), m(-50, -50), m(-50, 50), m(50, -50), m(0, 0)) == (3, 4, 1, 2, 0)
