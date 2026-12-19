"""Coverage for the fuzzer, through ``sys.monitoring`` (Python 3.12+).

LineCoverage: each line reports once and then disables itself, so a line that
ran before costs nothing. A run is interesting when it reaches a line that no
run reached before.

BranchCoverage: counts how often each branch is taken in one step (one key
and the screen update after it). A step is interesting when it takes a branch
for the first time, or more often than any step before: a loop that runs
twice is not the same path as a loop that runs once.
"""

import os
import sys
import threading
from pathlib import Path
from types import CodeType
from typing import Any

import PiFinder

# The folder of the PiFinder package. A match on the name alone also takes
# the installed packages when the checkout folder has the name PiFinder.
_PACKAGE_DIR = str(Path(PiFinder.__file__).resolve().parent) + os.sep

# Tool ids that other tools do not normally claim. COVERAGE_ID is first, but
# coverage.py may hold it.
_CANDIDATE_TOOL_IDS = (1, 3, 4, 5)


class LineCoverage:
    """Collects the code lines under ``path_fragment`` that ran for the first time."""

    def __init__(self, path_fragment: str) -> None:
        self._path_fragment = path_fragment
        self._tool_id: int | None = None
        self._thread = 0
        self._new: list[tuple[str, int]] = []
        self.total = 0

    def start(self) -> None:
        # Only the thread that starts the coverage counts. A timer thread of
        # the app runs code at a random moment, which is not a result of a key.
        self._thread = threading.get_ident()
        mon = sys.monitoring
        for tool_id in _CANDIDATE_TOOL_IDS:
            if mon.get_tool(tool_id) is None:
                mon.use_tool_id(tool_id, "pifinder-ui-fuzz")
                self._tool_id = tool_id
                break
        else:
            raise RuntimeError("no free sys.monitoring tool id")
        mon.register_callback(self._tool_id, mon.events.LINE, self._on_line)
        mon.set_events(self._tool_id, mon.events.LINE)

    def stop(self) -> None:
        if self._tool_id is None:
            return
        mon = sys.monitoring
        mon.set_events(self._tool_id, mon.events.NO_EVENTS)
        mon.register_callback(self._tool_id, mon.events.LINE, None)
        mon.free_tool_id(self._tool_id)
        self._tool_id = None

    def _on_line(self, code: CodeType, line: int) -> Any:
        if self._path_fragment not in code.co_filename:
            return sys.monitoring.DISABLE
        if threading.get_ident() != self._thread:
            return None
        self._new.append((code.co_filename, line))
        return sys.monitoring.DISABLE

    def take_new(self) -> int:
        """Returns how many lines ran for the first time since the last call."""
        count = len(self._new)
        self.total += count
        self._new.clear()
        return count

    def __enter__(self) -> "LineCoverage":
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()


# A count of 1, 2-3, 4-7 and 8 or more are four different results.
_MAX_BUCKET = 4


class BranchCoverage:
    """Counts the branches taken in code under ``path_fragment``, per step."""

    def __init__(self, path_fragment: str) -> None:
        self._path_fragment = path_fragment
        self._tool_id: int | None = None
        self._thread = 0
        # (id of the code object, from offset, to offset) -> count in this step
        self._counts: dict[tuple[int, int, int], int] = {}
        self._seen: set[tuple[tuple[int, int, int], int]] = set()
        # Keeps each code object alive, so its id stays its own.
        self._codes: dict[int, CodeType] = {}
        self.total = 0

    def start(self) -> None:
        # Only the thread that starts the coverage counts. A timer thread of
        # the app runs code at a random moment, which is not a result of a key.
        self._thread = threading.get_ident()
        mon = sys.monitoring
        for tool_id in _CANDIDATE_TOOL_IDS:
            if mon.get_tool(tool_id) is None:
                mon.use_tool_id(tool_id, "pifinder-ui-fuzz-branches")
                self._tool_id = tool_id
                break
        else:
            raise RuntimeError("no free sys.monitoring tool id")
        mon.register_callback(self._tool_id, mon.events.BRANCH, self._on_branch)
        mon.set_events(self._tool_id, mon.events.BRANCH)

    def stop(self) -> None:
        if self._tool_id is None:
            return
        mon = sys.monitoring
        mon.set_events(self._tool_id, mon.events.NO_EVENTS)
        mon.register_callback(self._tool_id, mon.events.BRANCH, None)
        mon.free_tool_id(self._tool_id)
        self._tool_id = None

    def _on_branch(self, code: CodeType, source: int, destination: int) -> Any:
        if threading.get_ident() != self._thread:
            return None
        code_id = id(code)
        if code_id not in self._codes:
            if self._path_fragment not in code.co_filename:
                return sys.monitoring.DISABLE
            self._codes[code_id] = code
        key = (code_id, source, destination)
        self._counts[key] = self._counts.get(key, 0) + 1
        return None

    def take_new(self) -> int:
        """Ends a step. Returns how many branches the step took for the first
        time or more often than any step before."""
        new = 0
        seen = self._seen
        for key, count in self._counts.items():
            marker = (key, min(count.bit_length(), _MAX_BUCKET))
            if marker not in seen:
                seen.add(marker)
                new += 1
        self._counts.clear()
        self.total += new
        return new

    def __enter__(self) -> "BranchCoverage":
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()


class Coverage:
    """Line coverage of all PiFinder code and branch coverage of the UI."""

    def __init__(self) -> None:
        self.lines = LineCoverage(_PACKAGE_DIR)
        self.branches = BranchCoverage(_PACKAGE_DIR + "ui" + os.sep)

    def take_new(self) -> int:
        return self.lines.take_new() + self.branches.take_new()

    def __enter__(self) -> "Coverage":
        self.lines.start()
        self.branches.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.branches.stop()
        self.lines.stop()
