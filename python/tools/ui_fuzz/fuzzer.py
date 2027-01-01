"""The fuzz loop: seeds from the menu tree, mutation, feedback, shrinking.

A test case is a list of inputs (key names and event names) and a start state
(cold: no GPS and no solve; warm: a GPS fix and a fresh camera solve). The
fuzzer keeps a test case in its corpus when it finds new coverage or a UI
state that no case reached before, and makes new cases by mutating corpus
cases.

The fuzzer learns from each run. A corpus case whose mutations find new
things is picked more often. For each kind of screen, the keys that found
new things there are pressed more often.
"""

import hashlib
import json
import random
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Optional, Protocol, Sequence

from tools.ui_fuzz.harness import (
    DIGITS,
    EVENTS,
    HOLD_DIRECTIONS,
    INPUTS,
    Failure,
    RunResult,
)

# How often each key is drawn. Navigation keys come most often; the digits
# share a small weight, as in the old random key scripts.
KEY_WEIGHTS = {
    "LEFT": 12,
    "UP": 15,
    "DOWN": 15,
    "RIGHT": 15,
    "SQUARE": 8,
    "PLUS": 6,
    "MINUS": 6,
    **{digit: 1.5 for digit in DIGITS},
    "LNG_LEFT": 2,
    "LNG_UP": 1,
    "LNG_DOWN": 1,
    "LNG_RIGHT": 3,
    "LNG_SQUARE": 4,
    "POWER_BTN": 1,
    **{hold: 1 for hold in HOLD_DIRECTIONS},
    "HOLD_END": 3,
    # An event is rare next to a key press.
    **{event: 0.5 for event in EVENTS},
    "@WAIT": 2,
}
assert set(KEY_WEIGHTS) == set(INPUTS)
# A key that found nothing on a screen in many tries keeps this part of
# its weight there.
MIN_KEY_SUCCESS = 0.05

