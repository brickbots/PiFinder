"""Tests for the UI fuzzer (tools/ui_fuzz) and a short fuzz campaign.

The unit tests drive the fuzzer with a fake target, so they are fast and
exact. The integration test runs a seeded campaign against the real headless
UI and fails on any finding that is not in KNOWN_FINDINGS.

Run from python/ (catalog paths are relative to it):
    pytest -m unit tests/test_ui_fuzz.py
    pytest -m integration tests/test_ui_fuzz.py
"""

import gettext
import logging
import os
import queue
import subprocess
import sys
import threading
import time
import weakref

import pytest

from PiFinder.state import SharedStateObj
from PiFinder.types.mount import (
    BUILD_DONE,
    BUILD_RUNNING,
    BUILD_STOPPED,
    ROTATION_DONE,
    ROTATION_TURNING,
    is_connected,
)
from PiFinder.types.positioning import AlignOnRaDec
from PiFinder.ui import menu_structure
from PiFinder.ui.base import UIModule
from PiFinder.ui.list_wrap import ListWrap
from PiFinder.ui.nexus_align import UINexusAlign
from PiFinder.ui.point_model import UIPointModel
from PiFinder.ui.polar_align import PAState, UIPolarAlign
from tools.ui_fuzz.coverage import BranchCoverage, Coverage, LineCoverage
from tools.ui_fuzz.fuzzer import (
    ENTRY_PHRASES,
    LIST_PHRASES,
    SCREEN_PHRASES,
    Fuzzer,
    TestCase,
    read_script,
    write_findings,
)
from tools.ui_fuzz.harness import (
    EVENTS,
    INPUTS,
    Failure,
    RunResult,
    Step,
    UIHarness,
    _AlignQueue,
    _CameraQueue,
    _MountQueue,
    _join_short_threads,
)

# Findings that the campaign may report until their bug is fixed. Each one
# needs a reason. Remove the entry with the fix, so the campaign guards it.
KNOWN_FINDINGS: dict[str, str] = {}

# The shrunk key lists of fixed findings. Each must run without a failure,
# so a fixed bug stays fixed. (keys, warm start, what the bug was)
REGRESSION_CASES = [
    (
        ["DOWN", "DOWN", "DOWN", "RIGHT", "DOWN", "DOWN", "DOWN", "RIGHT"]
        + ["POWER_BTN"],
        False,
        "Console singleton: the console of an earlier run opened the shutdown "
        "menu on the menu manager of that run.",
    ),
    (
        ["UP", "UP", "RIGHT", "DOWN", "RIGHT", "PLUS", "SQUARE", "LEFT"],
        False,
        "Align with no solve: an arrow key in align mode indexed "
        "visible_stars while it was None.",
    ),
    (
        ["DOWN", "DOWN", "RIGHT", "RIGHT", "DOWN", "DOWN", "DOWN", "RIGHT"]
        + ["DOWN", "RIGHT", "POWER_BTN", "LNG_LEFT"],
        False,
        "Menu animation on: LNG_LEFT during a slide-in cut the stack to one "
        "screen while update() still read stack[-2].",
    ),
    (
        ["DOWN"] * 3
        + ["RIGHT", "DOWN", "DOWN", "RIGHT", "DOWN", "RIGHT", "DOWN", "RIGHT"]
        + ["DOWN", "RIGHT", "RIGHT"],
        False,
        "Load Location with no saved location: DOWN set the item index to "
        "-1, and RIGHT twice indexed the empty list.",
    ),
    (
        ["DOWN"] * 3
        + ["RIGHT", "DOWN", "DOWN", "RIGHT", "DOWN", "DOWN", "RIGHT"]
        + ["2", "3", "4", "5", "6", "RIGHT", "MINUS", "RIGHT", "RIGHT", "RIGHT"],
        True,
        "Set Time/Date: RIGHT on the last date box sent a year of three "
        "digits to the date parser.",
    ),
    (
        ["RIGHT", "RIGHT", "5", "DOWN", "DOWN", "DOWN", "RIGHT"] + ["DOWN"] * 7,
        False,
        "Object details: an object with a catalog size of 0 made "
        "pydeepskylog log an error for the contrast reserve.",
    ),
    (
        ["DOWN", "RIGHT", "LNG_SQUARE", "LEFT", "SQUARE", "SQUARE"]
        + ["UP"] * 22
        + ["SQUARE", "UP", "UP"],
        True,
        "SQM calibration: one update() waited 30 s for the plate solve of a "
        "sky frame.",
    ),
]

