"""Show the v3 FOMO, color-confirmation and temporal stages over USB."""

import argparse
from contextlib import nullcontext
from datetime import datetime
import json
from math import hypot
from pathlib import Path
import struct
import sys
import time
from zipfile import ZIP_STORED, ZipFile

import cv2
import numpy as np
import serial
from serial.tools.list_ports import comports

from roller_contact import (RollerThreshold, add_roller_arguments, camera_lab,
                            draw_roller_threshold, roller_from_args)
from roller_calibration import CALIBRATION_FILE, load_calibration


PROBE = Path(__file__).with_name("board_probe.py")
REGIONS = Path(__file__).with_name("stool_regions.py")
BANNER = b"raw REPL; CTRL-B to exit\r\n>"
STARTUP_PREFIX = b"STOOL PROBE "
MAGIC = b"NVS3"
WINDOW = "Nicla Vision | v3 detection comparison"
DRIVE_WINDOW = "Nicla Vision | Live driving status"
DRIVE_MAGIC = b"NVD1"
DRIVE_COMMANDS = {
    0: ("STOP", (90, 101, 246), None),
    1: ("TURN LEFT", (240, 207, 87), (-1, 0)),
    2: ("TURN RIGHT", (240, 207, 87), (1, 0)),
    3: ("FORWARD", (114, 223, 116), (0, -1)),
    4: ("REVERSE", (80, 184, 249), (0, 1)),
    5: ("ALIGNED", (114, 223, 116), None),
}
STAGES = (("fomo", "1  FOMO", (235, 170, 60)),
          ("color", "2  Connected LAB regions", (0, 182, 250)),
          ("baseline", "3  Original v3 / 3-of-5", (230, 180, 145)),
          ("confirmed", "4  Merged + smoothed", (105, 210, 95)))


def start_probe(port, demo=False):
    port.write(b"\r\x03\x03\x02")
    time.sleep(0.35)
    port.reset_input_buffer()
    port.write(b"\r\x01")
    if not port.read_until(BANNER, size=65536).endswith(BANNER):
        raise RuntimeError("Nicla raw REPL did not respond. Close OpenMV IDE and other viewers.")
    # Reset from raw REPL to free camera and model resources while skipping main.py.
    port.write(b"\x04")
    if not port.read_until(BANNER, size=8192).endswith(BANNER):
        raise RuntimeError("Nicla did not return to raw REPL after the soft reset.")
    payload = b"\n".join(path.read_bytes().replace(b"\r\n", b"\n") for path in (REGIONS, PROBE))
    if demo:
        payload = b"DEMO = True\n" + payload
    for offset in range(0, len(payload), 128):
        port.write(payload[offset:offset + 128])
        time.sleep(0.01)
    port.write(b"\x04")
    if read_exact(port, 2) != b"OK":
        raise RuntimeError("Nicla did not acknowledge the RAM probe.")
    reply = port.read_until(STARTUP_PREFIX, size=8192)
    result = port.readline() if reply.endswith(STARTUP_PREFIX) else b""
    if result.rstrip() != b"READY":
        detail = (reply + result).decode(errors="replace").strip()
        raise RuntimeError("Probe failed to start. Check the installed v3 files.\n" + detail)


def read_exact(port, count):
    data = bytearray()
    while len(data) < count:
        chunk = port.read(count - len(data))
        if not chunk:
            raise TimeoutError("No diagnostic data received from the Nicla.")
        data.extend(chunk)
    return bytes(data)


def read_packet(port):
    prefix = read_exact(port, len(MAGIC))
    if prefix != MAGIC:
        error = prefix + port.read_until(b"STOOL PROBE ERROR", size=4096)
        raise RuntimeError("Diagnostic stream stopped:\n" + error.decode(errors="replace").strip())
    header_size, jpeg_size = struct.unpack("<II", read_exact(port, 8))
    if not 2 <= header_size <= 262144 or not 0 <= jpeg_size <= 524288:
        raise ValueError("Invalid diagnostic frame size.")
    header = json.loads(read_exact(port, header_size))
    jpeg = read_exact(port, jpeg_size)
    image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR) if jpeg else None
    return header, image, jpeg


