"""A goto and a model build of the mount keep the PiFinder awake.

During a sleep the camera takes one frame in 30 seconds. The refine after a
goto waits 15 seconds for a plate solve, so a sleep would end it.
"""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from PiFinder.app import power
from PiFinder.app.backlight import Backlight
from PiFinder.types.mount import AWAKE_PHASES, MountStatus, keeps_awake

pytestmark = pytest.mark.unit

SLEEP_TIMEOUT_S = 30


@pytest.fixture
def clock(monkeypatch):
    clock = SimpleNamespace(now=1000.0)
    monkeypatch.setattr(power.time, "monotonic", lambda: clock.now)
    monkeypatch.setattr(power.time, "sleep", Mock())
    return clock


def _status(phase: str, updated: float) -> MountStatus:
    return MountStatus(phase, "", 1.0, 0.5, "", updated)


def _power_manager() -> power.PowerManager:
    cfg = Mock()
    cfg.get_option.side_effect = {
        "sleep_timeout": "30s",
        "screen_off_timeout": "Off",
        "display_brightness": 100,
        "keypad_brightness": "0",
    }.get
    return power.PowerManager(cfg, Mock(), Backlight(Mock()), Mock(return_value=None))


def _run(manager, clock, seconds: int, phase: str) -> None:
    """One main loop pass and one new mount status in each second."""
    menu = Mock(keep_awake=Mock(return_value=False))
    for _second in range(seconds):
        clock.now += 1.0
        frame = Mock(mount_status=Mock(return_value=_status(phase, clock.now)))
        manager.update(keep_awake=power.must_stay_awake(menu, frame))


@pytest.mark.parametrize("phase", AWAKE_PHASES)
def test_no_sleep_during_a_goto_and_sleep_again_after_it(clock, phase):
    manager = _power_manager()
    _run(manager, clock, 3 * SLEEP_TIMEOUT_S, phase)
    assert manager.power_state == 1
    _run(manager, clock, SLEEP_TIMEOUT_S - 1, "MOUNT_TRACKING")
    assert manager.power_state == 1
    _run(manager, clock, 2, "MOUNT_TRACKING")
    assert manager.power_state == 0


def test_a_goto_from_an_app_wakes_the_pifinder(clock):
    manager = _power_manager()
    _run(manager, clock, SLEEP_TIMEOUT_S + 2, "MOUNT_TRACKING")
    assert manager.power_state == 0
    _run(manager, clock, 1, "MOUNT_TARGET_ACQUISITION_MOVE")
    assert manager.power_state == 1


def test_a_stale_or_missing_status_does_not_keep_the_pifinder_awake():
    status = _status("MOUNT_TARGET_ACQUISITION_REFINE", 100.0)
    assert keeps_awake(status, now=101.0)
    assert not keeps_awake(status, now=200.0)
    assert not keeps_awake(None)


def test_a_target_that_is_off_centre_wakes_the_pifinder(clock):
    """Keep centred gets its plate solves at the normal rate."""
    manager = _power_manager()
    _run(manager, clock, SLEEP_TIMEOUT_S + 2, "MOUNT_DRIFT_COMPENSATION")
    assert manager.power_state == 0
    menu = Mock(keep_awake=Mock(return_value=False))
    status = replace(
        _status("MOUNT_DRIFT_COMPENSATION", clock.now + 1.0), off_centre=True
    )
    clock.now += 1.0
    frame = Mock(mount_status=Mock(return_value=status))
    manager.update(keep_awake=power.must_stay_awake(menu, frame))
    assert manager.power_state == 1