MAX_CASE_KEYS = 300
# How deep the menu walk that makes the seeds goes.
SEED_MENU_DEPTH = 6
SEED_LIMIT = 600
# Opens each option of a screen's marking menu (UP is help).
MARKING_MENU_PATHS = [
    ["LNG_SQUARE", direction] for direction in ("LEFT", "RIGHT", "DOWN")
]
# Valid values for the entry screens, which move to the next box when one
# is full: a dictionary of key phrases, as AFL uses for its inputs. The walk
# types each phrase on each entry screen; a mutation inserts them anywhere.
ENTRY_PHRASES = [
    ["1", "2", "3", "4", "5", "6", "RIGHT"],  # time 12:34:56, 2-digit boxes
    ["2", "0", "2", "5", "0", "6", "1", "5", "RIGHT"],  # date 2025-06-15
    ["4", "5", "3", "0", "1", "5", "RIGHT"],  # latitude 45 30 15
    ["0", "0", "4", "3", "0", "1", "5", "RIGHT"],  # longitude 004 30 15
    ["0", "0", "1", "0", "0", "RIGHT"],  # altitude 100 m
]
# A warm start fills the date and location boxes (2024-01-01, 34.05,
# -118.24, 100 m), and a full box takes no digit. So: accept the values as
# they are, or delete all boxes first (MINUS in an empty box goes one box
# back) and then type.
ENTRY_PHRASES += [
    ["RIGHT", "RIGHT", "RIGHT"],
    ["MINUS"] * 11 + ENTRY_PHRASES[1],  # date: 4 + 2 + 2 digits
    ["MINUS"] * 6 + ENTRY_PHRASES[2],  # latitude: 2 + 2 digits
    ["MINUS"] * 7 + ENTRY_PHRASES[3],  # longitude: 3 + 2 digits
    ["MINUS"] * 3 + ENTRY_PHRASES[4],  # altitude: 3 digits
]
# Key lists for one screen class. The SQM calibration takes one frame for
# each key press: SQUARE twice starts it, 22 presses take the 10 bias and
# 10 dark frames, "0" skips the sky frames, SQUARE closes the result. The
# phrases with a mount do the whole task of the screen with the simulated
# mount: a goto, the polar alignment, a build of the point model, the alignment
# of a Nexus.
SCREEN_PHRASES = {
    "UIObjectDetails": [["@MOUNT_ON", "5", "@MOUNT_DONE", "2", "8", "0"]],
    "UIPolarAlign": [
        # 5 goes to a start position, SQUARE takes the first point there.
        ["@MOUNT_ON", "SQUARE", "5", "@MOUNT_DONE", "SQUARE"]
        + ["@MOUNT_DONE", "UP"] * 6,
    ],
    "UIPointModel": [["@MOUNT_ON", "SQUARE", "UP", "@MOUNT_DONE", "SQUARE"]],
    "UINexusAlign": [["@MOUNT_ON", "SQUARE", "UP", "@MOUNT_DONE", "SQUARE"]],
    "UISQMCalibration": [
        ["SQUARE", "SQUARE", *["UP"] * 22, "0", "UP", "UP", "SQUARE"],
    ],
}
# The ends of a list. A held arrow goes to an end and stops there. After the
# release, the next press goes to the other end. The presses after that show
# the hint, wait until it is gone, show it again, and go back around.
LIST_PHRASES = [
    [key, f"HOLD_{key}", *[key] * 12, "HOLD_END", key]
    + [back, "@WAIT", back, back, "RIGHT"]
    for key, back in (("UP", "DOWN"), ("DOWN", "UP"))
]
PHRASES = (
    ENTRY_PHRASES
    + LIST_PHRASES
    + [p for group in SCREEN_PHRASES.values() for p in group]
)
# Pressed on each screen the walk finds, as tests/test_ui_modules.py does:
# every digit, then the other keys, SQUARE once per display mode, LEFT last.
SCREEN_SWEEP = [
    *DIGITS,
    "PLUS",
    "MINUS",
    "UP",
    "DOWN",
    "SQUARE",
    "SQUARE",
    "SQUARE",
    "RIGHT",
    "LEFT",
]
# A second order for the screens that "0" closes (daytime align, SQM
# calibration): SQUARE starts the screen's action, "0" comes last.
SQUARE_FIRST_SWEEP = [
    "SQUARE",
    *DIGITS[1:],
    "PLUS",
    "MINUS",
    "UP",
    "DOWN",
    "RIGHT",
    "SQUARE",
    "SQUARE",
    "0",
]
# Each event on each screen. The losses come first. @PUSH_OBJECT is last,
# because it leaves the screen.
EVENT_SWEEP = [
    "@GPS_LOST",
    "@SOLVE_LOST",
    "@CAMERA_FAIL",
    "@BATTERY_LOW",
    "@DEGRADED",
    "UP",
    "@GPS_FIX",
    "@SOLVE",
    "@CAMERA_OK",
    "@BATTERY_CHARGING",
    "DOWN",
    "@MOUNT_ON",
    "SQUARE",
    "@MOUNT_FAULT",
    "@MOUNT_ON",
    "SQUARE",
    "@MOUNT_DONE",
    "@MOUNT_LOST",
    "UP",
    "@WAIT",
    "@PUSH_OBJECT",
]
assert set(EVENTS) <= set(EVENT_SWEEP)


@dataclass
class TestCase:
    __test__ = False  # not a pytest test class

    keys: list[str]
    warm: bool = False

    def key(self) -> tuple[bool, tuple[str, ...]]:
        return (self.warm, tuple(self.keys))


@dataclass
class Finding:
    failure: Failure
    case: TestCase  # the shortest case found that fails this way
    original_length: int

    @property
    def signature(self) -> str:
        return self.failure.signature


