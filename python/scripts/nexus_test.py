#!/usr/bin/env python3
"""Test the goto of a Nexus DSC with a ServoCat, without a PiFinder.

This program runs on a laptop with Python 3.8 or later (Windows, macOS or
Linux). It needs no other package. It sends the same LX200 commands to the
Nexus as a PiFinder with the INDI driver "LX200 Basic".

THE TELESCOPE MOVES. Stay beside it. Keep a hand on the power switch of the
ServoCat.

Before you start:
1. Connect the USB port of the Nexus to the PC port of the ServoCat.
2. On the Nexus, set Settings > Communications > USB to ServoCAT, 9600 baud.
3. Connect the laptop to the WiFi of the Nexus.
4. Close SkySafari and each other program that uses the Nexus.
5. On the Nexus, select an alignment method with two stars and without the
   altitude reference (Settings > Align > Alignment Method).
6. On the Nexus, select Find > From Planetarium.

What the program does, and what you do:

The program shows a menu. Type a number and press ENTER. Use this order:

1  Check the connection. The telescope does not move by itself. The program
   shows if the Nexus is aligned, and then the position for 10 seconds. Push
   the telescope by hand and look if the position changes.

2  Align the Nexus with two stars. Put a bright star in the centre of the
   eyepiece and type its name. The first star must be about 45 degrees above
   the horizon. Then select 2 again for the second star, at least 60 degrees
   to the side of the first one. The program shows if the Nexus is aligned
   after each star. A PiFinder sends the same commands, but it uses plate
   solves, so you do not have to find a star. If the Nexus is not aligned
   after two stars, align it in the usual way and tell us.

3  Goto. THE TELESCOPE MOVES. Type the name of a bright star that is well
   above the horizon. Start with a star near the telescope position. The
   program shows how far the telescope will move, and waits until you type GO.
   It then shows the distance to the star until the telescope stops. At the
   end, type where you see the star in the eyepiece, for example "centre" or
   "not visible".

3  Goto again, to test the stop. Press ENTER while the telescope moves. Look
   if it stops. If it does not stop, switch off the ServoCat.

2  One more star, after a goto: put it in the centre first. Then do a goto (3)
   to the same star again. Look if the star is now closer to the centre.

0  End. Send us the file nexus_test_log.txt.

To start, open a terminal in the folder of this file and type:

    python nexus_test.py

Only if your Nexus is on your home WiFi, and not on its own WiFi: add the IP
address that the Nexus has there. For example, for the address 192.168.1.50:

    python nexus_test.py --host 192.168.1.50

The program writes each command and each reply to nexus_test_log.txt. The file
doesn't store your GPS location.
"""

import argparse
import datetime
import math
import socket
import sys
import threading
import time
from typing import Callable, List, NamedTuple, Optional, TextIO, Tuple

REPLY_TIMEOUT_S = 3.0
POLL_S = 0.5
# The mount stands still when it moves less than STILL_DEG in STILL_S.
STILL_S = 6.0
STILL_DEG = 0.05
# A goto that did not start to move after this time does not start.
START_TIMEOUT_S = 15.0
GOTO_TIMEOUT_S = 300.0

# J2000, in degrees.
STARS = {
    "Aldebaran": (68.9802, 16.5093),
    "Alioth": (193.5073, 55.9598),
    "Alkaid": (206.8852, 49.3133),
    "Alpheratz": (2.0969, 29.0904),
    "Altair": (297.6958, 8.8683),
    "Arcturus": (213.9153, 19.1824),
    "Betelgeuse": (88.7929, 7.4071),
    "Capella": (79.1723, 45.9980),
    "Castor": (113.6494, 31.8883),
    "Deneb": (310.3580, 45.2803),
    "Denebola": (177.2649, 14.5721),
    "Dubhe": (165.9320, 61.7510),
    "Hamal": (31.7934, 23.4624),
    "Mirfak": (51.0807, 49.8612),
    "Pollux": (116.3290, 28.0262),
    "Procyon": (114.8255, 5.2250),
    "Regulus": (152.0930, 11.9672),
    "Rigel": (78.6345, -8.2016),
    "Sirius": (101.2872, -16.7161),
    "Spica": (201.2982, -11.1613),
    "Vega": (279.2347, 38.7837),
}


class Position(NamedTuple):
    ra: float  # degrees
    dec: float  # degrees


