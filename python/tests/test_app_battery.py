"""The low-battery warnings in the main loop (PiFinder.app.handlers.battery):
the poll interval on the monotonic clock, the warning text, the message
and the earcon. LowBatteryWarner has its tests in test_battery_low_battery."""

import queue
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from PiFinder.app.handlers import battery as battery_module
from PiFinder.app.handlers.battery import BATTERY_POLL_INTERVAL, BatteryWatch
from PiFinder.battery_bq25895 import LowBatteryWarner
from PiFinder.types.sound import Earcon, PlayEarcon

pytestmark = pytest.mark.unit


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now


class FakeWarner:
    def __init__(self, answers) -> None:
        self.answers = list(answers)
        self.calls: list = []

    def update(self, pct, on_external_power):
        self.calls.append((pct, on_external_power))
        return self.answers.pop(0)


@pytest.fixture
def rig(monkeypatch):
    clock = FakeClock()
    monkeypatch.setattr(battery_module, "time", clock)
    shared_state = Mock()
    shared_state.battery.return_value = SimpleNamespace(
        state_of_charge_pct=9.5, on_external_power=False
    )
    console = Mock()
    menu_manager = Mock()
    sound: queue.Queue = queue.Queue()
    warner = FakeWarner([None, 10, None])
    watch = BatteryWatch(shared_state, console, menu_manager, sound, warner)
    return SimpleNamespace(
        watch=watch,
        clock=clock,
        shared_state=shared_state,
        console=console,
        menu_manager=menu_manager,
        sound=sound,
        warner=warner,
    )


def test_the_default_warner_is_a_low_battery_warner():
    watch = BatteryWatch(Mock(), Mock(), Mock(), None)
    assert isinstance(watch.warner, LowBatteryWarner)
    assert watch.last_watch == 0.0


def test_the_battery_is_read_once_each_poll_interval(rig):
    rig.watch.tick()
    rig.clock.now += BATTERY_POLL_INTERVAL - 0.01
    rig.watch.tick()
    assert rig.shared_state.battery.call_count == 1
    rig.clock.now += 0.01
    rig.watch.tick()
    assert rig.shared_state.battery.call_count == 2
    assert rig.warner.calls == [(9.5, False), (9.5, False)]


def test_a_warning_shows_logs_and_beeps(rig, caplog):
    rig.watch.tick()
    rig.menu_manager.message.assert_not_called()
    rig.clock.now += BATTERY_POLL_INTERVAL
    rig.watch.tick()
    rig.console.write.assert_called_once_with("Low battery: 10%")
    rig.menu_manager.message.assert_called_once_with("Low battery\nat 10%", 3)
    cue = rig.sound.get_nowait()
    assert isinstance(cue, PlayEarcon) and cue.earcon is Earcon.LOW_BATTERY
    assert "Low battery: 10% runtime remaining" in caplog.text


def test_no_battery_state_does_nothing(rig):
    rig.shared_state.battery.return_value = None
    rig.watch.tick()
    assert rig.warner.calls == []
    assert rig.watch.last_watch == 1000.0
