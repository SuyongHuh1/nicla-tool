"""Host serial protocol shared by the UNO LED capture and live viewers."""

import time


def send(port, command):
    port.write((command + "\n").encode("ascii"))


def expect(port, prefix, timeout=6):
    until = time.monotonic() + timeout
    received = bytearray()
    while time.monotonic() < until:
        chunk = port.readline()
        if not chunk:
            continue
        received.extend(chunk)
        if not received.endswith(b"\n"):
            continue
        reply = received.decode("ascii", errors="replace").strip()
        received.clear()
        if reply.startswith(prefix):
            return reply[len(prefix):].strip()
        if reply.startswith("ERR ") or reply.startswith("Traceback"):
            raise RuntimeError(f"{port.port}: {reply}")
    raise TimeoutError(f"{port.port}: no {prefix!r} reply")


def set_light(uno, on):
    send(uno, "1" if on else "0")
    expect(uno, "UNO LED ON" if on else "UNO LED OFF")