def drive_packets(port):
    """Read the installed v3 monitor without sending commands to the board."""
    buffer = bytearray()
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        buffer.extend(port.read(min(max(1, port.in_waiting), 8192)))
        while True:
            start = buffer.find(DRIVE_MAGIC)
            if start < 0:
                del buffer[:-3]
                break
            del buffer[:start]
            if len(buffer) < 16:
                break
            _, head_size, jpeg_size = struct.unpack_from("<III", buffer, 4)
            if not 2 <= head_size <= 16384 or not 0 <= jpeg_size <= 300000:
                del buffer[:4]
                continue
            end_header = 16 + head_size
            end_packet = end_header + jpeg_size
            next_start = buffer.find(DRIVE_MAGIC, 16)
            if next_start != -1 and next_start < end_packet:
                del buffer[:next_start]
                continue
            if len(buffer) < end_packet:
                break
            raw_header, jpeg = buffer[16:end_header], bytes(buffer[end_header:end_packet])
            del buffer[:end_packet]
            try:
                header = json.loads(raw_header)
            except (ValueError, UnicodeError):
                continue
            if not isinstance(header, dict) or "steer" not in header:
                continue
            image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR) if jpeg else None
            deadline = time.monotonic() + 4
            yield drive_display_header(header), image, jpeg
    raise TimeoutError("No v3 video received. Check the installed v3 main.py and USB cable.")


def drive_display_header(header):
    steer = header["steer"]
    header["selected"] = []
    header["drive_source"] = "V3 UART command"
    if steer.get("phase") == "track" and steer.get("lock"):
        lx, ly = steer["lock"]
        candidates = [item for item in header.get("det", [])
                      if item.get("cls") == "stool" and item.get("bbox")]

        def lock_distance(item):
            if item.get("refined") is not False:
                x, y, w, h = item["bbox"]
                return hypot(x + w / 2 - lx, y + h / 2 - ly)
            return hypot(item["cx"] - lx, item["cy"] - ly)

        if candidates:
            header["selected"] = [min(candidates, key=lock_distance)]
    return header


def status(header):
    if "selected" in header:
        steer = header["steer"]
        return (f"Target {len(header['selected'])}   |   {steer.get('phase', 'initializing')}   |   "
                f"{steer.get('name', 'stop')}   |   {steer.get('reason', 'waiting')}")
    fomo, color, baseline, final = (len(header[key]) for key, _, _ in STAGES)
    duplicates = sum("duplicate_of" in item for item in header["color"])
    return (f"{fomo} FOMO -> {color} LAB   |   LAB rejected {fomo - color}"
            f"   |   Duplicates {duplicates}   |   Temporal rejected {color - duplicates - final}"
            f"   |   Original {baseline} / New {final}")


def draw_text(frame, value, x, y, color=(230, 232, 234), scale=0.47):
    cv2.putText(frame, value, (x, y), cv2.FONT_HERSHEY_SIMPLEX, scale, color, 1, cv2.LINE_AA)


def draw_box(frame, rect, color, thickness=1):
    x, y, w, h = rect
    cv2.rectangle(frame, (x, y), (x + w - 1, y + h - 1), color, thickness)


def record_button(frame, recording):
    x, h = frame.shape[1] - 112, frame.shape[0]
    cv2.rectangle(frame, (x, h - 35), (x + 103, h - 9),
                  (44, 62, 174) if recording else (54, 70, 81), -1)
    draw_text(frame, "STOP (R)" if recording else "RECORD (R)", x + 10, h - 17)
    return frame


