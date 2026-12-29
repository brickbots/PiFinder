"""No timer uses the system clock.

The system clock jumps when it gets the time from the network or the GPS. A
timer, an age or a timeout then has a wrong value, so all of them use
time.monotonic(). This test finds each use of time.time() and permits only the
ones below."""

import ast
from collections import Counter
from pathlib import Path

import pytest

import PiFinder
from PiFinder import clock

SOURCE = Path(PiFinder.__file__).parent

# file: (number of uses, why the use needs the time of day)
ALLOWED = {
    "clock.py": (1, "converts a monotonic time to unix time"),
    "mount_client/events.py": (1, "unix time of an event in the telemetry"),
    "panel_photometry.py": (1, "unix time in a measurement record"),
    "sqm/noise_floor.py": (2, "unix time in the calibration records"),
    "telemetry.py": (5, "unix time of the telemetry records"),
    "ui/callbacks.py": (1, "number for the name of a custom object, no timer"),
    "ui/polar_align.py": (1, "identification number of a rotation, no timer"),
    "ui/sqm_sweep.py": (1, "compared with the time of a directory on the disk"),
    "ui_log.py": (1, "unix time of an event in the telemetry"),
    "upgrade_report.py": (1, "file name that sorts by time"),
}

WALL = ("time", "time_ns")


def wall_clock_uses(source: str) -> list[int]:
    """The lines that use time.time() or time.time_ns(), with a call or as a
    value, also through another name of the module or of the function."""
    tree = ast.parse(source)
    modules, lines = set(), []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules |= {a.asname or a.name for a in node.names if a.name == "time"}
        elif isinstance(node, ast.ImportFrom) and node.module == "time":
            lines += [node.lineno for a in node.names if a.name in WALL]
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and node.attr in WALL
            and isinstance(node.value, ast.Name)
            and node.value.id in modules
        ):
            lines.append(node.lineno)
    return sorted(lines)


@pytest.mark.unit
def test_timers_use_the_monotonic_clock():
    found = {}
    for path in sorted(SOURCE.rglob("*.py")):
        lines = wall_clock_uses(path.read_text(encoding="utf-8"))
        if lines:
            found[path.relative_to(SOURCE).as_posix()] = lines
    wrong = {
        name: lines
        for name, lines in found.items()
        if len(lines) != ALLOWED.get(name, (0, ""))[0]
    }
    assert not wrong, (
        f"time.time() at {wrong}: use time.monotonic() for a timer or an age. "
        "Use PiFinder.clock.unix_time() for a time of day. Only a use that has "
        "a good reason goes into ALLOWED."
    )
    assert not ALLOWED.keys() - found.keys(), "ALLOWED has a file without a use"


@pytest.mark.unit
@pytest.mark.parametrize(
    "source, uses",
    [
        ("import time\nx = time.time()", 1),
        ("import time as _t\nx = _t.time()", 1),
        ("import time\ndef f(clock=time.time): pass", 1),
        ("from time import sleep, time\nx = time()", 1),
        ("import time\nx = time.time_ns()", 1),
        ("import time\nx = time.monotonic()", 0),
        ("x = when.time()", 0),
    ],
)
def test_the_check_finds_each_form(source, uses):
    assert len(wall_clock_uses(source)) == uses


@pytest.mark.unit
def test_unix_time_follows_a_clock_change(monkeypatch):
    now = Counter(time=1000, monotonic=50)
    monkeypatch.setattr(clock.time, "time", lambda: now["time"])
    monkeypatch.setattr(clock.time, "monotonic", lambda: now["monotonic"])
    assert clock.unix_time(40.0) == 990.0
    now.update(time=3600)
    assert clock.unix_time(40.0) == 4590.0
    now.update(time=0.001)
    # The same time gives the same value while the clock only drifts.
    assert clock.unix_time(40.0) == 4590.0
    assert clock.optional_unix_time(None) is None
    assert clock.optional_unix_time(0.0) == 0.0