def distance_deg(a: Position, b: Position) -> float:
    dec_a, dec_b = math.radians(a.dec), math.radians(b.dec)
    half_ra = math.radians(b.ra - a.ra) / 2
    h = (
        math.sin((dec_b - dec_a) / 2) ** 2
        + math.cos(dec_a) * math.cos(dec_b) * math.sin(half_ra) ** 2
    )
    return math.degrees(2 * math.asin(min(1.0, math.sqrt(h))))


def precess(position: Position, year: float) -> Position:
    """J2000 to the equinox of ``year`` (IAU 1976), without nutation."""
    t = (year - 2000.0) / 100.0
    zeta = math.radians((2306.2181 * t + 0.30188 * t**2 + 0.017998 * t**3) / 3600)
    z = math.radians((2306.2181 * t + 1.09468 * t**2 + 0.018203 * t**3) / 3600)
    theta = math.radians((2004.3109 * t - 0.42665 * t**2 - 0.041833 * t**3) / 3600)
    ra, dec = math.radians(position.ra), math.radians(position.dec)
    a = math.cos(dec) * math.sin(ra + zeta)
    b = math.cos(theta) * math.cos(dec) * math.cos(ra + zeta)
    b -= math.sin(theta) * math.sin(dec)
    c = math.sin(theta) * math.cos(dec) * math.cos(ra + zeta)
    c += math.cos(theta) * math.sin(dec)
    new_ra = math.degrees(math.atan2(a, b) + z) % 360.0
    return Position(new_ra, math.degrees(math.asin(max(-1.0, min(1.0, c)))))


def sexagesimal(value: float) -> Tuple[int, int, int]:
    seconds = round(abs(value) * 3600)
    return seconds // 3600, seconds // 60 % 60, seconds % 60


def ra_text(ra: float) -> str:
    hours, minutes, seconds = sexagesimal(ra % 360.0 / 15.0)
    return f"{hours % 24:02d}:{minutes:02d}:{seconds:02d}"


def dec_text(dec: float) -> str:
    degrees, minutes, seconds = sexagesimal(dec)
    return f"{'-' if dec < 0 else '+'}{degrees:02d}*{minutes:02d}:{seconds:02d}"


def parse_sexagesimal(text: str) -> float:
    """The value of 05:35:17, 05:35.3, +20*01:10 or -08 12 06."""
    text = text.strip()
    clean = "".join(c if c.isdigit() or c == "." else " " for c in text)
    parts = [float(part) for part in clean.split()]
    if not 1 <= len(parts) <= 3:
        raise ValueError(f"not a coordinate: {text!r}")
    value = sum(part / 60**i for i, part in enumerate(parts))
    return -value if text.startswith("-") else value


class Log:
    """Text for the user goes to the screen and the file, the bytes of the
    connection only to the file."""

    def __init__(self, file: TextIO):
        self._file = file
        self._start = time.monotonic()

    def detail(self, text: str) -> None:
        self._file.write(f"{time.monotonic() - self._start:8.2f} {text}\n")
        self._file.flush()

    def say(self, text: str) -> None:
        print(text)
        self.detail(text)


class Nexus:
    """One connection to the Nexus, as the INDI driver has."""

    def __init__(self, host: str, port: int, log: Log):
        self._address = (host, port)
        self._socket = socket.create_connection(self._address, timeout=5)
        self._log = log

    def close(self) -> None:
        self._socket.close()

    def reconnect(self) -> None:
        """A PiFinder uses a new connection for each step of the alignment."""
        self.close()
        self._socket = socket.create_connection(self._address, timeout=5)
        self._log.detail("new connection")

    def _discard_old_input(self) -> None:
        self._socket.settimeout(0.01)
        try:
            while old := self._socket.recv(256):
                self._log.detail(f"   late reply {old!r}")
        except (socket.timeout, BlockingIOError):
            pass

    def send(self, command: str) -> None:
        self._discard_old_input()
        self._log.detail(f"-> {command}")
        self._socket.settimeout(REPLY_TIMEOUT_S)
        self._socket.sendall(command.encode("ascii"))

    def ask(self, command: str, size: Optional[int] = None) -> Optional[str]:
        """The reply up to '#', or ``size`` characters. None: no reply."""
        self.send(command)
        reply = b""
        end = time.monotonic() + REPLY_TIMEOUT_S
        while time.monotonic() < end:
            self._socket.settimeout(max(0.01, end - time.monotonic()))
            try:
                data = self._socket.recv(1)
            except socket.timeout:
                break
            if not data:
                raise ConnectionError("The Nexus closed the connection.")
            reply += data
            if data == b"#" or len(reply) == size:
                break
        self._log.detail(f"<- {reply!r}")
        return reply.decode("latin-1").rstrip("#") if reply else None

    def position(self) -> Optional[Position]:
        ra, dec = self.ask(":GR#"), self.ask(":GD#")
        if ra is None or dec is None:
            return None
        try:
            return Position(parse_sexagesimal(ra) * 15.0, parse_sexagesimal(dec))
        except ValueError as error:
            self._log.detail(str(error))
            return None

    def aligned(self) -> Optional[bool]:
        """The second letter of the reply is T when the Nexus is aligned."""
        reply = self.ask(":GW#")
        return None if reply is None or len(reply) < 2 else reply[1] == "T"

    def set_target(self, target: Position) -> bool:
        return (
            self.ask(f":Sr{ra_text(target.ra)}#", 1) == "1"
            and self.ask(f":Sd{dec_text(target.dec)}#", 1) == "1"
        )

    def goto(self, target: Position) -> Optional[str]:
        """None when the goto starts, else the reason."""
        if not self.set_target(target):
            return "The Nexus refused the coordinates."
        reply = self.ask(":MS#", 1)
        if reply == "0":
            return None
        return f"The Nexus refused the goto, reply {reply!r}."

    def sync(self, target: Position) -> Optional[str]:
        """The reply of the Nexus. None: it refused the sync or did not reply."""
        return self.ask(":CM#") if self.set_target(target) else None

    def stop(self) -> None:
        self.send(":Q#")