CAMPAIGN_SEED = 1
# A run count, not a time: the same cases run on a slow and on a fast
# computer. The menu walk uses about 3,100 of the runs.
CAMPAIGN_RUNS = 4000
# The campaign is split in this many parts, which pytest-xdist runs in
# parallel. Each part walks the top menu and its share of the menus below
# it, then fuzzes with its share of the runs.
CAMPAIGN_SHARDS = 4


class FakeTarget:
    """Fails with an exception when the keys hold UP, UP, RIGHT in order
    (other keys may come between). Each distinct key pressed is a "state".
    A menu of two items gives the seeds."""

    def __init__(self):
        self.runs = 0

    def run(self, keys, warm, force_checks=False):
        self.runs += 1
        result = RunResult(states={("root",)})
        wanted = ["UP", "UP", "RIGHT"]
        for step, key in enumerate(keys):
            result.states.add(("root", key))
            result.trace.append(Step("root", key, 0, ("root", key)))
            if wanted and key == wanted[0]:
                wanted.pop(0)
                if not wanted:
                    result.failure = Failure(
                        kind="exception",
                        signature="exception Fake",
                        message="fake",
                        step=step,
                    )
                    return result
        # A menu of two items; the screen is named by the last key.
        result.end_state = ("root", keys[-1] if keys else "root")
        result.menu_targets = [["RIGHT"], ["DOWN", "RIGHT"]]
        return result


@pytest.mark.unit
def test_minimize_finds_the_shortest_failing_keys():
    target = FakeTarget()
    fuzzer = Fuzzer(target, log=lambda text: None)
    keys = ["DOWN", "UP", "LEFT", "5", "UP", "SQUARE", "RIGHT", "PLUS"]
    failure = target.run(keys, warm=True).failure
    small, small_failure = fuzzer.minimize(TestCase(keys, warm=True), failure)
    assert small.keys == ["UP", "UP", "RIGHT"]
    # The fake fails in both start states, so the minimizer drops "warm".
    assert small.warm is False
    assert small_failure.signature == "exception Fake"


@pytest.mark.unit
def test_mutations_use_known_keys_and_stay_bounded():
    fuzzer = Fuzzer(FakeTarget(), seed=3, log=lambda text: None)
    fuzzer.corpus = []
    case = TestCase(["UP"] * 10)
    for _ in range(500):
        case = fuzzer.mutate(case)
        assert set(case.keys) <= set(INPUTS)
        assert len(case.keys) <= 300


class ScreenTarget:
    """One screen where only PLUS finds something new."""

    def run(self, keys, warm, force_checks=False):
        result = RunResult(states={("root",)}, end_screen="Screen")
        for key in keys:
            gain = 1 if key == "PLUS" else 0
            result.new_coverage += gain
            result.trace.append(Step("Screen", key, gain, ("root",)))
        return result


@pytest.mark.unit
def test_keys_that_found_something_on_a_screen_come_more_often():
    fuzzer = Fuzzer(ScreenTarget(), seed=0, log=lambda text: None)
    for _ in range(50):
        fuzzer.execute(TestCase(["PLUS", "UP", "DOWN", "RIGHT"]))
    on_screen = fuzzer._random_keys(2000, "Screen")
    anywhere = fuzzer._random_keys(2000)
    assert on_screen.count("PLUS") > 2 * anywhere.count("PLUS")
    assert 5 * on_screen.count("UP") < anywhere.count("UP")
    # A screen with no results uses the plain weights.
    assert set(fuzzer._random_keys(2000, "Other")) == set(INPUTS)


