"""The sky simulator tour in the main loop (PiFinder.app.handlers.sky_sim_tour):
the simulated telescope keeps the PiFinder awake, and a new tour target
opens its object once. select_tour_object has its tests in test_server_dev."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from PiFinder.app.handlers import sky_sim_tour
from PiFinder.app.handlers.sky_sim_tour import SkySimTour

pytestmark = pytest.mark.unit

M57 = {"name": "M 57", "ra": 283.396, "dec": 33.029}


class FakeSnapshot:
    def __init__(self, status) -> None:
        self.status = status

    def sky_sim(self):
        return self.status


@pytest.fixture
def rig(monkeypatch):
    selected: list = []
    found = {"value": True}

    def select(target, ui_state, menu_manager):
        selected.append(target)
        return found["value"]

    monkeypatch.setattr(sky_sim_tour, "select_tour_object", select)
    snapshot = {"value": FakeSnapshot(None)}
    power_manager = Mock()
    tour = SkySimTour(lambda: snapshot["value"], Mock(), Mock(), power_manager)
    return SimpleNamespace(
        tour=tour,
        snapshot=snapshot,
        power_manager=power_manager,
        selected=selected,
        found=found,
    )


def run(rig, status):
    rig.snapshot["value"] = FakeSnapshot(status)
    rig.tour.tick()


def test_no_simulator_does_nothing(rig):
    run(rig, None)
    run(rig, {})
    rig.power_manager.register_activity.assert_not_called()
    assert rig.selected == []
    assert rig.tour.last_target is None


def test_a_moving_telescope_keeps_the_pifinder_awake(rig):
    run(rig, {"moving": True})
    run(rig, {"moving": True})
    assert rig.power_manager.register_activity.call_count == 2


def test_a_new_target_opens_its_object_once(rig):
    run(rig, {"select": True, "target": M57})
    run(rig, {"select": True, "target": M57})
    assert rig.selected == [M57]
    assert rig.power_manager.register_activity.call_count == 1
    assert rig.tour.last_target == M57


def test_a_target_with_no_object_near_does_not_wake(rig):
    rig.found["value"] = False
    run(rig, {"select": True, "target": M57})
    assert rig.selected == [M57]
    rig.power_manager.register_activity.assert_not_called()


def test_without_select_the_target_is_ignored(rig):
    run(rig, {"select": False, "target": M57})
    assert rig.selected == []
    assert rig.tour.last_target is None


def test_a_target_without_a_position_is_remembered_but_not_opened(rig):
    run(rig, {"select": True, "target": {"name": "end"}})
    assert rig.selected == []
    assert rig.tour.last_target == {"name": "end"}


def test_the_same_target_after_a_pause_opens_again(rig):
    run(rig, {"select": True, "target": M57})
    run(rig, {"select": False})
    run(rig, {"select": True, "target": M57})
    assert rig.selected == [M57, M57]
