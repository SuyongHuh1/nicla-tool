"""Run the trained liquid model in Nicla RAM and display its USB telemetry."""

import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import struct
import sys
import time

import cv2
import numpy as np
import serial

from usb_viewer import MAX_JPEG, find_nicla_port, read_exact
from uno_usb_led import expect, send, set_light


ROOT = Path(__file__).resolve().parents[1]
WINDOW = "Nicla Vision - Live Liquid Detection"
DEFAULT_MODEL = ROOT / "models" / "wet_edge_region_v1.json"
MAX_HEADER = 64 * 1024


def start_in_ram(port, model_path, mode, led_pin, settle, limit, uno=None):
    model = model_path.read_text(encoding="ascii")
    camera = (ROOT / "nicla" / "camlib.py").read_text(encoding="utf-8")
    core = (ROOT / "nicla" / "wet_edge_core.py").read_text(encoding="utf-8")
    runtime = (ROOT / "nicla" / "wet_edge_live.py").read_text(encoding="utf-8")
    # Keeping this invocation in a separate namespace avoids persistent board files.
    code = ("scope = {'__name__': 'wet_edge_ram'}\n"
            "try:\n"
            " camera_scope = {'__name__': 'wet_edge_camera'}\n"
            f" exec({ascii(camera)}, camera_scope)\n"
            " class CameraHelpers:\n  pass\n"
            " scope['camlib'] = CameraHelpers()\n"
            " for name in ('Camera', 'Illuminator', 'jpeg_bytes'):\n"
            "  setattr(scope['camlib'], name, camera_scope[name])\n"
            f" exec({ascii(core)}, scope)\n exec({ascii(runtime)}, scope)\n"
            f" scope['wet_live'](scope['json'].loads({ascii(model)}), {mode!r}, {led_pin!r}, {settle}, {limit}, {uno is not None})\n"
            "except Exception as exc:\n import sys\n sys.print_exception(exc)\n")
    port.write(b"\r\x03\x03")
    time.sleep(0.35)
    port.reset_input_buffer()
    port.write(b"\r\x01")
    if not port.read_until(b"raw REPL; CTRL-B to exit\r\n>").endswith(b"raw REPL; CTRL-B to exit\r\n>"):
        raise RuntimeError("Could not start the Nicla raw REPL. Close OpenMV/other serial viewers.")
    payload = code.encode("ascii")
    # Pace writes for the raw REPL on older OpenMV firmware.
    for offset in range(0, len(payload), 64):
        port.write(payload[offset:offset + 64])
        time.sleep(0.004)
    port.write(b"\x04")
    if read_exact(port, 2) != b"OK":
        raise RuntimeError("Nicla did not acknowledge the uploaded RAM script")
    phase = b"WET EDGE WARMUP\n" if uno is not None else b"WET EDGE READY\n"
    wait_startup(port, phase)
    if uno is not None:
        set_light(uno, True)
        send(port, "LOCK")
        wait_startup(port, b"WET EDGE READY\n")
        set_light(uno, False)


def wait_startup(port, phase):
    startup = port.read_until(phase, size=2048)
    if not startup.endswith(phase):
        raise RuntimeError("Nicla startup failed: " + startup.decode("utf-8", errors="replace").strip())


