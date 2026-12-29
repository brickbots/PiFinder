"""
The last events of the mount control, for the telemetry.

The mount process adds an event for each goto, sync, model point, fault and so
on. It writes the last events to the shared state as one list, and
MountStatus.event_count tells how many there were. The telemetry recorder then
reads the list only after a new event (:mod:`PiFinder.telemetry`).

An event has no altitude, azimuth or site: with the time they give the position
of the observer. All positions are RA and Dec of date, in degrees.
"""

from collections import deque
from typing import Any, Optional

from PiFinder.clock import unix_time_not_for_timers

# The events that the shared state keeps. A recording starts with them, so it
# also has the syncs from before its start.
KEEP = 64


def _compact(value: Any) -> Any:
    return round(value, 5) if isinstance(value, float) else value


class MountEvents:
    """The last events. Each one is a dict with its number ``n`` (from 1), the
    unix time ``t``, the kind ``k`` and the values that are known."""

    def __init__(self, shared_state: Any) -> None:
        self._shared_state = shared_state
        self._last: deque[dict] = deque(maxlen=KEEP)
        self._last_command = ""
        self.count = 0

    def add(self, kind: str, **values: Any) -> None:
        self.count += 1
        event = {"n": self.count, "t": round(unix_time_not_for_timers(), 3), "k": kind}
        event.update((k, _compact(v)) for k, v in values.items() if v is not None)
        self._last.append(event)
        self._shared_state.set_mount_events(list(self._last))

    def add_command(self, name: str) -> None:
        """A command for the mount. A held arrow sends the same command again
        and again, which gives one event."""
        repeated = name == self._last_command == "motion_start"
        self._last_command = name
        if not repeated:
            self.add("command", name=name)


def new_events(events: Optional[list], after: int) -> list[dict]:
    """The events with a number above ``after``."""
    return [event for event in events or () if event["n"] > after]