@dataclass
class FuzzStats:
    executions: int = 0
    corpus: int = 0
    coverage: int = 0  # new lines and new branch counts
    states: int = 0
    findings: int = 0
    seconds: float = 0.0
    history: list[tuple[float, int, int]] = field(default_factory=list)

    def summary(self) -> str:
        rate = self.executions / self.seconds if self.seconds else 0.0
        return (
            f"{self.executions} runs in {self.seconds:.0f}s ({rate:.0f}/s), "
            f"corpus {self.corpus}, coverage {self.coverage}, "
            f"UI states {self.states}, findings {self.findings}"
        )


class Target(Protocol):
    """What the fuzzer runs cases on. UIHarness is the real one."""

    def run(
        self, keys: list[str], warm: bool, force_checks: bool = False
    ) -> RunResult: ...


@dataclass
class _Entry:
    case: TestCase
    found: int  # new coverage and states this case found when it was added
    picked: int = 0
    children: int = 0  # mutations of this case that found something new
    # The kind of screen that gets each key, and the screen after the last
    # key. Empty when the target gives no trace.
    screens: list[str] = field(default_factory=list)


class Fuzzer:
    """Coverage-guided fuzzing of a Target.

    The coverage comes from the target (RunResult.new_coverage). A target
    without a coverage probe gives 0, and only UI states guide the search.
    """

    def __init__(
        self,
        target: Target,
        seed: int = 0,
        log: Callable[[str], None] = lambda text: print(text, flush=True),
        shard: tuple[int, int] = (0, 1),
    ) -> None:
        self.target = target
        # (index, count): the menu walk below the top menu goes to `count`
        # fuzzers in turn, so that they can run in parallel (seed_from_menus).
        self.shard = shard
        self.rng = random.Random(seed)
        self.log = log
        self.corpus: list[_Entry] = []
        self.seen_cases: set[tuple[bool, tuple[str, ...]]] = set()
        self.states: set[tuple[str, ...]] = set()
        self.findings: dict[str, Finding] = {}
        self.last_result = RunResult()
        self.stats = FuzzStats()
        self._keys = list(KEY_WEIGHTS)
        self._weights = list(KEY_WEIGHTS.values())
        # screen kind -> key -> [times pressed there, times it found something]
        self._key_results: dict[str, dict[str, list[int]]] = {}
        self._walked = False

    # ------------------------------------------------------------ execution

    def execute(self, case: TestCase, parent: Optional[_Entry] = None) -> int:
        """Runs a case. Adds it to the corpus when it finds something new and
        records a failure. Returns how much new it found. ``parent`` is the
        corpus case that this case is a mutation of."""
        self.stats.executions += 1
        self.seen_cases.add(case.key())
        result = self.target.run(case.keys, case.warm)
        self.last_result = result
        self._learn_keys(result)
        new_states = result.states - self.states
        self.states |= new_states
        self.stats.coverage += result.new_coverage
        found = result.new_coverage + len(new_states)
        if result.failure is not None:
            self._record(case, result.failure)
            # Keep only the keys before the failure: the rest did not run.
            if result.failure.step >= 0:
                case = TestCase(case.keys[: result.failure.step], case.warm)
        if found:
            screens = [step.screen for step in result.trace]
            if result.end_screen:
                screens.append(result.end_screen)
            del screens[len(case.keys) + 1 :]
            self.corpus.append(_Entry(case, found, screens=screens))
            if parent is not None:
                parent.children += 1
        return found

    def _learn_keys(self, result: RunResult) -> None:
        """Counts, for each kind of screen, which keys found something."""
        for step in result.trace:
            counts = self._key_results.setdefault(step.screen, {}).setdefault(
                step.key, [0, 0]
            )
            counts[0] += 1
            if step.new_coverage or step.state not in self.states:
                counts[1] += 1

    def _record(self, case: TestCase, failure: Failure) -> None:
        if failure.signature in self.findings:
            known = self.findings[failure.signature]
            if len(case.keys) >= len(known.case.keys):
                return
        self.log(f"new failure: {failure.signature}: {failure.message}")
        small, small_failure = self.minimize(case, failure)
        self.findings[failure.signature] = Finding(
            small_failure, small, original_length=len(case.keys)
        )
        self.log(f"  shrunk {len(case.keys)} -> {len(small.keys)} keys")

    def _fails_same(self, case: TestCase, signature: str) -> Optional[Failure]:
        self.stats.executions += 1
        failure = self.target.run(
            case.keys, case.warm, force_checks=signature.startswith(("stuck", "leak"))
        ).failure
        if failure is not None and failure.signature == signature:
            return failure
        return None

    def minimize(
        self, case: TestCase, failure: Failure, budget: int = 400
    ) -> tuple[TestCase, Failure]:
        """Shrinks a failing case to fewer keys that fail the same way.

        Delta debugging: remove chunks, from half the case down to single
        keys, and keep each removal that still fails with the same
        signature. Then try the cold start state instead of warm.
        """
        signature = failure.signature
        keys = list(case.keys)
        if failure.step >= 0:
            keys = keys[: failure.step + 1]
        best = failure
        chunk = max(1, len(keys) // 2)
        while chunk >= 1 and budget > 0:
            start = 0
            removed = False
            while start < len(keys) and budget > 0:
                trial = keys[:start] + keys[start + chunk :]
                budget -= 1
                trial_failure = self._fails_same(TestCase(trial, case.warm), signature)
                if trial_failure is not None:
                    keys = trial
                    best = trial_failure
                    removed = True
                else:
                    start += chunk
            if not removed:
                chunk //= 2
        warm = case.warm
        if warm and budget > 0:
            cold_failure = self._fails_same(TestCase(keys, False), signature)
            if cold_failure is not None:
                warm, best = False, cold_failure
        return TestCase(keys, warm), best

    # ---------------------------------------------------------------- seeds

    def seed_from_menus(self, deadline: float = float("inf")) -> None:
        """Walks the menu tree and adds a case for each screen it opens.

        From each text menu, the walk opens every item (cursor moves, then
        RIGHT), on every screen it opens each marking menu option, and on an
        entry screen it types each ENTRY_PHRASES value, and on a screen with
        SCREEN_PHRASES it presses those. A case that opens a
        screen the walk has not reached before is a seed, and the walk goes
        on from it. A screen is new by its own name, not by the screens
        below it (the shutdown menu opens from every screen), and an open
        marking menu or help page is not a screen. Then each seed screen
        gets the keys of SCREEN_SWEEP, SQUARE_FIRST_SWEEP, EVENT_SWEEP and
        LIST_PHRASES.
        The walk stops at ``deadline`` (time.monotonic()).

        With ``shard`` (index, count), the items of the menus one level
        below the top menu go to the shards in turn: each fuzzer walks the
        top menu and the parts below its own items.
        """
        self._walked = True
        shard_index, shard_count = self.shard
        branch = 0
        frontier = [TestCase([], warm) for warm in (False, True)]
        for case in frontier:
            self.execute(case)
        screens: list[TestCase] = []
        # (warm, screen name): a screen can act differently in each state.
        seen_screens: set[tuple[bool, str]] = set()
        for _depth in range(SEED_MENU_DEPTH):
            next_frontier = []
            for case in frontier:
                if time.monotonic() >= deadline or len(screens) >= SEED_LIMIT:
                    break
                result = self.target.run(case.keys, case.warm)
                if not result.end_state:
                    continue
                paths = result.menu_targets + MARKING_MENU_PATHS
                screen_class = result.end_state[-1].split(":")[0].split("/")[0]
                if screen_class.endswith("Entry"):
                    paths += ENTRY_PHRASES
                paths += SCREEN_PHRASES.get(screen_class, [])
                for path in paths:
                    if time.monotonic() >= deadline:
                        break
                    if _depth == 1:
                        branch += 1
                        if branch % shard_count != shard_index:
                            continue
                    child = TestCase(case.keys + path, case.warm)
                    self.execute(child)
                    if not self.last_result.end_state:
                        continue
                    top = self.last_result.end_state[-1]
                    if (child.warm, top) not in seen_screens and top[0] != "<":
                        seen_screens.add((child.warm, top))
                        next_frontier.append(child)
                        screens.append(child)
            frontier = next_frontier
            if not frontier:
                break
        for case in screens:
            if time.monotonic() >= deadline:
                break
            self.execute(TestCase(case.keys + SCREEN_SWEEP, case.warm))
            self.execute(TestCase(case.keys + SQUARE_FIRST_SWEEP, case.warm))
            self.execute(TestCase(case.keys + EVENT_SWEEP, case.warm))
            for phrase in LIST_PHRASES:
                self.execute(TestCase(case.keys + phrase, case.warm))
        self.log(f"menu seeds: {len(screens)} screens, corpus {len(self.corpus)}")

    # ------------------------------------------------------------- mutation

    def _random_keys(self, count: int, screen: Optional[str] = None) -> list[str]:
        """Draws keys. With ``screen``, a key that found something on that
        kind of screen comes more often, and a key that did not, less."""
        results = self._key_results.get(screen) if screen is not None else None
        if not results:
            return self.rng.choices(self._keys, self._weights, k=count)
        weights = []
        for key, weight in zip(self._keys, self._weights):
            tries, wins = results.get(key, (0, 0))
            weights.append(weight * max(MIN_KEY_SUCCESS, (wins + 1) / (tries + 2)))
        return self.rng.choices(self._keys, weights, k=count)

    def _pick(self) -> _Entry:
        """Picks a corpus case. Short cases, cases that found much and cases
        whose mutations found something come more often; a case that was
        picked often comes less often."""
        weights = [
            (1.0 + entry.found)
            / (1.0 + len(entry.case.keys) / 40)
            * (1 + 2 * entry.children)
            / (1 + entry.picked / 4)
            for entry in self.corpus
        ]
        entry = self.rng.choices(self.corpus, weights)[0]
        entry.picked += 1
        return entry

    def mutate(self, case: TestCase, screens: Sequence[str] = ()) -> TestCase:
        """Makes a new case from ``case``. ``screens`` is the kind of screen
        that gets each key of ``case``, then the screen after the last key."""
        keys = list(case.keys)
        warm = case.warm
        rng = self.rng

        def screen_at(index: int) -> Optional[str]:
            return screens[index] if index < len(screens) else None

        for _ in range(rng.choice((1, 1, 2, 3))):
            op = rng.randrange(9)
            if op == 0 or not keys:  # append keys
                keys += self._random_keys(rng.randint(1, 12), screen_at(len(keys)))
            elif op == 1:  # insert keys
                at = rng.randrange(len(keys) + 1)
                keys[at:at] = self._random_keys(rng.randint(1, 6), screen_at(at))
            elif op == 2:  # delete a chunk
                at = rng.randrange(len(keys))
                del keys[at : at + rng.randint(1, 8)]
            elif op == 3:  # replace a key
                at = rng.randrange(len(keys))
                keys[at] = self._random_keys(1, screen_at(at))[0]
            elif op == 4:  # repeat a chunk
                at = rng.randrange(len(keys))
                chunk = keys[at : at + rng.randint(1, 6)]
                keys[at:at] = chunk * rng.randint(1, 4)
            elif op == 5 and len(self.corpus) > 1:  # splice with another case
                other = rng.choice(self.corpus).case.keys
                keys = (
                    keys[: rng.randrange(len(keys) + 1)]
                    + other[rng.randrange(len(other) + 1) :]
                )
            elif op == 6:  # insert a phrase
                at = rng.randrange(len(keys) + 1)
                keys[at:at] = rng.choice(PHRASES)
            elif op == 7:  # press every key once, as the module sweep does
                keys += self.rng.sample(self._keys, len(self._keys))
            else:  # change the start state
                warm = not warm
            # The screens belong to the keys of the case before the change.
            screens = ()
        return TestCase(keys[:MAX_CASE_KEYS], warm)

    # ----------------------------------------------------------------- loop

    def fuzz(
        self,
        seconds: Optional[float] = None,
        max_executions: Optional[int] = None,
        report_every: float = 30.0,
    ) -> FuzzStats:
        """Runs the fuzz loop until the time or the run count is used up."""
        start = time.monotonic()
        if not self._walked:
            self.seed_from_menus(
                deadline=start + seconds if seconds is not None else float("inf")
            )
        last_report = start
        while True:
            now = time.monotonic()
            if seconds is not None and now - start >= seconds:
                break
            if max_executions is not None and self.stats.executions >= max_executions:
                break
            parent = self._pick()
            case = self.mutate(parent.case, parent.screens)
            if case.key() in self.seen_cases:
                continue
            self.execute(case, parent)
            if now - last_report >= report_every:
                last_report = now
                self._update_stats(start)
                self.log(self.stats.summary())
        self._update_stats(start)
        return self.stats

    def _update_stats(self, start: float) -> None:
        self.stats.seconds = time.monotonic() - start
        self.stats.corpus = len(self.corpus)
        self.stats.states = len(self.states)
        self.stats.findings = len(self.findings)
        self.stats.history.append(
            (self.stats.seconds, self.stats.coverage, self.stats.states)
        )

    # ---------------------------------------------------------- persistence

    def save_corpus(self, path: Path) -> None:
        path.write_text(
            "\n".join(json.dumps(asdict(entry.case)) for entry in self.corpus) + "\n"
        )

    def load_corpus(self, path: Path) -> int:
        """Runs the saved cases again, so coverage and states are known.

        The short cases run first, and a case stays in the corpus only when
        it finds something that the cases before it did not. So each load
        also removes the cases that add nothing.
        """
        cases = [
            TestCase(**json.loads(line))
            for line in path.read_text().splitlines()
            if line.strip()
        ]
        known = set(INPUTS)
        cases = [case for case in cases if set(case.keys) <= known]
        cases.sort(key=lambda case: len(case.keys))
        for case in cases:
            self.execute(case)
        return len(cases)


def script_lines(case: TestCase) -> list[str]:
    """The lines of a key script for ``case``. An event is a comment line
    ("#@GPS_LOST"), because the app's script reader knows only keys."""
    return [f"#{key}" if key.startswith("@") else key for key in case.keys]


def read_script(path: Path) -> TestCase:
    """Reads a .pfs key script that write_findings made, with its events and
    its start state."""
    keys = []
    warm = False
    for line in path.read_text().splitlines():
        line = line.strip()
        if line.startswith("#@"):
            keys.append(line[1:])
        elif line.startswith("# start state: warm"):
            warm = True
        elif line and not line.startswith("#"):
            keys.append(line)
    return TestCase(keys, warm)


def write_findings(findings: dict[str, Finding], out_dir: Path) -> list[Path]:
    """Writes each finding as a .pfs key script with its details as comments."""
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for finding in findings.values():
        failure = finding.failure
        digest = hashlib.sha1(failure.signature.encode()).hexdigest()[:10]
        path = out_dir / f"fuzz_{failure.kind}_{digest}.pfs"
        header = [
            f"# UI fuzzer finding: {failure.kind}",
            f"# signature: {failure.signature}",
            f"# message: {failure.message}",
            f"# start state: {'warm (GPS fix and camera solve)' if finding.case.warm else 'cold'}",
            f"# shrunk from {finding.original_length} to {len(finding.case.keys)} keys",
        ]
        if any(key.startswith("@") for key in finding.case.keys):
            header.append(
                "# The #@ lines are events (GPS, solve, camera, battery, mount). Only "
                "the fuzzer replays them: python -m tools.ui_fuzz --replay <file>"
            )
        if failure.kind == "stuck":
            header.append(
                "# After the keys below, LEFT does not bring you back to the top menu."
            )
        if failure.detail:
            header.append("#")
            header += [f"# {line}" for line in failure.detail.rstrip().splitlines()]
        path.write_text("\n".join(header + script_lines(finding.case)) + "\n")
        written.append(path)
    return written