@pytest.mark.unit
def test_a_case_whose_mutations_find_something_is_picked_more_often():
    fuzzer = Fuzzer(ScreenTarget(), seed=0, log=lambda text: None)
    fuzzer.execute(TestCase(["PLUS"]))
    fuzzer.execute(TestCase(["PLUS", "PLUS"]))
    first, second = fuzzer.corpus
    second.found = first.found
    second.case = first.case
    second.children = 5
    picks = [fuzzer._pick() for _ in range(300)]
    assert picks.count(second) > picks.count(first)


@pytest.mark.unit
def test_load_corpus_drops_the_cases_that_add_nothing(tmp_path):
    path = tmp_path / "corpus.jsonl"
    path.write_text(
        '{"keys": ["UP", "DOWN", "LEFT"], "warm": false}\n'
        '{"keys": ["UP"], "warm": false}\n'
        '{"keys": ["DOWN", "LEFT"], "warm": false}\n'
        '{"keys": ["NO_SUCH_KEY"], "warm": false}\n'
    )
    fuzzer = Fuzzer(FakeTarget(), log=lambda text: None)
    assert fuzzer.load_corpus(path) == 3
    # The long case has only states that the two short cases have.
    assert [entry.case.keys for entry in fuzzer.corpus] == [["UP"], ["DOWN", "LEFT"]]
    # The menu walk still runs after a load.
    fuzzer.fuzz(max_executions=20)
    assert (False, ("DOWN", "RIGHT")) in fuzzer.seen_cases


@pytest.mark.unit
def test_a_key_script_keeps_events_and_the_start_state(tmp_path):
    case = TestCase(["UP", "@GPS_LOST", "RIGHT"], warm=True)
    failure = Failure(kind="exception", signature="exception X", message="x", step=2)
    fuzzer = Fuzzer(FakeTarget(), log=lambda text: None)
    fuzzer.findings["exception X"] = type(
        "F", (), {"failure": failure, "case": case, "original_length": 9}
    )()
    (path,) = write_findings(fuzzer.findings, tmp_path)
    lines = path.read_text().splitlines()
    # The app's script reader takes each line without "#" for a key.
    assert [line for line in lines if not line.startswith("#")] == ["UP", "RIGHT"]
    assert read_script(path) == case


@pytest.mark.unit
def test_branch_coverage_counts_a_new_branch_and_a_new_loop_count():
    namespace: dict = {}
    source = (
        "def probe(n, flag):\n"
        "    for _ in range(n):\n"
        "        pass\n"
        "    if flag:\n"
        "        return 1\n"
        "    return 0\n"
    )
    exec(compile(source, "<fuzz-branch-probe>", "exec"), namespace)
    probe = namespace["probe"]

    with BranchCoverage("<fuzz-branch-probe>") as coverage:
        probe(1, False)
        assert coverage.take_new() > 0
        probe(1, False)
        assert coverage.take_new() == 0
        probe(1, True)  # the other side of the if
        assert coverage.take_new() > 0
        probe(5, True)  # the loop runs more often
        assert coverage.take_new() > 0
        probe(5, True)
        assert coverage.take_new() == 0


class FakeSolveState:
    def __init__(self, solved):
        self.solved = solved

    def solve_state(self):
        return self.solved


@pytest.mark.unit
@pytest.mark.parametrize("solved, pixel", [(True, 256.0), (False, -1.0)])
def test_align_stub_answers_at_once(solved, pixel):
    responses: queue.Queue = queue.Queue()
    commands = _AlignQueue(FakeSolveState(solved), responses)
    commands.put(AlignOnRaDec(ra=10.0, dec=20.0))
    assert responses.get_nowait().x_target == pixel