def read_live_packet(port):
    # With this dedicated board program a text traceback is a protocol error.
    prefix = read_exact(port, 4)
    if prefix != b"NVU2":
        end = port.read_until(b"\x04", size=2048)
        raise RuntimeError("Nicla stream stopped: " + (prefix + end).decode("utf-8", errors="replace").strip())
    seq, size, jpeg_length = struct.unpack("<III", read_exact(port, 12))
    if not 2 <= size <= MAX_HEADER or not 32 <= jpeg_length <= MAX_JPEG:
        raise RuntimeError(f"Invalid board frame {seq}")
    header = json.loads(read_exact(port, size).decode())
    frame = cv2.imdecode(np.frombuffer(read_exact(port, jpeg_length), dtype=np.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        raise RuntimeError(f"Invalid board JPEG {seq}")
    off = None
    off_size = header.get("off_jpeg_size", 0)
    if off_size:
        if not 32 <= off_size <= MAX_JPEG:
            raise RuntimeError(f"Invalid OFF image size for frame {seq}")
        off = cv2.imdecode(np.frombuffer(read_exact(port, off_size), dtype=np.uint8), cv2.IMREAD_COLOR)
        if off is None or off.shape != frame.shape:
            raise RuntimeError(f"Invalid OFF image for frame {seq}")
    return header, frame, off


def start_uno(uno, pins, active_low):
    time.sleep(1.7)  # UNO USB serial open may reset the board.
    uno.reset_input_buffer()
    send(uno, "?")
    expect(uno, "UNO LED READY")
    second = pins[1] if len(pins) == 2 else -1
    send(uno, f"P {pins[0]} {second} {int(not active_low)}")
    expect(uno, "UNO LED CONFIGURED")


def capture_from_uno(nicla, uno):
    # Keep the LED state stable until Nicla confirms that exposure has ended.
    send(nicla, "OFF")
    expect(nicla, "WET OFF CAPTURED")
    set_light(uno, True)
    send(nicla, "ON")
    expect(nicla, "WET ON CAPTURED")
    set_light(uno, False)
    return read_live_packet(nicla)


def safe_write(port, output):
    try:
        port.write(output)
    except (OSError, serial.SerialException):
        pass


def overlay(frame, header, mask_visible, off=None):
    if header.get("detector") != "wet_fixed_point":
        raise RuntimeError("The received frames are from a different Nicla program")
    width, height = header["grid"]
    data = np.frombuffer(header["mask"].encode("ascii"), np.uint8)
    color = (50, 225, 245) if header["wet"] else (130, 215, 150)
    if mask_visible:
        grid = (data == ord("1")).astype(np.uint8).reshape(height, width)
        mask = cv2.resize(grid, (frame.shape[1], frame.shape[0]), interpolation=cv2.INTER_NEAREST) > 0
        frame[mask] = (0.52 * frame[mask] + 0.48 * np.array((60, 220, 60))).astype(np.uint8)
    for detection in header["det"]:
        x, y, w, h = detection["bbox"]
        cv2.rectangle(frame, (x, y), (x + w, y + h), color, 2)
        cv2.drawMarker(frame, (detection["cx"], detection["cy"]), color, cv2.MARKER_CROSS, 13, 1)
    if off is not None:
        cv2.putText(off, "LED OFF", (9, 18), cv2.FONT_HERSHEY_SIMPLEX, .48, (245, 230, 205), 1, cv2.LINE_AA)
        cv2.putText(frame, "LED ON + BOARD MASK", (9, 18), cv2.FONT_HERSHEY_SIMPLEX, .48, (245, 230, 205), 1, cv2.LINE_AA)
        frame = np.hstack((off, frame))
    frame = cv2.resize(frame, None, fx=1.5 if off is not None else 2, fy=1.5 if off is not None else 2)
    frame = cv2.copyMakeBorder(frame, 82, 0, 0, 0, cv2.BORDER_CONSTANT, value=(23, 27, 30))
    cv2.rectangle(frame, (0, 0), (frame.shape[1], 75), (23, 27, 30), -1)
    state = "WET CANDIDATE" if header["wet"] else "NO CANDIDATE"
    score_kind = "scene score" if header.get("decision") == "region" else "score"
    cv2.putText(frame, f"NICLA ON-BOARD  |  {state}  |  {score_kind} {header['wet_score']:02d}",
                (10, 27), cv2.FONT_HERSHEY_SIMPLEX, .59, color, 1, cv2.LINE_AA)
    timing = f"{header['pipeline']}  |  {header['fps']:.1f} fps  |  {header['inference_ms']} ms inference"
    if header.get("pair_gap_ms") is not None:
        timing += f"  |  OFF to ON {header['pair_gap_ms']} ms"
    cv2.putText(frame, timing, (10, 49), cv2.FONT_HERSHEY_SIMPLEX, .43, (220, 220, 220), 1, cv2.LINE_AA)
    cv2.putText(frame, "M mask  |  Q quit   (experimental)", (10, 68),
                cv2.FONT_HERSHEY_SIMPLEX, .43, (190, 190, 190), 1, cv2.LINE_AA)
    return frame


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port")
    parser.add_argument("--model", type=Path, default=DEFAULT_MODEL)
    parser.add_argument("--mode", choices=("single", "pair"), default="single")
    parser.add_argument("--led-pin", help="Nicla LED driver pin for pair mode (not UNO)")
    parser.add_argument("--uno", help="UNO serial port for USB-controlled pair mode")
    parser.add_argument("--uno-led-pin", type=int, nargs="+", help="one or two wired UNO LED driver pins")
    parser.add_argument("--uno-active-low", action="store_true")
    parser.add_argument("--settle", type=int, choices=range(4), default=1)
    parser.add_argument("--probe", type=int, default=0, help="Read this many on-board frames without a GUI")
    args = parser.parse_args()
    if args.mode == "pair" and bool(args.led_pin) == bool(args.uno):
        parser.error("pair mode requires either --led-pin on Nicla or --uno")
    if args.uno is not None:
        pins = args.uno_led_pin or []
        if args.mode != "pair" or not args.port or args.port.upper() == args.uno.upper():
            parser.error("UNO mode requires --mode pair and distinct --uno / --port ports")
        if not 1 <= len(pins) <= 2 or len(set(pins)) != len(pins) or any(p not in range(2, 14) for p in pins):
            parser.error("provide the wired UNO pins with --uno-led-pin (one or two distinct pins, 2-13)")
    if args.probe < 0:
        parser.error("--probe cannot be negative")
    try:
        with ExitStack() as connections:
            uno = None
            if args.uno is not None:
                uno = connections.enter_context(serial.Serial(args.uno, 115200, timeout=0.25, write_timeout=1))
                connections.callback(safe_write, uno, b"0\n")
                start_uno(uno, args.uno_led_pin, args.uno_active_low)
            port = connections.enter_context(serial.Serial(find_nicla_port(args.port), 115200, timeout=7, write_timeout=3))
            try:
                start_in_ram(port, args.model, args.mode, args.led_pin, args.settle, args.probe, uno)
                shown, mask_visible = False, True
                count = 0
                while not args.probe or count < args.probe:
                    header, frame, off = capture_from_uno(port, uno) if uno is not None else read_live_packet(port)
                    if header.get("detector") != "wet_fixed_point":
                        raise RuntimeError("The received frames are from a different Nicla program")
                    count += 1
                    if not shown or args.probe:
                        print(f"Nicla frame {count}: {header['pipeline']}, {header['fps']} fps, "
                              f"{header['capture_ms']} ms capture + {header['inference_ms']} ms inference, "
                              f"wet score {header['wet_score']}, OFF to ON {header.get('pair_gap_ms')} ms, "
                              f"lock warnings {header['lock_errors']}", flush=True)
                    if args.probe:
                        continue
                    cv2.imshow(WINDOW, overlay(frame, header, mask_visible, off))
                    shown = True
                    key = cv2.waitKey(1) & 0xFF
                    if key in (27, ord("q")) or cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) < 1:
                        break
                    if key == ord("m"):
                        mask_visible = not mask_visible
            finally:
                if uno is not None:
                    safe_write(uno, b"0\n")
                safe_write(port, b"\x03\x03\x02")
    finally:
        cv2.destroyAllWindows()


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError) as error:
        sys.exit(str(error))
