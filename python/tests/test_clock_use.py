"""No timer uses the system clock.

The system clock jumps when it gets the time from the network or the GPS. A
timer, an age or a timeout then has a wrong value, so all of them use
time.monotonic(). Only PiFinder/clock.py calls time.time(), in a function whose
name says that it is not for timers."""

import ast
from collections import Counter
from pathlib import Path

import pytest

import PiFinder
from PiFinder import clock

SOURCE = Path(PiFinder.__file__).parent

WALL = ("time", "time_ns")
# datetime.now(), date.today(), and now() of the skyfield timescale.
NOW = ("now", "utcnow", "today")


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
def test_only_the_clock_module_reads_the_system_clock():
    found = {}
    for path in sorted(SOURCE.rglob("*.py")):
        lines = wall_clock_uses(path.read_text(encoding="utf-8"))
        if lines:
            found[path.relative_to(SOURCE).as_posix()] = lines
    assert len(found.pop("clock.py")) == 1
    assert not found, (
        f"time.time() at {found}: use time.monotonic() for a timer or an age, "
        "and PiFinder.clock.unix_time_not_for_timers() for a record or a file."
    )


def now_calls(source: str) -> list[int]:
    return [
        node.lineno
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in NOW
    ]


@pytest.mark.unit
def test_only_timez_makes_a_datetime_of_now():
    found = {
        path.relative_to(SOURCE).as_posix(): lines
        for path in sorted(SOURCE.rglob("*.py"))
        if (lines := now_calls(path.read_text(encoding="utf-8")))
    }
    assert len(found.pop("timez.py")) == 2
    assert not found, (
        f"now() at {found}: use time.monotonic() for a timer or an age, and "
        "PiFinder.timez.utc_now() or local_now() for a time of day."
    )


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
