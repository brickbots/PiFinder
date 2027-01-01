"""A fake mount with the basic LX200 commands on TCP, for the LX200 Basic driver."""

import math
import socket
import threading
import time

from PiFinder.mount_client.target_follow import wrap_degrees

RATE_DEG_S = 60.0
# A goto that is longer than this stops beside its target.
LONG_GOTO_DEG = 5.0


def _sexagesimal(value: float) -> tuple[int, int, int]:
    seconds = round(abs(value) * 3600)
    return seconds // 3600, seconds // 60 % 60, seconds % 60


def _parse(text: str) -> float:
    parts = [float(part) for part in text.strip().replace("*", ":").split(":")]
    value = sum(abs(part) / 60**i for i, part in enumerate(parts))
    return -value if text.strip().startswith("-") else value


class FakeLx200:
    """A long goto stops ``stop_error_deg`` north of its target, a short one
    stops on it."""

    def __init__(self, stop_error_deg: float = 0.0):
        self.stop_error_deg = stop_error_deg
        self.ra_deg, self.dec_deg = 75.0, 20.0
        self.gotos = 0
        self.stops = 0
        self._object = (0.0, 0.0)
        self._goal: tuple[float, float] | None = None
        self._read_at = time.monotonic()
        self._server = socket.create_server(("127.0.0.1", 0))
        self.address = f"127.0.0.1:{self._server.getsockname()[1]}"
        threading.Thread(target=self._serve, daemon=True).start()

    def close(self) -> None:
        self._server.close()

    def moving(self) -> bool:
        return self._goal is not None and (self.ra_deg, self.dec_deg) != self._goal

    def _serve(self) -> None:
        while True:
            try:
                connection, _peer = self._server.accept()
            except OSError:
                return
            data = b""
            with connection:
                while chunk := connection.recv(100):
                    data += chunk
                    while b"#" in data:
                        command, _hash, data = data.partition(b"#")
                        reply = self._reply(command.decode().lstrip(":"))
                        connection.sendall(reply.encode())

    def _move(self) -> None:
        now = time.monotonic()
        step = RATE_DEG_S * (now - self._read_at)
        self._read_at = now
        if self._goal is not None:
            ra, dec = self._goal
            # The short way, also through 0h. It ends exactly on the goal.
            way = wrap_degrees(ra - self.ra_deg)
            self.ra_deg = (
                ra
                if abs(way) <= step
                else (self.ra_deg + math.copysign(step, way)) % 360.0
            )
            self.dec_deg += max(-step, min(step, dec - self.dec_deg))

    def _reply(self, command: str) -> str:
        self._move()
        if command == "GR":
            hours, minutes, seconds = _sexagesimal(self.ra_deg / 15.0 % 24.0)
            return f"{hours % 24:02d}:{minutes:02d}:{seconds:02d}#"
        if command == "GD":
            sign = "-" if self.dec_deg < 0 else "+"
            degrees, minutes, seconds = _sexagesimal(self.dec_deg)
            return f"{sign}{degrees:02d}*{minutes:02d}:{seconds:02d}#"
        if command.startswith("Sr"):
            self._object = (_parse(command[2:]) * 15.0, self._object[1])
            return "1"
        if command.startswith("Sd"):
            self._object = (self._object[0], _parse(command[2:]))
            return "1"
        if command == "MS":
            self.gotos += 1
            ra, dec = self._object
            distance = max(abs(wrap_degrees(ra - self.ra_deg)), abs(dec - self.dec_deg))
            error = self.stop_error_deg if distance > LONG_GOTO_DEG else 0.0
            self._goal = (ra, dec + error)
            return "0"
        if command.startswith("CM"):
            self.ra_deg, self.dec_deg = self._object
            self._goal = None
            return "ok#"
        if command.startswith("Q"):
            self.stops += 1
            self._goal = None
        return ""


class FakeNexus(FakeLx200):
    """A Nexus DSC: aligned after ``syncs_to_align`` syncs. None: it does not
    tell if it is aligned. It serves one client at a time."""

    def __init__(self, syncs_to_align: int | None = 2, **kwargs):
        self.syncs_to_align = syncs_to_align
        self.syncs: list[tuple[float, float]] = []
        super().__init__(**kwargs)

    def _reply(self, command: str) -> str:
        if command == "GW":
            if self.syncs_to_align is None:
                return "#"
            return "AT2#" if len(self.syncs) >= self.syncs_to_align else "AN0#"
        if command == "CM":
            self.syncs.append(self._object)
        return super()._reply(command)
