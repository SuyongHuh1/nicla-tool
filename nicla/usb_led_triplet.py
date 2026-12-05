"""Request-driven Nicla preview and burst capture. The PC controls the UNO LED."""

import struct
import time
import pyb

try:
    import ujson as json
except ImportError:
    import json

import camlib


def write_all(usb, data):
    view = memoryview(data)
    while view:
        if not usb.isconnected():
            raise OSError("USB disconnected")
        count = usb.send(view, timeout=1000)
        if not count:
            raise OSError("USB write timed out")
        view = view[count:]


def line(usb, message):
    write_all(usb, (message + "\n").encode())


def packet(usb, index, jpeg, header):
    body = json.dumps(header).encode()
    write_all(usb, b"NVU2" + struct.pack("<III", index, len(body), len(jpeg)))
    write_all(usb, body)
    write_all(usb, jpeg)


def encode(img, relative_ms):
    return (camlib.jpeg_bytes(img, 75), {
        "w": img.width(), "h": img.height(), "capture_ms": relative_ms,
    })


def main():
    usb = pyb.USB_VCP()
    cam = camlib.Camera(framesize="QVGA", warmup_ms=1600)
    single_buffer = False
    try:
        if hasattr(cam, "c"):
            cam.c.framebuffers(1)
        else:
            camlib.sensor.set_framebuffers(1)
        single_buffer = True
    except (AttributeError, RuntimeError, ValueError, TypeError):
        pass  # Frame skips and the stationary LED check also apply on legacy firmware.

    frames, pending = [], bytearray()
    first_tick = 0
    locked = False
    announced = False
    while True:
        if not usb.isconnected():
            frames, pending = [], bytearray()
            announced = False
            time.sleep_ms(20)
            continue
        if not announced:
            line(usb, "NICLA BURST READY")
            announced = True
        chunk = usb.read(1)
        if not chunk:
            time.sleep_ms(1)
            continue
        if chunk == b"\x03":
            return
        if chunk not in (b"\r", b"\n"):
            if len(pending) < 32:
                pending.extend(chunk)
            continue
        if not pending:
            continue
        parts = bytes(pending).decode().split()
        pending = bytearray()
        if parts == ["LOCK"] and not locked:
            # The host holds the LED on while auto settings settle.
            start = time.ticks_ms()
            while time.ticks_diff(time.ticks_ms(), start) < 450:
                cam.snapshot()
            exposure, gain, wb = cam.state()
            errors = cam.lock(exposure_us=exposure, gain_db=gain, rgb_gain_db=wb)
            if errors:
                line(usb, "ERR camera lock: " + ", ".join(errors))
                continue
            locked = True
            line(usb, "NICLA LOCKED " + json.dumps({
                "exposure_us": exposure, "gain_db": gain, "rgb_gain_db": wb,
                "single_framebuffer": single_buffer,
            }))
        elif parts == ["?"]:
            line(usb, "NICLA BURST READY")
        elif locked and parts == ["V"] and not frames:
            img = cam.snapshot()
            jpeg, header = encode(img, None)
            packet(usb, 0, jpeg, header)
        elif locked and len(parts) == 3 and parts[0] == "C":
            index, skip = int(parts[1]), int(parts[2])
            if index != len(frames) or index >= 3 or not 0 <= skip <= 5:
                line(usb, "ERR unexpected capture stage")
                continue
            for _ in range(skip):
                cam.snapshot()
            img = cam.snapshot()
            now = time.ticks_ms()
            if not frames:
                first_tick = now
            relative_ms = time.ticks_diff(now, first_tick)
            # Release the host to switch the UNO LED before JPEG compression.
            line(usb, "CAP %d %d" % (index, relative_ms))
            frames.append(encode(img, relative_ms))
        elif parts == ["D"] and len(frames) == 3:
            for index, (jpeg, header) in enumerate(frames):
                packet(usb, index, jpeg, header)
            frames = []
        else:
            line(usb, "ERR unsupported command or camera state")


main()