def show_position(log: Log, nexus: Nexus, seconds: float = 0.0) -> None:
    """Show the position, for ``seconds``."""
    end = time.monotonic() + seconds
    while True:
        position = nexus.position()
        if position is None:
            log.say("  No position from the Nexus.")
        else:
            log.say(f"  RA {ra_text(position.ra)}  Dec {dec_text(position.dec)}")
        if time.monotonic() >= end:
            return
        time.sleep(1.0)


def watch_move(
    nexus: Nexus, log: Log, target: Position, stop_asked: Callable[[], bool]
) -> None:
    """Show the position until the mount stands still. Send a stop when
    ``stop_asked``."""
    started = time.monotonic()
    first = nexus.position()
    track: List[Tuple[float, Position]] = []
    moved = False
    stop_from: Optional[Position] = None
    while time.monotonic() - started < GOTO_TIMEOUT_S:
        if stop_asked() and stop_from is None:
            nexus.stop()
            stop_from = nexus.position()
            log.say("  STOP sent. Does the telescope stop? If not, switch it off.")
        time.sleep(POLL_S)
        now, position = time.monotonic(), nexus.position()
        if position is None:
            log.say("  No position from the Nexus.")
            continue
        first = first or position
        moved = moved or distance_deg(first, position) > STILL_DEG
        track.append((now, position))
        log.say(
            f"  {now - started:5.1f} s  {distance_deg(position, target):7.2f}° to go"
        )
        old = [p for at, p in track if at <= now - STILL_S]
        still = bool(old) and all(
            distance_deg(p, position) < STILL_DEG
            for at, p in track
            if at >= now - STILL_S
        )
        if still and (moved or now - started > START_TIMEOUT_S):
            break
    else:
        nexus.stop()
        log.say("RESULT: the mount still moved after 5 minutes. STOP sent.")
        return
    if not moved:
        log.say("RESULT: the telescope did not move.")
    elif stop_from is not None:
        extra = distance_deg(stop_from, position)
        log.say(f"RESULT: stopped. It moved {extra:.2f}° after the stop command.")
    else:
        error = distance_deg(position, target) * 60
        log.say(f"RESULT: the goto ended {error:.1f}' from the target.")


def ask_user(log: Log, question: str) -> str:
    answer = input(question).strip()
    log.detail(f"USER {question.strip()} {answer}")
    return answer


def choose_target(log: Log, j2000: bool) -> Optional[Position]:
    log.say("Stars: " + ", ".join(STARS))
    name = ask_user(log, "Star name, or RA Dec (05:35:17 -05:23:28, J2000): ")
    try:
        if name.capitalize() in STARS:
            target = Position(*STARS[name.capitalize()])
        else:
            ra, dec = name.split()
            target = Position(parse_sexagesimal(ra) * 15.0, parse_sexagesimal(dec))
            if not (0 <= target.ra < 360 and -90 <= target.dec <= 90):
                raise ValueError
    except ValueError:
        log.say("Not a star of the list, and not an RA and a Dec.")
        return None
    if not j2000:
        today = datetime.datetime.now(datetime.timezone.utc)
        target = precess(target, today.year + today.timetuple().tm_yday / 365.25)
    return target