@pytest.mark.unit
def test_fuzz_records_a_finding_once_with_its_shortest_case():
    fuzzer = Fuzzer(FakeTarget(), seed=0, log=lambda text: None)
    fuzzer.fuzz(max_executions=400)
    assert list(fuzzer.findings) == ["exception Fake"]
    assert fuzzer.findings["exception Fake"].case.keys == ["UP", "UP", "RIGHT"]
    # The seeds come from the fake menu.
    assert any(entry.case.keys == ["DOWN", "RIGHT"] for entry in fuzzer.corpus)


@pytest.mark.unit
def test_write_findings_makes_a_replayable_key_script(tmp_path):
    fuzzer = Fuzzer(FakeTarget(), seed=0, log=lambda text: None)
    fuzzer.fuzz(max_executions=200)
    (path,) = write_findings(fuzzer.findings, tmp_path)
    lines = path.read_text().splitlines()
    assert lines[0].startswith("# UI fuzzer finding: exception")
    assert [line for line in lines if not line.startswith("#")] == [
        "UP",
        "UP",
        "RIGHT",
    ]


@pytest.mark.unit
def test_line_coverage_reports_each_line_once():
    # A probe with its own file name, so the lines of this test do not count.
    namespace: dict = {}
    exec(
        compile("def probe(x):\n    return x + 1\n", "<fuzz-probe>", "exec"), namespace
    )
    probe = namespace["probe"]

    with LineCoverage("<fuzz-probe>") as coverage:
        coverage.take_new()
        probe(1)
        first = coverage.take_new()
        probe(2)
        second = coverage.take_new()
    assert first == 1
    assert second == 0


@pytest.fixture(scope="module")
def harness():
    with UIHarness() as ui:
        yield ui


def _has_module_state(node):
    if isinstance(node, dict):
        return "state" in node or any(_has_module_state(v) for v in node.values())
    if isinstance(node, list):
        return any(_has_module_state(item) for item in node)
    return False


@pytest.mark.integration
def test_harness_leaves_no_module_in_the_menu_tree():
    with UIHarness() as ui:
        # The chart is a stateful item: the menu tree keeps its module.
        ui.run(["UP", "RIGHT"], warm=True)
        assert _has_module_state(menu_structure.pifinder_menu)
    assert not _has_module_state(menu_structure.pifinder_menu)


class FakeCameraState:
    """The two shared state calls that the camera stub makes."""

    def __init__(self):
        self.metadata = None
        self.raw = None

    def set_last_image_metadata(self, metadata):
        self.metadata = metadata

    def set_cam_raw(self, raw):
        self.raw = raw


@pytest.mark.unit
def test_camera_stub_gives_a_new_frame_for_each_capture():
    state = FakeCameraState()
    camera = _CameraQueue(state, raw_frames=False)
    camera.put("capture")
    first_end = state.metadata["exposure_end"]
    camera.put("capture")
    assert state.metadata["exposure_end"] > first_end
    assert state.raw is None
    assert camera.qsize() == 2


@pytest.mark.unit
def test_mount_stub_does_a_turn_and_stops():
    state = SharedStateObj()
    mount = _MountQueue(state)
    turn = {"type": "rotate_ra", "angle_deg": 30.0, "id": 7}
    mount.put(turn)  # no mount yet
    assert state.mount_status() is None

    mount.connect()
    assert is_connected(state.mount_status())
    ra = state.mount_status().ra_deg
    mount.put(turn)
    assert state.mount_status().rotation == ROTATION_TURNING
    mount.finish()
    assert state.mount_status().rotation == ROTATION_DONE
    assert state.mount_status().rotation_id == 7
    assert state.mount_status().ra_deg == pytest.approx(ra + 30.0)
    # The camera sees the new place.
    assert state.solution().pointing.aligned.solve.RA == pytest.approx(ra + 30.0)

    mount.put({"type": "build_model"})
    assert state.mount_status().build.state == BUILD_RUNNING
    mount.put({"type": "stop_movement"})
    assert state.mount_status().build.state == BUILD_STOPPED


