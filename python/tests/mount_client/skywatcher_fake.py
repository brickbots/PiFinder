"""A SkyWatcher alt-az mount on a UDP port, for the driver
indi_skywatcherAltAzMount. It has the commands of the motor controller that the
driver uses, and two motors without a ramp."""

import socket
import threading
import time

STEPS_PER_REV = 0x1FA400
TIMER_FREQ = 1_000_000
HIGH_SPEED_RATIO = 16
ZERO = 0x800000
GOTO_DEG_PER_S = 5.0
# The version and, as the last byte, the mount type AZ-GTi.
VERSION = "0325A5"


def _encode(value: int) -> str:
    """24 bits as six hexadecimal digits, the lowest byte first."""
    return (value & 0xFFFFFF).to_bytes(3, "little").hex().upper()


def _decode(text: str) -> int:
    return int.from_bytes(bytes.fromhex(text), "little")


class Axis:
    def __init__(self) -> None:
        self.position = float(ZERO)
        self.initialized = False
        self.running = False
        self.func, self.direction = "1", 1
        self.period = TIMER_FREQ
        self.target = float(ZERO)
        self.updated_at = time.monotonic()
        # The motor does not turn past this position, in steps.
        self.end = float("inf")
        # The motor stops here during a goto and reports that it runs.
        self.stuck_at = float("inf")

    def move(self) -> None:
        """Move the axis to its position at this time."""
        now = time.monotonic()
        seconds, self.updated_at = now - self.updated_at, now
        if not self.running:
            return
        if self.func in "02":
            step = GOTO_DEG_PER_S * STEPS_PER_REV / 360.0 * seconds
            if abs(self.target - self.position) <= min(step, self._free()):
                self.position, self.running = self.target, False
                return
        else:
            step = TIMER_FREQ / self.period * seconds
            if self.func == "3":
                step *= HIGH_SPEED_RATIO
        self.position += self.direction * step
        if self.position >= self.stuck_at:
            self.position = self.stuck_at
        elif self.position >= self.end:
            self.position, self.running = self.end, False

    def _free(self) -> float:
        """The steps up to the place where the motor stops."""
        if self.direction < 0:
            return float("inf")
        return min(self.end, self.stuck_at) - self.position

    def reply(self, command: str, data: str) -> str:
        self.move()
        if command == "j":
            return _encode(round(self.position))
        if command == "f":
            slew = self.func in "13"
            mode = slew + 2 * (self.direction < 0) + 4 * (self.func in "03")
            return f"{mode:X}{self.running:d}{self.initialized:d}"
        if command == "F":
            self.initialized = True
        elif command == "E":
            self.position = float(_decode(data))
        elif command == "G":
            self.func, self.direction = data[0], -1 if data[1] == "1" else 1
        elif command == "H":
            self.target = self.position + self.direction * _decode(data)
        elif command == "I":
            self.period = max(1, _decode(data))
        elif command == "J":
            self.running = True
        elif command in "KL":
            self.running = False
        return {
            "a": _encode(STEPS_PER_REV),
            "b": _encode(TIMER_FREQ),
            "e": VERSION,
            "g": f"{HIGH_SPEED_RATIO:02X}",
            "q": _encode(0),
            "s": _encode(STEPS_PER_REV // 180),
        }.get(command, "")


class FakeSkyWatcher:
    """The mount. ``position`` gives its azimuth and altitude in degrees from
    the place at power on."""

    def __init__(self) -> None:
        self.axes = {"1": Axis(), "2": Axis()}
        self._lock = threading.Lock()
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._socket.bind(("127.0.0.1", 0))
        self._socket.settimeout(0.2)
        self.address = f"127.0.0.1:{self._socket.getsockname()[1]}"
        self._closed = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while not self._closed.is_set():
            try:
                data, sender = self._socket.recvfrom(64)
            except TimeoutError:
                continue
            text = data.decode("ascii", "replace").strip("\r")
            # The driver sends one ":" to find a DC motor controller, which
            # sends it back. This mount does not.
            if len(text) < 3:
                continue
            with self._lock:
                reply = self.axes[text[2]].reply(text[1], text[3:])
            self._socket.sendto(f"={reply}\r".encode(), sender)

    def block(self, axis: str, deg: float, stuck: bool = False) -> None:
        """Stop an axis at this angle. ``stuck``: it still reports that it
        runs."""
        place = ZERO + deg * STEPS_PER_REV / 360.0
        with self._lock:
            if stuck:
                self.axes[axis].stuck_at = place
            else:
                self.axes[axis].end = place

    def position(self) -> tuple[float, float]:
        with self._lock:
            for axis in self.axes.values():
                axis.move()
            return tuple(
                (axis.position - ZERO) * 360.0 / STEPS_PER_REV
                for axis in self.axes.values()
            )

    def close(self) -> None:
        self._closed.set()
        self._thread.join()
        self._socket.close()
