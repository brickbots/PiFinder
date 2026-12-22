"""The GPS queue: the location fix, the time, the satellites and the
liveness of the GPS process."""

import datetime
import logging
import queue
import time
from typing import Any, Dict, List

from PiFinder import timez
from PiFinder.calc_utils import sf_utils

logger = logging.getLogger("main")

# Location sources that a GPS fix never replaces: a location from the web
# page, from the config or entered by hand. "replay" is protected too: a
# telemetry replay owns the location until it ends and restores the
# original.
PROTECTED_SOURCES = ("WEB", "MANUAL", "replay")
PROTECTED_SOURCE_PREFIX = "CONFIG:"

# Seconds between two pushes of the satellites, and of the comms.
DISPLAY_PUSH_SECONDS = 1.0


def drain_gps_queue(gps_queue: Any, pending: dict) -> list:
    """Take every message from gps_queue into `pending`, one per kind, and
    return the resets ("reset", "reset_datetime") in their order.

    "fix": the fix with the smallest error. One by one, the main loop applied
    only a fix with a smaller error than the one before, so the result was
    the best fix. "time": the newest time; force if any of them was
    time_force. "satellites", "comms": the newest. A reset drops an older
    pending fix, a reset_datetime an older pending time; the caller does the
    resets before it applies what is pending.
    """
    resets = []
    try:
        while True:
            gps_msg, gps_content = gps_queue.get(block=False)
            if gps_msg == "reset":
                pending.pop("fix", None)
                resets.append(gps_msg)
            elif gps_msg == "reset_datetime":
                pending.pop("time", None)
                resets.append(gps_msg)
            elif gps_msg in ("time", "time_force"):
                force = gps_msg == "time_force" or (
                    "time" in pending and pending["time"][1]
                )
                pending["time"] = (gps_content, force)
            elif gps_msg == "fix":
                held = pending.get("fix")
                if held is None or float(gps_content.get("error_in_m", 0) or 0) < float(
                    held.get("error_in_m", 0) or 0
                ):
                    pending["fix"] = gps_content
            elif gps_msg in ("satellites", "comms"):
                pending[gps_msg] = gps_content
    except queue.Empty:
        pass
    return resets


def fix_may_replace(location: Any, fix: Dict[str, Any]) -> bool:
    """True when the GPS `fix` may replace `location`.

    The location must not come from the web page, the config, a manual
    entry or a telemetry replay. The fix must have a smaller error, unless
    the location has an error of 0. The fix needs "error_in_m" only for
    that last test.
    """
    source = location.source
    return (
        source not in PROTECTED_SOURCES
        and not source.startswith(PROTECTED_SOURCE_PREFIX)
        and (
            location.error_in_m == 0
            or float(fix["error_in_m"])
            < float(location.error_in_m)  # Only if new error is smaller
        )
    )


def apply_test_mode_gps(shared_state: Any, location: Any, console: Any) -> None:
    """
    Fake GPS fix + datetime used while test mode is active.
    Called on toggle-ON and at startup when test_mode was persisted,
    so a reboot in test mode comes back fully in test mode.
    """
    dt = timez.utc(2025, 6, 28, 11, 0, 0)
    shared_state.set_datetime(dt)
    location.lat = 41.13
    location.lon = -120.97
    location.altitude = 1315
    location.source = "test"
    location.error_in_m = 5
    location.lock = True
    location.lock_type = 3
    location.last_gps_lock = timez.local_now().time().isoformat()[:8]
    console.write(f"GPS: Location {location.lat} {location.lon} {location.altitude}")
    shared_state.set_location(location)
    sf_utils.set_location(
        location.lat,
        location.lon,
        location.altitude,
    )


