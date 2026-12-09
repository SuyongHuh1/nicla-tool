"""Closed loop: real Nicla code + the real vehicle sketch + a simple image model.

Nicla side:  tinyml_roi.TemporalConsensus -> approach_control.ApproachController
             -> stream_server's send rule (on change, else every >=100 ms)
Vehicle:     vehicle/motor_drive/motor_drive.ino compiled unchanged with
             tests/vehicle_harness (needs g++; skipped otherwise).
World:       the object moves in the image according to the wheel PWM:
             forward/backward move it down/up, a left turn moves it right.
             Detection noise +-3 px, one frame of processing latency.

"Speed" below is image px/s at FWD_SPEED.  Measure it on the real car (record
in the viewer, press W, divide the change of cy by the time) and check that it
is inside the range tested here for your board FPS.
"""
import ctypes
import os
import random
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "nicla"))

import approach_control as ac  # noqa: E402
import tinyml_roi  # noqa: E402

HARNESS = os.path.join(ROOT, "tests", "vehicle_harness")
ST_IDLE, ST_APPROACH, ST_SPINUP, ST_PUSH, ST_HOLD, ST_RETURN, ST_VERIFY = range(7)
PICK_STATES = (ST_SPINUP, ST_PUSH, ST_HOLD, ST_RETURN)
FWD_PWM, TURN_PWM = 130, 120


@pytest.fixture(scope="module")
def vehicle(tmp_path_factory):
    cxx = shutil.which("g++") or shutil.which("clang++")
    if not cxx:
        pytest.skip("no C++ compiler: closed-loop vehicle test needs g++ or clang++")
    out = tmp_path_factory.mktemp("veh") / ("harness.dll" if os.name == "nt" else "harness.so")
    cmd = [cxx, "-std=gnu++11", "-shared", "-O1", "-I", HARNESS,
           os.path.join(HARNESS, "harness.cpp"), "-o", str(out)]
    if os.name != "nt":
        cmd.insert(3, "-fPIC")
    subprocess.run(cmd, check=True, capture_output=True)
    lib = ctypes.CDLL(str(out))
    for name in ("veh_setup", "veh_loop"):
        getattr(lib, name).argtypes = [ctypes.c_ulong]
    lib.veh_feed.argtypes = [ctypes.c_char_p]
    return lib


def simulate(lib, fps, vy, x0=70.0, y0=50.0, seed=0, pickable=True,
             vanish_at_ms=None, horizon_ms=30000, stop_after_first_pickup=False):
    """Returns dict(pickups=[(ex, ey)], retries, final_state, attempts)."""
    vx = vy * 1.5
    rnd = random.Random(seed)
    temporal = tinyml_roi.TemporalConsensus(5, 3, 32)
    ctrl = ac.ApproachController(320, 240)
    tx, ty = ctrl.target
    lib.veh_setup(0)
    x, y, present = x0, y0, True
    frame_ms = 1000.0 / fps
    next_frame, pending = 0.0, []
    last_sent, last_sent_ms = None, -10 ** 9
    pickups, retries, prev_state = [], 0, ST_IDLE
    for t in range(horizon_ms):
        if vanish_at_ms is not None and t == vanish_at_ms:
            present = False
        if t >= next_frame:
            next_frame += frame_ms
            visible = present and 0 <= x < 320 and 0 <= y < 240
            dets = [{"cls": "stool", "cx": int(x + rnd.uniform(-3, 3)),
                     "cy": int(y + rnd.uniform(-3, 3)), "refined": False}] if visible else []
            pending.append((t + frame_ms, ctrl.update(temporal.update(dets), t)))
        while pending and pending[0][0] <= t:
            _, s = pending.pop(0)
            if s != last_sent or t - last_sent_ms >= 100:
                last_sent, last_sent_ms = s, t
                lib.veh_feed(b"%d\n" % s)
        lib.veh_loop(t)
        state = lib.veh_state()
        if state == ST_SPINUP and prev_state == ST_APPROACH:
            pickups.append((x - tx, y - ty))
            if stop_after_first_pickup:
                break
        if state == ST_APPROACH and prev_state == ST_VERIFY:
            retries += 1
        prev_state = state
        # pickup succeeds if the roller runs with the object near the target
        if (pickable and present and lib.veh_roller() and abs(x - tx) <= 25
                and abs(y - ty) <= 25 and state == ST_HOLD):
            present = False
        L, R = lib.veh_left(), lib.veh_right()
        if L > 0 and R > 0:
            y += vy / 1000.0 * L / FWD_PWM
        elif L < 0 and R < 0:
            y -= vy / 1000.0 * (-L) / FWD_PWM
        elif L < 0 < R:
            x += vx / 1000.0 * R / TURN_PWM
        elif R < 0 < L:
            x -= vx / 1000.0 * L / TURN_PWM
    return {"pickups": pickups, "retries": retries, "final_state": lib.veh_state(),
            "attempts": lib.veh_attempts()}