def render_demo(header, frame, recording):
    display = frame.copy()
    steer = header["steer"]
    gx, gy = steer.get("target", (frame.shape[1] // 2, frame.shape[0] - 40))
    cv2.drawMarker(display, (gx, gy), (245, 214, 76), cv2.MARKER_CROSS, 13, 1)
    for item in header["selected"]:
        draw_box(display, item["bbox"], (105, 235, 106), 2)
        x, y = item["bbox"][:2]
        draw_text(display, f"Stool {item['conf']:.2f}", x, max(15, y - 5), (105, 235, 106))
    display = cv2.resize(display, (640, 480), interpolation=cv2.INTER_NEAREST)
    cmd = header.get("sig", steer.get("sig"))
    label, color, arrow = DRIVE_COMMANDS.get(cmd, ("WAITING", (175, 189, 202), None))
    source = header.get("drive_source", "Preview / UART off")
    cv2.rectangle(display, (12, 12), (273, 91), (29, 34, 41), -1)
    cv2.rectangle(display, (12, 12), (16, 91), color, -1)
    draw_text(display, source, 26, 34, (200, 212, 222), .49)
    cv2.putText(display, label, (26, 70), cv2.FONT_HERSHEY_SIMPLEX,
                .85, color, 2, cv2.LINE_AA)
    if arrow is not None:
        dx, dy = arrow
        cv2.arrowedLine(display, (230 - dx * 13, 64 - dy * 13),
                        (230 + dx * 13, 64 + dy * 13), color, 2, cv2.LINE_AA, tipLength=.35)
    elif cmd == 0:
        cv2.rectangle(display, (223, 57), (237, 71), color, -1)
    elif cmd == 5:
        cv2.polylines(display, [np.array(((220, 64), (227, 71), (240, 55)), dtype=np.int32)],
                      False, color, 2, cv2.LINE_AA)
    display = cv2.copyMakeBorder(display, 0, 54, 0, 0, cv2.BORDER_CONSTANT, value=(29, 31, 34))
    draw_text(display, f"{status(header)}   |   {header['fps']:.1f} fps", 10, 500)
    draw_text(display, f"Command {cmd if cmd is not None else '-'}   |   V3 single target",
              10, 522, (185, 193, 202))
    return record_button(display, recording)


def render(header, frame, recording=False, calibrating_roller=False):
    if frame is None:
        frame = np.zeros((240, 320, 3), dtype=np.uint8)
        draw_text(frame, "JPEG unavailable for this frame", 12, 35)
    if "selected" in header:
        return render_demo(header, frame, recording)
    panes = []
    for key, label, color in STAGES:
        pane = frame.copy()
        if key == "color":
            passed_ids = {seed for item in header["color"] for seed in item.get("member_ids", [item["id"]])}
            for item in header["fomo"]:
                if item["id"] not in passed_ids:
                    draw_box(pane, item["fomo_bbox"], (90, 105, 255))
                    x, y = item["fomo_bbox"][:2]
                    draw_text(pane, f"#{item['id']} LAB fail", x, max(12, y - 4), (90, 105, 255), .37)
        for item in header[key]:
            x, y, w, h = item["fomo_bbox" if key == "fomo" else "bbox"]
            if key == "color":
                draw_box(pane, item["roi"], (250, 215, 70))
            draw_box(pane, (x, y, w, h), color, 2 if key == "confirmed" else 1)
            cv2.drawMarker(pane, (item["cx"], item["cy"]), color, cv2.MARKER_CROSS, 9, 1)
            score = f"#{item['id']} {item['conf']:.2f}"
            if key in ("color", "confirmed"):
                score += f"  {len(item.get('member_ids', [item['id']]))} seeds"
            if key in ("baseline", "confirmed"):
                score += f"  {item['temporal_hits']}/{item['temporal_window']}"
            draw_text(pane, score, x, max(12, y - 4), color, 0.40)
        if key == "confirmed":
            if calibrating_roller:
                cv2.rectangle(pane, (7, 6), (230, 27), (28, 30, 34), -1)
                draw_text(pane, "Click the floor contact height", 12, 21)
            elif header.get("roller_contact"):
                draw_roller_threshold(pane, header["roller_contact"])
        pane = cv2.copyMakeBorder(pane, 28, 0, 0, 0, cv2.BORDER_CONSTANT, value=(29, 31, 34))
        draw_text(pane, f"{label}  ({len(header[key])})", 9, 18, color)
        panes.append(pane)

    combined = cv2.copyMakeBorder(np.hstack(panes), 0, 72, 0, 0,
                                  cv2.BORDER_CONSTANT, value=(29, 31, 34))
    settings = header["settings"]
    y = combined.shape[0] - 53
    draw_text(combined, f"{status(header)}   |   {header['fps']:.1f} fps   |   Q quit", 9, y)
    draw_text(combined, f"FOMO >= {settings['threshold']:.2f}   |   LAB "
              f"{'required' if settings['color_required'] else 'optional'}   |   "
              f"Consensus {settings['hits']}/{settings['window']} within {settings['radius_px']} px   |   "
              f"Exposure {settings['exposure_us']} us   |   Gain {settings['gain_db']} dB", 9, y + 19)
    draw_text(combined, "LAB: cyan = search ROI, red = unmatched seed   |   "
              + f"Detect {header.get('detect_ms', '--')} ms  USB {header.get('usb_ms', '--')} ms",
              9, y + 39, (190, 197, 209))
    draw_text(combined, "C  height  |  W / S  move  |  J / L  angle  |  P  save",
              685, y + 39, (190, 197, 209))
    return record_button(combined, recording)


class Recording:
    def __init__(self, directory):
        self.directory = directory
        self.writer = None
        self.log = None
        self.raw = None
        self.path = None
        self.started = self.frames = 0

    def start(self, image):
        self.directory.mkdir(parents=True, exist_ok=True)
        name = datetime.now().strftime("nicla_v3_diagnostic_%Y%m%d_%H%M%S_%f")
        height, width = image.shape[:2]
        for extension, codec in ((".mp4", "mp4v"), (".avi", "MJPG")):
            path = self.directory / (name + extension)
            writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*codec), 12, (width, height))
            if writer.isOpened():
                try:
                    self.log = path.with_suffix(".jsonl").open("x", encoding="utf-8")
                    self.raw = ZipFile(path.with_name(path.stem + "_raw.zip"), "x", ZIP_STORED)
                except OSError:
                    if self.log is not None:
                        self.log.close()
                        self.log = None
                    writer.release()
                    raise
                self.path, self.writer = path, writer
                self.started, self.frames = time.monotonic(), 0
                print(f"Recording: {path}", flush=True)
                return
            writer.release()
        raise OSError("Could not start video recording.")

    def write(self, image, header, jpeg):
        if self.writer is None:
            return
        self.log.write(json.dumps(header) + "\n")
        if jpeg:
            self.raw.writestr(f"{header['seq']:06d}.jpg", jpeg)
        frames_due = int((time.monotonic() - self.started) * 12) + 1
        while self.frames < frames_due:
            self.writer.write(image)
            self.frames += 1

    def stop(self):
        if self.writer is not None:
            self.writer.release()
            self.log.close()
            self.raw.close()
            self.writer = self.log = self.raw = None
            print(f"Saved video, stage data and raw frames: {self.path}", flush=True)