class GpsHandler:
    """Takes every message from the GPS queue each pass.

    The GPS process sends many messages a second, and each one applied is
    a round trip to the shared state: on a CM4 that was about a seventh of
    the UI thread's time. So drain the queue first and keep the newest
    message of each kind; reset and reset_datetime still act in their
    place. The fix and the time go on at once; satellites and comms are
    display values and go on at most once a second.

    `location` is the location object of the main loop. This handler owns
    it: a fix with a position replaces it with the location of the shared
    state, and the test mode command of UiCommands reads it here.
    """

    def __init__(
        self, gps_queue: Any, shared_state: Any, console: Any, location: Any
    ) -> None:
        self.gps_queue = gps_queue
        self.shared_state = shared_state
        self.console = console
        self.location = location
        # The first GPS time goes to the log.
        self.log_time = True
        # GPS messages waiting to go to the shared state, and when
        # satellites and comms last went there.
        self.pending: dict = {}
        self.last_push = {"satellites": 0.0, "comms": 0.0}

    def tick(self) -> None:
        resets: List[str] = drain_gps_queue(self.gps_queue, self.pending)
        for gps_reset in resets:
            if gps_reset == "reset":
                self.location.reset()
                self.shared_state.set_location(self.location)
            else:
                self.shared_state.reset_datetime()
        if "fix" in self.pending:
            self.apply_fix(self.pending.pop("fix"))
        if "time" in self.pending:
            self.apply_time(*self.pending.pop("time"))
        gps_now = time.monotonic()
        if (
            "satellites" in self.pending
            and gps_now - self.last_push["satellites"] >= DISPLAY_PUSH_SECONDS
        ):
            self.last_push["satellites"] = gps_now
            self.shared_state.set_sats(self.pending.pop("satellites"))
        if (
            "comms" in self.pending
            and gps_now - self.last_push["comms"] >= DISPLAY_PUSH_SECONDS
        ):
            self.last_push["comms"] = gps_now
            # The GPS process has no shared_state, so liveness
            # reaches the STATUS screen only by way of this
            # queue. Stamp arrival here rather than at the
            # sending end: the row renders in this process, so
            # this is the only clock it can safely subtract.
            self.shared_state.set_gps_comms((self.pending.pop("comms"), gps_now))

    def apply_fix(self, gps_content: Dict[str, Any]) -> None:
        """Update the location from a fix, and with a lock send it to the
        shared state and to skyfield.

        A fix without a lock changes only the own location. The next fix
        with a position replaces the own location with the location of the
        shared state, so a fix without a lock has no lasting effect.
        """
        # A fix at (0, 0) has no position: a u-blox receiver sends it before
        # its first fix. Such a fix keeps the own location.
        if gps_content["lat"] != 0 or gps_content["lon"] != 0:
            self.location = self.shared_state.location()
        location = self.location

        # Only update GPS fixes, as soon as it's loaded or comes from the WEB
        # it's untouchable (PROTECTED_SOURCES).
        if not fix_may_replace(location, gps_content):
            return
        logger.debug(
            f"Updating GPS location: new content: {gps_content}, old content: {location}"
        )
        location.lat = gps_content["lat"]
        location.lon = gps_content["lon"]
        location.altitude = gps_content["altitude"]
        location.source = gps_content["source"]
        if "error_in_m" in gps_content:
            location.error_in_m = gps_content["error_in_m"]
        if "lock" in gps_content:
            location.lock = gps_content["lock"]
        if "lock_type" in gps_content:
            location.lock_type = gps_content["lock_type"]

        # Update last_gps_lock timestamp when lock is set
        if "lock" in gps_content and gps_content["lock"]:
            dt = self.shared_state.datetime()
            if dt is None:
                location.last_gps_lock = "--"
            else:
                location.last_gps_lock = dt.time().isoformat()[:8]
            self.console.write(
                f"GPS: Location {location.lat} {location.lon} {location.altitude} {location.error_in_m}"
            )
            self.shared_state.set_location(location)
            sf_utils.set_location(
                location.lat,
                location.lon,
                location.altitude,
            )

    def apply_time(self, gps_content: Any, gps_force: bool) -> None:
        """Send the GPS time to the shared state. The first one goes to the
        log."""
        if isinstance(gps_content, datetime.datetime):
            gps_dt = gps_content
        else:
            gps_dt = gps_content["time"]
        self.shared_state.set_datetime(gps_dt, force=gps_force)
        if self.log_time:
            logger.info("GPS Time (logged only once): %s", gps_dt)
            self.log_time = False
