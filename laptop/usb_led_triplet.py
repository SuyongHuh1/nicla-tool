"""Capture and compare LED OFF/ON/OFF through separate UNO and Nicla USB ports."""

import argparse
from datetime import datetime
import json
from pathlib import Path
import struct
import time

import cv2
import numpy as np
import serial

from usb_viewer import read_exact
import wetlib


WINDOW = "Nicla USB LED bench test"
FRAME_NAMES = ("off_before.jpg", "on.jpg", "off_after.jpg")


def start_nicla(port):
    port.write(b"\x03\x03")
    time.sleep(0.4)
    port.reset_input_buffer()
    port.write(b"exec(open('usb_led_triplet.py').read())\r\n")


def read_packet(port):
    # The standalone bench script expects an NVU2 reply to each request.
    if read_exact(port, 4) != b"NVU2":
        raise RuntimeError("Unexpected Nicla USB packet prefix")
    seq, header_size, jpeg_size = struct.unpack("<III", read_exact(port, 12))
    if not 2 <= header_size <= 64 * 1024 or not 32 <= jpeg_size <= 2 * 1024 * 1024:
        raise RuntimeError("Invalid Nicla USB packet size")
    header = json.loads(read_exact(port, header_size).decode("utf-8"))
    jpeg = read_exact(port, jpeg_size)
    image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise RuntimeError(f"Invalid Nicla JPEG frame {seq}")
    return seq, header, jpeg, image


def send(port, command):
    port.write((command + "\n").encode("ascii"))


def expect(port, prefix, timeout=6):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        reply = port.readline().decode("ascii", errors="replace").strip()
        if reply.startswith(prefix):
            return reply[len(prefix):].strip()
        if reply.startswith("ERR "):
            raise RuntimeError(reply)
    raise TimeoutError(f"{port.port}: no {prefix!r} reply")


def set_light(uno, on):
    send(uno, "1" if on else "0")
    expect(uno, "UNO LED ON" if on else "UNO LED OFF")


def lock_camera(uno, nicla):
    set_light(uno, True)
    try:
        send(nicla, "LOCK")
        return json.loads(expect(nicla, "NICLA LOCKED ", timeout=4))
    finally:
        set_light(uno, False)


def capture(uno, nicla, skip):
    timings = []
    start = time.perf_counter()
    try:
        for index, on in enumerate((False, True, False)):
            sent = time.perf_counter()
            set_light(uno, on)
            acknowledged = time.perf_counter()
            send(nicla, f"C {index} {skip}")
            stage, board_ms = map(int, expect(nicla, "CAP ", timeout=3).split())
            if stage != index:
                raise RuntimeError(f"Unexpected Nicla stage {stage}, wanted {index}")
            timings.append({
                "led_requested": on,
                "led_command_ms": round(1000 * (sent - start), 2),
                "led_ack_ms": round(1000 * (acknowledged - start), 2),
                "capture_ack_ms": round(1000 * (time.perf_counter() - start), 2),
                "capture_ms": board_ms,
            })
    except (Exception, KeyboardInterrupt):
        try:
            send(uno, "0")
        except serial.SerialException:
            pass
        raise

    # Request full JPEGs only after all three snapshots have finished.
    send(nicla, "D")
    packets = [read_packet(nicla) for _ in FRAME_NAMES]
    for index, (seq, header, _, _) in enumerate(packets):
        if seq != index or header.get("capture_ms") != timings[index]["capture_ms"]:
            raise RuntimeError("Nicla frame does not match its capture acknowledgement")
    return timings, [p[2] for p in packets], [p[3] for p in packets]


def compare(frames, times):
    if len(frames) != 3 or any(frame.shape != frames[1].shape for frame in frames):
        raise ValueError("Three images of the same size are required")
    before, on, after = (wetlib.lab(frame)[..., 0] for frame in frames)
    t0, t1, t2 = times
    if not t0 < t1 < t2:
        raise ValueError("Capture timestamps are not increasing")
    after_weight = (t1 - t0) / (t2 - t0)
    off_at_on = (1.0 - after_weight) * before + after_weight * after
    return on - before, on - off_at_on, after_weight