@pytest.mark.unit
def test_mount_stub_ends_a_goto_with_a_fault():
    state = SharedStateObj()
    mount = _MountQueue(state)
    mount.fault()  # no mount yet
    assert state.mount_status() is None
    mount.connect()
    mount.put({"type": "goto_target", "ra": 10.0, "dec": 20.0})
    assert state.mount_status().phase == "MOUNT_TARGET_ACQUISITION_MOVE"
    mount.fault()
    assert state.mount_status().error_count == 1
    mount.lose()
    assert not is_connected(state.mount_status())


@pytest.mark.unit
def test_camera_stub_applies_an_exposure_one_frame_late():
    state = FakeCameraState()
    camera = _CameraQueue(state, raw_frames=True)
    camera.put("set_exp_transient:1000")
    camera.put("capture")
    assert state.metadata["exposure_time"] == 400000
    camera.put("capture")
    assert state.metadata["exposure_time"] == 1000
    assert state.metadata["actual_exposure_us"] == 1000
    assert state.raw.dtype == "uint16"


ENTER_COORDS = ["DOWN"] * 3 + [
    "RIGHT",
    "DOWN",
    "DOWN",
    "RIGHT",
    "DOWN",
    "RIGHT",
    "RIGHT",
]
SQM_CALIBRATION = ["DOWN", "RIGHT", "LNG_SQUARE", "LEFT"]


@pytest.mark.integration
def test_entry_phrases_replace_the_values_of_a_warm_start(harness):
    """The MINUS counts of the phrases fit the values that a warm start fills
    in: the three phrases, one after the other, set a new location."""
    keys = ENTER_COORDS + ENTRY_PHRASES[7] + ENTRY_PHRASES[8] + ENTRY_PHRASES[9]
    harness.reset(warm=True)
    for key in keys:
        harness.press(key)
    fixes = list(harness.menu_manager.command_queues["gps"].queue)
    assert [fix[1]["altitude"] for fix in fixes] == [100]
    assert fixes[0][1]["lat"] == pytest.approx(45.3, abs=0.01)


@pytest.mark.integration
@pytest.mark.parametrize("warm, last_step", [(True, "RESULTS"), (False, "ERROR")])
def test_sqm_calibration_phrase_completes_the_wizard(harness, warm, last_step):
    """With raw frames (warm) the calibration gives a result. Without (cold)
    it stops with an error, as with the debug camera."""
    phrase = SCREEN_PHRASES["UISQMCalibration"][0]
    result = harness.run(SQM_CALIBRATION + phrase[:-1], warm=warm)
    assert result.failure is None
    assert result.end_state[-1] == f"UISQMCalibration:sqm_calibration/{last_step}"


def _find_page(node, page_class):
    """The menu definition of a page, in the whole menu tree."""
    if isinstance(node, dict):
        if node.get("class") is page_class:
            return node
        node = list(node.values())
    if isinstance(node, list):
        for value in node:
            found = _find_page(value, page_class)
            if found is not None:
                return found
    return None


@pytest.mark.integration
def test_polar_align_phrase_completes_the_wizard(harness):
    harness.reset(warm=True)
    menu_manager = harness.menu_manager
    page = _find_page(menu_structure.pifinder_menu, UIPolarAlign)
    menu_manager.add_to_stack(page)
    for key in SCREEN_PHRASES["UIPolarAlign"][0]:
        harness.press(key)
    assert menu_manager.stack[-1].state == PAState.ADJUST


@pytest.mark.integration
def test_point_model_phrase_builds_a_model(harness):
    harness.reset(warm=True)
    menu_manager = harness.menu_manager
    page = _find_page(menu_structure.pifinder_menu, UIPointModel)
    menu_manager.add_to_stack(page)
    for key in SCREEN_PHRASES["UIPointModel"][0][:-1]:
        harness.press(key)
    assert harness.shared_state.mount_status().build.state == BUILD_DONE


