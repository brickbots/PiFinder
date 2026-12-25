"""Tests for the recent list and the long RIGHT jump to the most recent object.

UIState keeps the recent list oldest first and recent_list() hands it out
newest first. Long RIGHT has to open index 0 of that, the newest object.

Object details puts an object on the recent list when the screen goes
inactive after the object was on screen for the activation timeout. The menu
manager calls inactive() on every way off a screen, so the object is recorded
however the screen is left.
"""

import pytest

# Installs the ``_()`` gettext builtin the UI modules rely on. MUST precede any
# ``PiFinder.ui`` import.
import PiFinder.i18n  # noqa: F401

from PiFinder.composite_object import CompositeObject
from PiFinder.state import UIState
from PiFinder.ui import object_details
from PiFinder.ui.menu_manager import MenuManager
from PiFinder.ui.mount_page import MountPageState
from PiFinder.ui.object_details import UIObjectDetails

TIMEOUT = UIObjectDetails._UIObjectDetails__ACTIVATION_TIMEOUT


def _obj(sequence: int) -> CompositeObject:
    return CompositeObject(object_id=sequence, catalog_code="M", sequence=sequence)


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch):
    fake = _Clock()
    monkeypatch.setattr(object_details.time, "monotonic", fake.monotonic)
    return fake


class _Equipment:
    def calc_tfov(self):
        return None


class _Config:
    equipment = _Equipment()

    def get_option(self, option, default=None):
        return default


def _details(ui_state: UIState, object_list: list, start: int) -> UIObjectDetails:
    """A UIObjectDetails reduced to the state the recent list logic reads."""
    details = UIObjectDetails.__new__(UIObjectDetails)
    details.ui_state = ui_state
    details.object_list = object_list
    details.object = object_list[start]
    details.object_index = start
    details.eyepiece_input_display = False
    details.update_object_info = lambda: None
    details.update = lambda: None
    # Mount control off: the mount keys and the mount page do nothing.
    details.config_object = _Config()
    details.command_queues = {}
    details.object_display_mode = object_details.DM_LOCATE
    details._mount_page_state = MountPageState()
    details.eyepiece_input_display = False
    details.active()
    return details


@pytest.mark.unit
def test_recent_list_is_newest_first():
    ui_state = UIState()
    for sequence in (1, 2, 3):
        ui_state.add_recent(_obj(sequence))
    assert [o.sequence for o in ui_state.recent_list()] == [3, 2, 1]

    # Seeing an object again moves it to the front, with no duplicate.
    ui_state.add_recent(_obj(1))
    assert [o.sequence for o in ui_state.recent_list()] == [1, 3, 2]


class _Screen:
    def __init__(self, label: str = ""):
        self.item_definition = {"label": label}


def _menu_manager(ui_state: UIState, top_label: str = "") -> MenuManager:
    manager = MenuManager.__new__(MenuManager)
    manager.ui_state = ui_state
    manager.stack = [_Screen(top_label)]
    manager.pushed = []
    manager.add_to_stack = manager.pushed.append
    return manager


@pytest.mark.unit
def test_long_right_opens_newest_object():
    ui_state = UIState()
    for sequence in (1, 2, 3):
        ui_state.add_recent(_obj(sequence))
    manager = _menu_manager(ui_state)

    manager.key_long_right()

    (item,) = manager.pushed
    assert item["object"].sequence == 3
    assert item["object_index"] == 0
    assert [o.sequence for o in item["object_list"]] == [3, 2, 1]


@pytest.mark.unit
def test_long_right_does_nothing_with_empty_list():
    manager = _menu_manager(UIState())
    manager.key_long_right()
    assert manager.pushed == []


@pytest.mark.unit
def test_long_right_ignored_on_object_details():
    ui_state = UIState()
    ui_state.add_recent(_obj(1))
    manager = _menu_manager(ui_state, top_label="object_details")
    manager.key_long_right()
    assert manager.pushed == []


@pytest.mark.unit
def test_leaving_after_timeout_records_object(clock):
    ui_state = UIState()
    details = _details(ui_state, [_obj(1), _obj(2)], 0)

    clock.now += TIMEOUT + 1
    details.inactive()
    assert [o.sequence for o in ui_state.recent_list()] == [1]


@pytest.mark.unit
def test_leaving_quickly_does_not_record_object(clock):
    ui_state = UIState()
    details = _details(ui_state, [_obj(1)], 0)

    clock.now += TIMEOUT - 1
    details.inactive()
    assert ui_state.recent_list() == []


@pytest.mark.unit
def test_scroll_records_object_seen_long_enough(clock):
    ui_state = UIState()
    details = _details(ui_state, [_obj(1), _obj(2), _obj(3)], 0)

    clock.now += TIMEOUT + 1
    details.key_down()
    # Object 2 got its own time on screen: a quick exit skips it.
    clock.now += 1
    details.inactive()
    assert [o.sequence for o in ui_state.recent_list()] == [1]


@pytest.mark.unit
def test_log_records_object_at_once(clock):
    ui_state = UIState()
    details = _details(ui_state, [_obj(1)], 0)

    class _Solution:
        def has_pointing(self):
            return True

    class _Snapshot:
        def solution(self):
            return _Solution()

    details.snapshot = _Snapshot()
    details.add_to_stack = lambda item: None
    details.key_right()
    assert [o.sequence for o in ui_state.recent_list()] == [1]