def label(img, title):
    pane = cv2.copyMakeBorder(img, 28, 0, 0, 0, cv2.BORDER_CONSTANT, value=(27, 31, 35))
    cv2.putText(pane, title, (8, 19), cv2.FONT_HERSHEY_SIMPLEX, 0.46,
                (241, 245, 249), 1, cv2.LINE_AA)
    return pane


def comparison_image(frames, times, vmax, condition):
    pair, triple, weight = compare(frames, times)
    if vmax is None:
        vmax = max(5.0, float(np.percentile(np.maximum(pair, triple), 99.5)))
    top = np.hstack([label(img, name) for img, name in zip(frames, ("OFF before", "ON", "OFF after"))])
    on = frames[1]
    views = []
    for difference, title in ((pair, "2 frames: ON - first OFF"),
                              (triple, "3 frames: ON - estimated OFF")):
        heat = wetlib.heatmap(difference, vmax=vmax)
        alpha = (np.clip(difference / vmax, 0, 1) * 0.8)[..., None]
        overlay = np.rint(on * (1 - alpha) + heat * alpha).astype(np.uint8)
        views.append(label(overlay, title))

    info = np.full_like(on, (27, 31, 35))
    rows = [f"Scene: {condition}", f"Shared scale: 0 to {vmax:.1f} L",
            f"OFF to ON: {times[1] - times[0]} ms", f"ON to OFF: {times[2] - times[1]} ms",
            f"Weight of last OFF: {weight:.2f}", "Brighter overlay = LED response"]
    for i, row in enumerate(rows):
        cv2.putText(info, row, (12, 27 + 26 * i), cv2.FONT_HERSHEY_SIMPLEX,
                    0.47, (219, 227, 234), 1, cv2.LINE_AA)
    canvas = np.vstack((top, np.hstack((*views, label(info, "TIMING")))))
    return canvas, pair, triple, vmax, weight


def write_comparison(folder, frames, times, vmax, condition):
    canvas, pair, triple, vmax, weight = comparison_image(frames, times, vmax, condition)
    ok, png = cv2.imencode(".png", canvas)
    if not ok:
        raise OSError(f"Could not save comparison in {folder}")
    (folder / "comparison.png").write_bytes(png.tobytes())
    np.savez_compressed(folder / "differences.npz", pair=pair, triple=triple)
    return canvas, vmax, weight


def save_capture(folder, frames, raw_jpegs, timings, camera, args, condition):
    folder.mkdir()
    for filename, jpeg in zip(FRAME_NAMES, raw_jpegs):
        (folder / filename).write_bytes(jpeg)
    times = [item["capture_ms"] for item in timings]
    canvas, vmax, weight = write_comparison(folder, frames, times, args.scale, condition)
    metadata = {
        "condition": condition,
        "frames": list(FRAME_NAMES),
        "timings": timings,
        "camera": camera,
        "display_scale_L": vmax,
        "off_after_weight": weight,
        "discarded_frames_per_shot": args.skip,
        "uno_led_pins": args.led_pin,
        "uno_active_high": not args.active_low,
    }
    temporary = folder / "capture.json.tmp"
    temporary.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(folder / "capture.json")
    print(f"{folder} | OFF-ON-OFF: {times} ms", flush=True)
    return canvas


def open_bench(args):
    with (serial.Serial(args.uno, 115200, timeout=0.25, write_timeout=1) as uno,
          serial.Serial(args.nicla, 115200, timeout=0.25, write_timeout=1) as nicla):
        # Opening the UNO serial connection can reset the AVR.
        time.sleep(1.7)
        uno.reset_input_buffer()
        send(uno, "?")
        expect(uno, "UNO LED READY")
        try:
            start_nicla(nicla)
            expect(nicla, "NICLA BURST READY", timeout=10)
            second = args.led_pin[1] if len(args.led_pin) == 2 else -1
            send(uno, f"P {args.led_pin[0]} {second} {int(not args.active_low)}")
            expect(uno, "UNO LED CONFIGURED")
            camera = lock_camera(uno, nicla)
            nicla.timeout = 2
            folder = args.output / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            folder.mkdir(parents=True)
            if args.once:
                timings, raw_jpegs, frames = capture(uno, nicla, args.skip)
                save_capture(folder / "001_unlabeled", frames, raw_jpegs, timings,
                             camera, args, "unlabeled")
                return
            live_view(uno, nicla, folder, camera, args)
        finally:
            for port in (uno, nicla):
                try:
                    port.write(b"0\n" if port is uno else b"\x03")
                except serial.SerialException:
                    pass


