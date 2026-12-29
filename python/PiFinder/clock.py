"""
The time of day of a time.monotonic() value.

PiFinder measures with time.monotonic(): timers, ages, and the times of camera
frames, plate solves and IMU samples. The system clock jumps when it gets the
time from the network or the GPS. time.monotonic() does not, and on Linux it is
the same clock in all processes.

A time that leaves the PiFinder processes (the telemetry, the web API, a time of
day on a page) is unix time. Convert it here, at the last moment.
"""

import time

# The offset between the clocks stays the same up to this change, so that one
# monotonic time always gives the same unix time while the clock does not jump.
_OFFSET_TOLERANCE_S = 0.01

_offset = float("-inf")


def unix_time_not_for_timers() -> float:
    """The unix time now, for a value that leaves the PiFinder processes: a
    record, a file name, or a comparison with the time of a file.

    This is the only time.time() in PiFinder (tests/test_clock_use.py). It
    jumps, so never subtract it from another time to get an age. Use
    time.monotonic() for that."""
    return time.time()


def unix_time(mono: float) -> float:
    """The unix time at which time.monotonic() was ``mono``."""
    global _offset
    offset = unix_time_not_for_timers() - time.monotonic()
    if abs(offset - _offset) > _OFFSET_TOLERANCE_S:
        _offset = offset
    return mono + _offset


def optional_unix_time(mono: float | None) -> float | None:
    """unix_time(), or the value itself when it is None or 0 (no time yet)."""
    return unix_time(mono) if mono else mono
