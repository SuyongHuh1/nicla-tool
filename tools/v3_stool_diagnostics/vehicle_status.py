"""Read UNO's USB dashboard output independently of the camera stream."""

from threading import Event, Lock, Thread
import time

import serial


TASKS = {"IDLE", "MOVE", "ALIGN", "STOP", "COLLECT", "VERIFY"}
PICK_STATES = {"PICK_SPINUP", "PICK_PUSH", "PICK_HOLD", "PICK_RETURN"}
STATE_TASKS = {"IDLE": "IDLE", "REACQUIRE": "VERIFY", "VERIFY": "VERIFY",
               **dict.fromkeys(PICK_STATES, "COLLECT")}
COMMAND_TASKS = {"NONE": "STOP", "LEFT": "ALIGN", "RIGHT": "ALIGN",
                 "STRAIGHT": "MOVE", "BACK": "MOVE", "OKAY": "STOP"}
HEARTBEAT_TIMEOUT = 1.5


class VehicleLog:
    def __init__(self):
        self.reset()

    def reset(self):
        self.state = None
        self.command = None
        self.task = None
        self.heartbeat = None

    def feed(self, line, now):
        tag, _, value = line.decode("ascii", errors="replace").strip().partition(" ")
        if tag == "[TASK]" and value in TASKS:
            self.task, self.heartbeat = value, now
        elif tag == "[STATE]" and (value == "APPROACH" or value in STATE_TASKS):
            self.state = value
        elif tag == "[VISION]" and value in COMMAND_TASKS:
            self.command = value
        elif tag == "motor" and value == "ready":
            self.reset()

    def snapshot(self, now):
        if self.heartbeat is not None:
            if now - self.heartbeat > HEARTBEAT_TIMEOUT:
                return {"connected": False, "task": None, "source": "uno"}
            return {"connected": True, "task": self.task, "source": "uno"}
        task = COMMAND_TASKS.get(self.command) if self.state == "APPROACH" else STATE_TASKS.get(self.state)
        return {"connected": True, "task": task, "source": "uno-log"}


class VehicleSerial:
    def __init__(self, name):
        self.name = name
        self.stop = Event()
        self.lock = Lock()
        self.log = VehicleLog()
        self.connected = False

    def __enter__(self):
        self.thread = Thread(target=self.read, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *_exc):
        self.stop.set()
        self.thread.join()

    def snapshot(self):
        with self.lock:
            if not self.connected:
                return {"connected": False, "task": None, "source": "uno"}
            return self.log.snapshot(time.monotonic())

    def read(self):
        previous_error = None
        while not self.stop.is_set():
            link = serial.Serial(baudrate=115200, timeout=.2)
            link.dtr = False
            link.rts = False
            link.port = self.name
            try:
                link.open()
                previous_error = None
                with self.lock:
                    self.connected = True
                partial = b""
                discard = False
                while not self.stop.is_set():
                    chunk = link.read_until(b"\n", size=256)
                    if not chunk:
                        continue
                    if discard:
                        discard = not chunk.endswith(b"\n")
                        continue
                    partial += chunk
                    if partial.endswith(b"\n"):
                        if len(partial) <= 256:
                            with self.lock:
                                self.log.feed(partial, time.monotonic())
                        partial = b""
                    elif len(partial) >= 256:
                        partial = b""
                        discard = True
            except (serial.SerialException, OSError) as error:
                if str(error) != previous_error:
                    print(f"Waiting for UNO on {self.name}: {error}", flush=True)
                    previous_error = str(error)
            finally:
                link.close()
                with self.lock:
                    self.connected = False
                    self.log.reset()
            self.stop.wait(1)
