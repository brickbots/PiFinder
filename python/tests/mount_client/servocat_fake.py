"""A ServoCat with an aligned DSC, for the driver indi_servocat_telescope. It
is on a serial port (a pty) or on a TCP port. The replies are the ones of the
simulator in the ASCOM driver of George Hilios,
https://github.com/ghilios/ASCOM.ghilios.ServoCAT. The sky does not turn."""

import os
import pty
import socket
import threading
import time
import tty

TRACK, USER, GOTO, PARK, ALIGN = 1, 2, 4, 8, 16
STOP_GOTO = b"G99.99999 +99.9999"
SLEW_DEG_S = 60.0
# Degrees per second of the rates 0 to 4 of a held arrow.
RATES = (0.0, 0.01, 0.05, 0.5, 3.0)
# The length of each command, from its first character. The others have one.
LENGTHS = {ord("G"): 19, ord("M"): 4, ord("R"): 2}


def xor(data: bytes) -> int:
    result = 0
    for byte in data:
        result ^= byte
    return result


class FakeServoCat:
    """ra and dec are the position in degrees, J2000. firmware: None for a
    version before 6.1, which does not reply to the version command."""

    def __init__(self, tcp: bool = False, firmware: str | None = "70.A"):
        self.firmware = firmware
        self.ra, self.dec = 75.0, 20.0
        self.dsc = True
        self.tracking = True
        self.parked = False
        self.target: tuple[float, float] | None = None
        self.rates = {"NS": 0.0, "WE": 0.0}
        self.commands: list[bytes] = []
        self.status_times: list[float] = []
        # The number of the next replies to send with a wrong checksum.
        self.bad_replies = 0
        self._moved_at = time.monotonic()
        self._server: socket.socket | None = None
        self._fds: list[int] = []
        self.address = self.port = ""
        if tcp:
            self._server = socket.create_server(("127.0.0.1", 0))
            self.address = f"127.0.0.1:{self._server.getsockname()[1]}"
            threading.Thread(target=self._accept, daemon=True).start()
        else:
            # The open slave keeps the pty when the driver closes it.
            self._fds = list(pty.openpty())
            tty.setraw(self._fds[1])
            self.port = os.ttyname(self._fds[1])
            threading.Thread(
                target=self._talk, args=(self._fds[0],), daemon=True
            ).start()

    def close(self) -> None:
        if self._server is not None:
            self._server.close()
        for fd in self._fds:
            os.close(fd)

    def _accept(self) -> None:
        assert self._server is not None
        while True:
            try:
                connection, _address = self._server.accept()
            except OSError:
                return
            with connection:
                self._talk(connection.fileno())

    def _talk(self, fd: int) -> None:
        data = b""
        while True:
            try:
                received = os.read(fd, 64)
                if not received:
                    return
                data += received
                while data and len(data) >= LENGTHS.get(data[0], 1):
                    length = LENGTHS.get(data[0], 1)
                    command, data = data[:length], data[length:]
                    os.write(fd, self._reply(command))
            except OSError:
                return

    def _move(self) -> None:
        now = time.monotonic()
        seconds, self._moved_at = now - self._moved_at, now
        self.dec += self.rates["NS"] * seconds
        self.ra = (self.ra - self.rates["WE"] * seconds) % 360.0
        if self.target is None:
            return
        step = SLEW_DEG_S * seconds
        d_ra = (self.target[0] - self.ra + 180.0) % 360.0 - 180.0
        d_dec = self.target[1] - self.dec
        self.ra = (self.ra + max(-step, min(step, d_ra))) % 360.0
        self.dec += max(-step, min(step, d_dec))
        if max(abs(d_ra), abs(d_dec)) <= step:
            self.ra, self.dec = self.target
            self.target = None

    def _status(self) -> bytes:
        if not self.dsc:
            time.sleep(2.2)
            body = b" 00.00000 +00.0000\x00"
            return body + bytes([xor(body[1:])])
        motion = ALIGN
        motion |= TRACK if self.tracking else 0
        motion |= USER if any(self.rates.values()) else 0
        motion |= GOTO if self.target is not None else 0
        motion |= PARK if self.parked else 0
        text = f" {self.ra / 15.0 % 24:08.5f} {self.dec:+08.4f}"
        body = text.encode() + bytes([motion])
        check = xor(body[1:])
        if self.bad_replies:
            self.bad_replies -= 1
            check ^= 0xFF
        return body + bytes([check])

    def _reply(self, command: bytes) -> bytes:
        self._move()
        if command == b"\x0e":
            self.status_times.append(time.monotonic())
            return self._status()
        self.commands.append(command)
        if command == b"v":
            return f"{self.firmware}\0".encode() if self.firmware else b""
        if command[:1] in b"GM" and xor(command[1:-1]) != command[-1]:
            return b"X"
        if command[:-1] == STOP_GOTO:
            self.target = None
            return b"X"
        if command[:1] == b"G":
            self.target = (float(command[1:9]) * 15.0, float(command[10:18]))
            return b"G"
        if command[:1] == b"M":
            axis, sign = {
                "N": ("NS", 1),
                "S": ("NS", -1),
                "W": ("WE", 1),
                "E": ("WE", -1),
            }[chr(command[1])]
            self.rates[axis] = sign * RATES[command[2] - ord("0")]
            return b"M"
        if command in (b"RI", b"RF"):
            self.tracking = command == b"RI"
            return command[1:]
        if command in (b"P", b"p"):
            self.parked = command == b"P"
            self.tracking = False
            return command
        return b""