def live_view(uno, nicla, folder, camera, args):
    cv2.namedWindow(WINDOW, cv2.WINDOW_NORMAL)
    cv2.resizeWindow(WINDOW, 980, 560)
    conditions = {ord("c"): "unlabeled", ord("w"): "wet", ord("d"): "dry"}
    result = None
    scheduled = None
    count = 0
    while True:
        if scheduled is not None and time.monotonic() >= scheduled[0]:
            _, condition = scheduled
            timings, raw_jpegs, frames = capture(uno, nicla, args.skip)
            count += 1
            result = save_capture(folder / f"{count:03d}_{condition}", frames, raw_jpegs,
                                  timings, camera, args, condition)
            result = label(result, "R live preview | C capture | W wet | D dry | Q quit")
            scheduled = None
        if result is None:
            send(nicla, "V")
            _, _, _, frame = read_packet(nicla)
            title = "C capture | W wet | D dry | Q quit"
            if scheduled is not None:
                remaining = max(0, scheduled[0] - time.monotonic())
                title = f"{scheduled[1]} in {remaining:.1f} s | R cancel"
            cv2.imshow(WINDOW, label(frame, title))
        else:
            cv2.imshow(WINDOW, result)
        key = cv2.waitKey(25) & 0xFF
        if key in (ord("q"), 27) or cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) < 1:
            break
        if key in conditions:
            scheduled = (time.monotonic() + args.delay, conditions[key])
            result = None
        elif key == ord("r"):
            scheduled = None
            result = None


def offline(args):
    folder = args.replay
    meta = json.loads((folder / "capture.json").read_text(encoding="utf-8"))
    frames = [cv2.imdecode(np.frombuffer((folder / name).read_bytes(), np.uint8), cv2.IMREAD_COLOR)
              for name in FRAME_NAMES]
    if any(frame is None for frame in frames):
        raise ValueError("Could not decode all three images")
    times = [item["capture_ms"] for item in meta["timings"]]
    canvas, _, _, _, _ = comparison_image(frames, times, args.scale or meta["display_scale_L"], meta["condition"])
    cv2.imshow(WINDOW, canvas)
    cv2.waitKey(0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uno", help="UNO COM port")
    parser.add_argument("--nicla", help="Nicla COM port")
    parser.add_argument("--led-pin", type=int, nargs="+", help="one or two existing UNO LED control pins")
    parser.add_argument("--active-low", action="store_true")
    parser.add_argument("--skip", type=int, choices=range(6), default=1, help="discarded frames per shot")
    parser.add_argument("--delay", type=float, default=0, help="seconds from keypress to burst, for solo testing")
    parser.add_argument("--scale", type=float, help="fixed heatmap maximum (L), for comparing several captures")
    parser.add_argument("--output", type=Path, default=Path("captures/usb_led_triplet"))
    parser.add_argument("--once", action="store_true", help="save a single capture without opening a window")
    parser.add_argument("--replay", type=Path, help="open an existing 001_wet or similar folder")
    args = parser.parse_args()
    if args.scale is not None and (not np.isfinite(args.scale) or args.scale <= 0):
        parser.error("--scale must be a positive finite number")
    if not np.isfinite(args.delay) or args.delay < 0:
        parser.error("--delay must be a non-negative finite number")
    if not args.replay:
        if not args.uno or not args.nicla or args.uno.upper() == args.nicla.upper():
            parser.error("provide two distinct ports with --uno and --nicla")
        pins = args.led_pin or []
        if len(set(pins)) != len(pins) or not 1 <= len(pins) <= 2 or any(p not in range(2, 14) for p in pins):
            parser.error("provide one or two distinct --led-pin numbers from 2 through 13")
    try:
        if args.replay:
            offline(args)
        else:
            open_bench(args)
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"USB LED test: {error}\n")
    finally:
        cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