@pytest.mark.integration
def test_nexus_phrase_aligns_the_nexus(harness):
    harness.reset(warm=True)
    page = _find_page(menu_structure.pifinder_menu, UINexusAlign)
    harness.menu_manager.add_to_stack(page)
    for key in SCREEN_PHRASES["UINexusAlign"][0][:-1]:
        harness.press(key)
    assert harness.shared_state.mount_status().nexus_align.state == BUILD_DONE


@pytest.mark.integration
def test_the_escape_check_leaves_the_goto_question(harness):
    """Key 1 on an object page asks for a goto to the next object."""
    keys = ["RIGHT", "RIGHT", "RIGHT", "@MOUNT_ON", "1"]
    result = harness.run(keys, warm=True, force_checks=True)
    assert result.end_state[-1].startswith("UIObjectDetails")
    assert result.failure is None


@pytest.mark.integration
def test_list_phrases_go_around_both_ways(harness):
    """The top menu has fewer items than a list phrase has presses."""
    for phrase in LIST_PHRASES:
        harness.reset(warm=False)
        top = harness.menu_manager.stack[0]
        ends = (0, top.get_nr_of_menu_items() - 1)
        start, end = ends if phrase[0] == "UP" else ends[::-1]
        places = []
        for key in phrase[:-1]:
            harness.press(key)
            places.append(top._current_item_index)
        # The held arrow stops, and the press after the release goes around.
        # Then the hint, the wait, the hint again, and around again.
        assert places[-7:] == [start, start, end, end, end, end, start], phrase
        assert harness.run(phrase, warm=False).failure is None


@pytest.mark.integration
def test_a_sort_from_the_marking_menu_is_not_a_list_jump(harness):
    keys = ["RIGHT", "RIGHT", "DOWN", "DOWN", "LNG_SQUARE", "LEFT", "UP"]
    assert harness.run(keys, warm=False).failure is None


@pytest.mark.unit
def test_the_command_line_does_not_use_the_home_folder(tmp_path):
    """The fuzzer presses the keys that save files."""
    code = (
        "import tools.ui_fuzz.__main__, PiFinder.utils as u, PiFinder.obslist as o;"
        "print(u.data_dir); print(o.OBSLIST_DIR)"
    )
    env = {**os.environ, "HOME": str(tmp_path)}
    done = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr
    assert "pifinder_fuzz_home_" in done.stdout
    assert str(tmp_path) not in done.stdout
    assert list(tmp_path.iterdir()) == []


@pytest.mark.integration
def test_the_hint_of_a_list_ends_with_the_wait_event(harness):
    harness.reset(warm=False)
    top = harness.menu_manager.stack[0]
    top._current_item_index = 0
    for key in ("UP", "@WAIT", "UP"):
        harness.press(key)
        assert top._current_item_index == 0
    harness.press("UP")
    assert top._current_item_index == top.get_nr_of_menu_items() - 1


@pytest.mark.integration
@pytest.mark.parametrize(
    "keys, jumps",
    [
        (["UP"] * 8, True),  # one press goes around without the hint
        (["HOLD_UP"] + ["UP"] * 8, True),
        (["DOWN"], False),
    ],
)
def test_harness_reports_a_list_that_jumps(harness, monkeypatch, keys, jumps):
    monkeypatch.setattr(
        ListWrap,
        "step_index",
        lambda self, index, direction, count: (index + direction) % count,
    )
    failure = harness.run(keys, warm=False).failure
    assert (failure is not None and failure.kind == "list-jump") is jumps


def _find_config_menu(node, option):
    """The menu definition of a config option, from the menu tree."""
    if isinstance(node, dict):
        if node.get("config_option") == option:
            return node
        node = list(node.values())
    if isinstance(node, list):
        for child in node:
            found = _find_config_menu(child, option)
            if found is not None:
                return found
    return None