def run_viewer(args, log, monitor, roller):
    recording = Recording(args.record_dir)
    if not args.attach:
        print("Bench diagnostic only. Turn off the vehicle motor and roller power before running.")
    window = DRIVE_WINDOW if args.demo or args.attach else WINDOW
    with serial.Serial(args.port, 115200, timeout=.2 if args.attach else 4, write_timeout=3) as port:
        try:
            if not args.attach:
                start_probe(port, demo=args.demo)
            packets = drive_packets(port) if args.attach else None
            count = 0
            button_clicks, calibrating_roller = [], False
            if not args.headless:
                cv2.namedWindow(window, cv2.WINDOW_AUTOSIZE)

                def on_mouse(event, x, y, _flags, _param):
                    if event == cv2.EVENT_LBUTTONUP:
                        button_clicks.append((x, y))

                cv2.setMouseCallback(window, on_mouse)
            while not args.frames or count < args.frames:
                header, image, jpeg = next(packets) if packets is not None else read_packet(port)
                count += 1
                if count == 1:
                    print(json.dumps(header.get("settings", header.get("info", {})), indent=2))
                if roller is not None and image is not None and not calibrating_roller:
                    settings = header["settings"]
                    header["roller_contact"] = roller.evaluate(camera_lab(image), header["confirmed"],
                                                                settings["region_lab"],
                                                                min_blob_pixels=settings["min_blob_pixels"])
                if log:
                    log.write(json.dumps(header) + "\n")
                if monitor and image is not None:
                    monitor.publish(header, jpeg)
                if args.headless or count % 10 == 1:
                    print(f"#{header['seq']:05d}  {header['fps']:.1f} fps  {status(header)}", flush=True)
                if not args.headless:
                    screen = render(header, image, recording.writer is not None, calibrating_roller)
                    recording.write(screen, header, jpeg)
                    cv2.imshow(window, screen)
                    key = cv2.waitKey(1) & 0xFF
                    if key in (ord("q"), 27):
                        break
                    h, w = screen.shape[:2]
                    clicked = any(w - 112 <= x <= w - 9 and h - 35 <= y <= h - 9
                                  for x, y in button_clicks)
                    if not args.attach and not args.demo:
                        if key == ord("c"):
                            calibrating_roller = not calibrating_roller
                            button_clicks.clear()
                        if calibrating_roller and image is not None:
                            height, width = image.shape[:2]
                            for x, y in button_clicks:
                                if not (3 * width <= x < 4 * width and 28 <= y < 28 + height):
                                    continue
                                contact_y = y - 28
                                lead = min(args.roller_lead_px if roller is None else roller.lead_px, contact_y)
                                angle = args.roller_line_angle if roller is None else roller.angle
                                try:
                                    roller = RollerThreshold.across_frame(width, height, contact_y, angle,
                                                                         lead, args.roller_min_span_px)
                                except ValueError as error:
                                    print(error, flush=True)
                                else:
                                    calibrating_roller = False
                                    print(f"Roller calibration: --roller-line-y {contact_y} "
                                          f"--roller-line-angle {roller.angle:.2f} --roller-lead-px {lead}", flush=True)
                                break
                        if roller is not None and image is not None and key in (ord("j"), ord("l")):
                            height, width = image.shape[:2]
                            center_y = round((roller.left[1] + roller.right[1]) / 2)
                            angle = max(-45, min(45, round(roller.angle) + (1 if key == ord("l") else -1)))
                            roller = RollerThreshold.across_frame(width, height, center_y, angle,
                                                                 roller.lead_px, roller.min_span_px)
                            print(f"--roller-line-y {center_y} --roller-line-angle {roller.angle:.2f} "
                                  f"--roller-lead-px {roller.lead_px}", flush=True)
                        if roller is not None and image is not None and key in (ord("w"), ord("s")):
                            roller = roller.shift_height(-1 if key == ord("w") else 1, image.shape[0])
                            x1, y1 = roller.left
                            x2, y2 = roller.right
                            print(f"--roller-points {x1} {y1} {x2} {y2} --roller-lead-px {roller.lead_px}", flush=True)
                        if roller is not None and key in (ord("["), ord("]")):
                            roller = roller.with_lead(roller.lead_px + (1 if key == ord("]") else -1))
                            print(f"--roller-lead-px {roller.lead_px}", flush=True)
                        if roller is not None and key == ord("p"):
                            try:
                                roller.save(args.roller_calibration)
                            except OSError as error:
                                print(f"Could not save roller calibration: {error}", flush=True)
                            else:
                                print(f"Roller calibration saved: {args.roller_calibration.resolve()}", flush=True)
                    button_clicks.clear()
                    if key == ord("r") or clicked:
                        if recording.writer is None:
                            recording.start(screen)
                            recording.write(screen, header, jpeg)
                        else:
                            recording.stop()
                    if cv2.getWindowProperty(window, cv2.WND_PROP_VISIBLE) < 1:
                        break
        finally:
            recording.stop()
            if not args.attach:
                try:
                    port.write(b"\x03\x03\x02")
                except OSError:
                    pass
            if not args.headless:
                cv2.destroyAllWindows()
            if not args.attach:
                print("Press the Nicla reset button to restart its installed main.py.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--port", help="Nicla port, e.g. COM4 or /dev/cu.usbmodem...")
    mode.add_argument("--list-ports", action="store_true")
    view_mode = parser.add_mutually_exclusive_group()
    view_mode.add_argument("--demo", action="store_true", help="Preview one target and its command with UART off")
    view_mode.add_argument("--attach", action="store_true", help="Read the installed v3 driving stream without interrupting it")
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--frames", type=int, default=0, help="Exit after this many frames; 0 runs continuously")
    parser.add_argument("--log", type=Path, help="Save JSON Lines telemetry in a new file")
    parser.add_argument("--record-dir", type=Path, default=Path("recordings/nicla-v3"))
    parser.add_argument("--web-port", type=int, help="Serve the landscape dashboard on localhost in attach mode")
    parser.add_argument("--uno-port", help="UNO USB port for vehicle task logs, distinct from the Nicla port")
    add_roller_arguments(parser)
    parser.add_argument("--roller-calibration", type=Path, default=Path(CALIBRATION_FILE),
                        help="Load at startup and save with P in the comparison view")
    args = parser.parse_args()
    if args.web_port is not None and (args.demo or not 1 <= args.web_port <= 65535):
        parser.error("--web-port requires the comparison or attach view and a port between 1 and 65535")
    if args.uno_port and (not args.attach or args.web_port is None or not args.port
                          or args.uno_port.casefold() == args.port.casefold()):
        parser.error("--uno-port requires --attach, --web-port, and a separate USB port")
    try:
        roller = roller_from_args(args)
        if roller is None and not (args.demo or args.attach or args.list_ports) and args.roller_calibration.is_file():
            roller = RollerThreshold(*load_calibration(args.roller_calibration))
    except (TypeError, KeyError, ValueError, OSError) as error:
        parser.error(str(error))
    if (roller is not None or args.roller_line_angle) and (args.attach or args.demo):
        parser.error("Roller calibration requires the comparison view")
    if args.headless and roller is None and (args.roller_lead_px or args.roller_line_angle):
        parser.error("Headless roller calibration requires endpoints")
    if args.list_ports:
        for port in sorted(comports()):
            print(f"{port.device}: {port.description}")
        return
    if args.frames < 0:
        parser.error("--frames must be at least 0")

    report = args.log.open("x", encoding="utf-8") if args.log else nullcontext()
    web = nullcontext()
    vehicle = nullcontext()
    if args.uno_port is not None:
        from vehicle_status import VehicleSerial

        vehicle = VehicleSerial(args.uno_port)
    if args.web_port is not None:
        from web_monitor import V3WebMonitor

        web = V3WebMonitor(args.web_port, vehicle if args.uno_port else None)
    with report as log, vehicle, web as monitor:
        last_error = None
        while True:
            try:
                run_viewer(args, log, monitor, roller)
                return
            except (serial.SerialException, TimeoutError) as error:
                if monitor is None or not args.attach or args.frames:
                    raise
                monitor.clear()
                if str(error) != last_error:
                    last_error = str(error)
                    print(f"Waiting for v3 on {args.port}: {error}", flush=True)
                time.sleep(1)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (OSError, RuntimeError, ValueError) as error:
        sys.exit(str(error))