def on_target(p, tol=20):
    return abs(p[0]) <= tol and abs(p[1]) <= tol


@pytest.mark.parametrize("fps,vy", [(5, 40), (5, 80), (10, 40), (10, 80), (15, 80), (15, 160)])
def test_arrives_and_picks_up_on_target(vehicle, fps, vy):
    for seed in range(3):
        r = simulate(vehicle, fps, vy, seed=seed, stop_after_first_pickup=True)
        assert r["pickups"], "no pickup at %d fps, %d px/s, seed %d" % (fps, vy, seed)
        assert on_target(r["pickups"][0]), r


@pytest.mark.parametrize("fps,vy", [(5, 160), (10, 160)])
def test_too_fast_never_picks_up_in_the_wrong_place(vehicle, fps, vy):
    # Outside the supported range the car may fail to arrive, but must not
    # run the roller away from the target.
    for seed in range(3):
        r = simulate(vehicle, fps, vy, seed=seed, horizon_ms=20000)
        assert all(on_target(p) for p in r["pickups"]), r


def test_object_lost_during_approach_never_starts_pickup(vehicle):
    r = simulate(vehicle, 10, 80, vanish_at_ms=2500, horizon_ms=15000)
    assert r["pickups"] == []
    assert r["final_state"] in (ST_IDLE, ST_APPROACH)   # waits for the object to reappear
    assert vehicle.veh_left() == 0 and vehicle.veh_right() == 0


def test_successful_pickup_returns_to_idle_without_retry(vehicle):
    r = simulate(vehicle, 5, 40, pickable=True, horizon_ms=30000)
    assert len(r["pickups"]) == 1 and on_target(r["pickups"][0])
    assert r["retries"] == 0 and r["final_state"] == ST_IDLE


@pytest.mark.parametrize("fps", [5, 10])
def test_object_still_there_after_pickup_is_retried(vehicle, fps):
    # The verify window must be long enough for the slowest vision rate to
    # re-acquire the object and report it.
    r = simulate(vehicle, fps, 40, pickable=False, horizon_ms=40000)
    assert r["retries"] >= 1, r
    assert len(r["pickups"]) >= 2 and all(on_target(p) for p in r["pickups"]), r


def test_object_already_on_target_starts_pickup(vehicle):
    ctrl = ac.ApproachController(320, 240)
    r = simulate(vehicle, 10, 40, x0=ctrl.target[0], y0=ctrl.target[1],
                 stop_after_first_pickup=True, horizon_ms=5000)
    assert r["pickups"] and on_target(r["pickups"][0])


def test_manual_stop_signal_never_starts_pickup(vehicle):
    vehicle.veh_setup(0)
    for t in range(0, 3000):
        if t % 100 == 0:
            vehicle.veh_feed(b"3\n" if t < 1000 else b"0\n")   # W held, then released
        vehicle.veh_loop(t)
        assert vehicle.veh_state() in (ST_IDLE, ST_APPROACH)