@pytest.mark.integration
@pytest.mark.parametrize("language", ["en", "de", "es", "fr", "zh"])
def test_select_none_and_select_all_work_in_each_language(harness, language):
    harness.reset(warm=False)
    menu_manager = harness.menu_manager
    if language != "en":
        gettext.translation("messages", "locale", languages=[language]).install()
    try:
        menu_manager.add_to_stack(
            _find_config_menu(menu_structure.pifinder_menu, "filter.object_types")
        )
        menu = menu_manager.stack[-1]
        values = {item["value"] for item in menu.item_definition["items"]}
        for expected, label in [
            (set(), _("Select All")),
            (values, _("Select None")),
            (set(), _("Select All")),
        ]:
            harness.press("RIGHT")
            assert set(menu._selected_values) == expected
            assert menu._menu_items[0] == label
    finally:
        harness.reset(warm=False)


@pytest.mark.integration
def test_harness_walks_into_a_menu_and_back(harness):
    result = harness.run(["RIGHT"], warm=False, force_checks=True)
    assert result.failure is None
    assert len(result.states) == 2
    # The escape check brought the UI back to the top menu.
    assert len(harness.menu_manager.stack) == 1


@pytest.mark.integration
def test_harness_reports_an_exception_with_its_step(harness, monkeypatch):
    def broken(self):
        raise RuntimeError("boom")

    top = type(harness.menu_manager.stack[0])
    monkeypatch.setattr(top, "key_plus", broken)
    result = harness.run(["DOWN", "PLUS", "UP"], warm=False)
    assert result.failure is not None
    assert result.failure.kind == "exception"
    assert result.failure.step == 1
    assert "RuntimeError" in result.failure.signature


@pytest.mark.integration
@pytest.mark.parametrize(
    "keys,warm,bug", REGRESSION_CASES, ids=[c[2][:30] for c in REGRESSION_CASES]
)
def test_fixed_findings_stay_fixed(harness, keys, warm, bug):
    result = harness.run(keys, warm=warm, force_checks=True)
    assert result.failure is None, f"{bug}\n{result.failure.detail}"


@pytest.mark.integration
@pytest.mark.parametrize("warm", [False, True])
def test_harness_runs_each_event_on_the_top_menu(harness, warm):
    result = harness.run(EVENTS + ["UP"], warm=warm, force_checks=True)
    assert result.failure is None, result.failure.detail
    # @PUSH_OBJECT opened the recent list.
    assert len(result.end_state) == 2


@pytest.mark.integration
def test_events_change_what_the_ui_reads(harness):
    harness.reset(warm=True)
    state = harness.shared_state
    harness.press("@GPS_LOST")
    assert not state.location().lock
    harness.press("@SOLVE_LOST")
    assert not state.solve_state()
    harness.press("@SOLVE")
    assert state.solve_state()
    harness.press("@BATTERY_LOW")
    assert state.battery().state_of_charge_pct == 4


@pytest.mark.integration
def test_harness_reports_a_logged_exception_at_warning_level(harness, monkeypatch):
    def handled(self):
        try:
            raise RuntimeError("boom")
        except RuntimeError:
            logging.getLogger("UI").warning("could not do it", exc_info=True)

    monkeypatch.setattr(type(harness.menu_manager.stack[0]), "key_plus", handled)
    result = harness.run(["PLUS"], warm=False)
    assert result.failure is not None
    assert result.failure.kind == "logged-error"


@pytest.mark.integration
def test_harness_reports_a_blank_screen(harness, monkeypatch):
    def blank(self):
        self.clear_screen()

    monkeypatch.setattr(type(harness.menu_manager.stack[0]), "update", blank)
    result = harness.run(["UP"], warm=False)
    assert result.failure is not None
    assert result.failure.kind == "blank-screen"