def check(nexus: Nexus, log: Log, j2000: bool) -> None:
    for command in (":GVP#", ":GVN#", ":P#"):
        log.say(f"  {command} {nexus.ask(command)!r}")
    aligned = nexus.aligned()
    texts = {True: "yes", False: "no", None: "no reply"}
    log.say(f"  Aligned: {texts[aligned]}")
    log.say("  Push the telescope now. The position must change.")
    show_position(log, nexus, 10.0)


def goto(nexus: Nexus, log: Log, j2000: bool) -> None:
    if nexus.aligned() is False:
        log.say("The Nexus is not aligned. Align it first (menu 2).")
        return
    target = choose_target(log, j2000)
    position = nexus.position()
    if target is None or position is None:
        return
    log.say(f"The telescope will move {distance_deg(position, target):.1f}°.")
    log.say("The target must be well above the horizon, and the way must be free.")
    if ask_user(log, "Type GO to move the telescope: ") != "GO":
        log.say("No goto.")
        return
    reason = nexus.goto(target)
    if reason:
        log.say(f"RESULT: {reason}")
        return
    log.say("Press ENTER to STOP the telescope.")
    stop = threading.Event()
    ended = threading.Event()

    def wait_for_enter() -> None:
        try:
            input()
        except EOFError:
            return
        if not ended.is_set():
            stop.set()

    reader = threading.Thread(target=wait_for_enter, daemon=True)
    reader.start()
    try:
        watch_move(nexus, log, target, stop.is_set)
    except BaseException:
        nexus.stop()
        raise
    finally:
        ended.set()
    if reader.is_alive():
        print("Press ENTER to continue.")
        reader.join()
    ask_user(log, "Where is the star in the eyepiece? ")


def sync(nexus: Nexus, log: Log, j2000: bool) -> None:
    log.say("Put a star of the list in the centre of the eyepiece.")
    target = choose_target(log, j2000)
    if target is None or ask_user(log, "Is it in the centre? (y/n) ").lower() != "y":
        log.say("No sync.")
        return
    before = nexus.aligned()
    reply = nexus.sync(target)
    nexus.reconnect()
    time.sleep(1.0)
    after, position = nexus.aligned(), nexus.position()
    log.say(f"RESULT: reply {reply!r}, aligned before: {before}, after: {after}")
    if position is not None:
        error = distance_deg(position, target) * 60
        log.say(f"RESULT: the Nexus is {error:.1f}' from the star after the sync.")
    if after:
        log.say("The Nexus is aligned. You can start a goto (menu 3).")
    elif after is False:
        log.say("The Nexus is not aligned yet. Select 2 again, with a star at least")
        log.say("60 degrees to the side of this one.")


ACTIONS = {"1": check, "2": sync, "3": goto}


def main(arguments: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Test a Nexus DSC with a ServoCat.")
    parser.add_argument(
        "--host",
        default="10.0.0.1",
        help="IP address of the Nexus, only when it is on your home WiFi",
    )
    parser.add_argument("--port", type=int, default=4060)
    parser.add_argument(
        "--j2000", action="store_true", help="the Nexus uses J2000, not JNow"
    )
    parser.add_argument("--log", default="nexus_test_log.txt")
    options = parser.parse_args(arguments)
    with open(options.log, "a", encoding="utf-8") as file:
        log = Log(file)
        log.detail(
            f"=== {datetime.datetime.now(datetime.timezone.utc):%Y-%m-%d %H:%M} UTC {options}"
        )
        log.say("THE TELESCOPE MOVES. Keep a hand on the power switch.")
        try:
            nexus = Nexus(options.host, options.port, log)
        except OSError as error:
            log.say(f"No connection to {options.host}:{options.port}: {error}")
            log.say("Is the laptop on the WiFi of the Nexus?")
            return 1
        try:
            while True:
                print("\n1 Check the connection (no movement)")
                print("2 Align: sync on a star in the centre (do this for two stars)")
                print("3 Goto, with a stop key")
                print("0 End")
                choice = ask_user(log, "> ")
                if choice == "0":
                    break
                if choice in ACTIONS:
                    ACTIONS[choice](nexus, log, options.j2000)
        except (EOFError, KeyboardInterrupt):
            print()
        except OSError as error:
            log.say(f"The connection stopped: {error}")
            return 1
        finally:
            nexus.close()
        print(f"Please send the file {options.log}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