@pytest.mark.unit
def test_the_wait_includes_a_thread_that_did_not_start_yet(monkeypatch):
    """threading.enumerate() lists a thread before it runs, and join() then
    raises an error."""
    done = threading.Event()
    late = threading.Thread(target=done.set, daemon=True)
    monkeypatch.setattr(threading, "enumerate", lambda: [late])
    starter = threading.Timer(0.05, late.start)
    starter.start()
    _join_short_threads(weakref.WeakSet())
    assert done.is_set()
    starter.join()


@pytest.mark.integration
def test_harness_reports_a_module_that_stays_in_memory(harness, monkeypatch):
    kept = []
    menu = type(harness.menu_manager.stack[0])
    real_update = menu.update

    def update(self, force=False):
        kept.append(self)
        return real_update(self, force)

    monkeypatch.setattr(menu, "update", update)
    result = harness.run(["RIGHT"], warm=False, force_checks=True)
    assert result.failure is not None
    assert result.failure.kind == "leak"
    kept.clear()
    monkeypatch.undo()
    assert harness.run(["RIGHT"], warm=False, force_checks=True).failure is None


@pytest.mark.integration
def test_a_kept_log_record_is_not_a_leak(harness, caplog):
    """The software screen logs a warning with an exception from its worker
    thread. caplog keeps that record until the test ends."""
    keys = ["DOWN", "DOWN", "DOWN", "RIGHT", "DOWN", "DOWN", "DOWN", "DOWN", "RIGHT"]
    with caplog.at_level(logging.WARNING):
        result = harness.run(keys, warm=False, force_checks=True)
    assert "Software update check failed" in caplog.text
    assert result.failure is None


@pytest.mark.integration
def test_harness_tells_what_each_key_found(monkeypatch):
    with Coverage() as coverage, UIHarness(coverage=coverage.take_new) as ui:
        first = ui.run(["RIGHT", "LEFT"], warm=False)
        # The second of the frame counter ends during the next key.
        monkeypatch.setattr(UIModule.frame_rate, "_window_start", 0.0)
        second = ui.run(["RIGHT", "LEFT"], warm=False)
    assert [step.key for step in first.trace] == ["RIGHT", "LEFT"]
    assert first.trace[0].new_coverage > 0
    assert first.trace[0].screen == first.trace[1].screen.replace("Object", "Text")
    assert first.new_coverage >= sum(step.new_coverage for step in first.trace)
    assert second.new_coverage == 0


@pytest.mark.integration
@pytest.mark.parametrize("shard", range(CAMPAIGN_SHARDS))
def test_fuzz_campaign_finds_no_new_failures(tmp_path, shard):
    """A short seeded campaign against the real UI, one part of it.

    It fails on a finding that is not in KNOWN_FINDINGS. The finding is
    written as a .pfs key script; the failure message names it.
    """
    # The fuzzer collects the errors and the warnings itself; the INFO
    # records would only slow the campaign.
    logging.disable(logging.INFO)
    try:
        with Coverage() as coverage, UIHarness(coverage=coverage.take_new) as ui:
            fuzzer = Fuzzer(
                ui,
                seed=CAMPAIGN_SEED + shard,
                log=print,
                shard=(shard, CAMPAIGN_SHARDS),
            )
            started = time.monotonic()
            stats = fuzzer.fuzz(max_executions=CAMPAIGN_RUNS // CAMPAIGN_SHARDS)
            print(stats.summary(), f"in {time.monotonic() - started:.0f}s")
    finally:
        logging.disable(logging.NOTSET)

    new = {
        signature: finding
        for signature, finding in fuzzer.findings.items()
        if signature not in KNOWN_FINDINGS
    }
    paths = write_findings(new, tmp_path)
    assert not new, "new UI fuzzer findings:\n" + "\n".join(
        f"{finding.signature}: {finding.failure.message} -> {path}"
        for finding, path in zip(new.values(), paths)
    )
    # The menu walk alone reaches dozens of screens; far fewer means the
    # harness or the walk broke.
    assert stats.states >= 50
