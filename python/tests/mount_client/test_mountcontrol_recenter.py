"""Keep centred: after "On target" of a goto, a target that drifts off
centre gets one refine round (mount_client/control.py)."""

import time
from queue import Queue
from unittest.mock import Mock

import pytest

from PiFinder.mount_client.control import (
    RECENTER_DEFAULT_DEG,
    RECENTER_MIN_INTERVAL_S,
    MountControlBase,
    MountControlPhases,
)
from PiFinder.mount_client import track_rates
from PiFinder.state import SharedStateObj

pytestmark = pytest.mark.unit

TARGET = (10.0, 20.0)
# Off by 0.5°: more than RECENTER_DEFAULT_DEG.
OFF = (10.0, 20.5)
# The exposure ends of the solves: after the start of each test, so they
# count for REFINE.
T0 = time.monotonic() + 3600.0


def _mount(enabled: bool = True) -> MountControlBase:
    """A mount on target in DRIFT_COMPENSATION, with keep centred on."""
    mount = MountControlBase(Queue(), Queue(), Mock(spec=SharedStateObj))
    # No location and no time.
    mount.shared_state.location.return_value = None
    mount.shared_state.datetime.return_value = None
    mount.notify = Mock()
    mount.sync_mount = Mock(return_value=True)
    mount.stop_mount = Mock(return_value=True)
    mount.move_mount_to_target = Mock(return_value=True)
    mount.move_mount_offset = Mock(return_value=True)
    mount.start_motion = Mock(return_value=True)
    mount.stop_motion = Mock(return_value=True)
    mount.park_mount = Mock(return_value=True)
    mount.is_mount_moving = Mock(return_value=False)
    mount.recenter_enabled = Mock(return_value=enabled)
    mount.target_ra, mount.target_dec = TARGET
    # REFINE finds the target: "On target" arms keep centred.
    mount.latest_solve = Mock(return_value=(*TARGET, T0))
    mount.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE
    mount._refine_after = 0.0
    _phase(mount)
    assert mount.state == MountControlPhases.MOUNT_DRIFT_COMPENSATION
    return mount


def _phase(mount) -> None:
    for _step in mount._process_phase(retry_count=1, delay=0.0):
        pass


def _command(mount, command) -> None:
    for _step in mount._process_command(command, 1, 0.0):
        pass


def _solve(mount, position, solve_time) -> None:
    mount.latest_solve.return_value = (*position, solve_time)
    _phase(mount)


def _recentring(mount) -> bool:
    return mount.state == MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE


def test_off_by_default():
    mount = _mount(enabled=False)
    _solve(mount, OFF, T0 + 1)
    _solve(mount, OFF, T0 + 2)
    _solve(mount, OFF, T0 + 3)
    assert not _recentring(mount)
    assert MountControlBase(Queue(), Queue(), Mock()).recenter_enabled() is False


def test_two_off_solves_in_a_row_start_one_refine_round():
    mount = _mount()
    _solve(mount, OFF, T0 + 1)
    assert not _recentring(mount)
    # The same solve again does not count.
    _solve(mount, OFF, T0 + 1)
    assert not _recentring(mount)
    _solve(mount, OFF, T0 + 2)
    assert _recentring(mount)
    mount.notify.assert_called_with("Re-centring")
    assert mount.refine_rounds() == 1
    # The REFINE path: sync to the solve, move to the target.
    _phase(mount)
    mount.sync_mount.assert_called_once_with(*OFF)
    mount.move_mount_to_target.assert_called_once_with(*TARGET)
    assert mount.state == MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE
    # Still off after the one round: refine stops, no second round.
    mount.target_reached = True
    _phase(mount)
    mount._last_motion = T0 + 2
    _solve(mount, OFF, T0 + 5)
    assert mount.state == MountControlPhases.MOUNT_TRACKING
    assert mount.move_mount_to_target.call_count == 1
    # A target that the refine cannot reach gets no more re-centres.
    assert not mount._recenter_armed
    mount._recenter_at = time.monotonic() - RECENTER_MIN_INTERVAL_S - 1
    _solve(mount, OFF, T0 + 6)
    _solve(mount, OFF, T0 + 7)
    assert not _recentring(mount)


def test_a_round_that_ends_inside_the_threshold_needs_no_warning():
    mount = _mount()
    _solve(mount, OFF, T0 + 1)
    _solve(mount, OFF, T0 + 2)
    _phase(mount)
    mount.target_reached = True
    _phase(mount)
    mount._last_motion = T0 + 2
    # 0.05° off: outside the 0.01° of a goto, inside RECENTER_DEFAULT_DEG.
    near = (TARGET[0], TARGET[1] + RECENTER_DEFAULT_DEG / 2)
    _solve(mount, near, T0 + 5)
    assert mount.state == MountControlPhases.MOUNT_DRIFT_COMPENSATION
    assert mount._recenter_armed
    assert [m for m in mount.console_queue.queue if m[0] == "WARNING"] == []


def test_no_recentre_while_the_telescope_still_moves():
    """The solves of a hand on the eyepiece: each one is at another place."""
    mount = _mount()
    _solve(mount, (10.0, 20.20), T0 + 1)
    _solve(mount, (10.0, 20.25), T0 + 2)
    assert not _recentring(mount)
    _solve(mount, (10.0, 20.255), T0 + 3)
    assert _recentring(mount)


def test_a_centred_solve_between_resets_the_count():
    mount = _mount()
    _solve(mount, OFF, T0 + 1)
    _solve(mount, TARGET, T0 + 2)
    _solve(mount, OFF, T0 + 3)
    assert not _recentring(mount)
    _solve(mount, OFF, T0 + 4)
    assert _recentring(mount)


def test_the_round_back_on_target_keeps_centred_on():
    mount = _mount()
    _solve(mount, OFF, T0 + 1)
    _solve(mount, OFF, T0 + 2)
    _phase(mount)
    mount.target_reached = True
    _phase(mount)
    mount._last_motion = T0 + 2
    _solve(mount, TARGET, T0 + 5)
    assert mount.state == MountControlPhases.MOUNT_DRIFT_COMPENSATION
    assert mount._recenter_armed


def test_at_most_one_recentre_per_minute():
    mount = _mount()
    mount._recenter_at = time.monotonic() - RECENTER_MIN_INTERVAL_S + 5
    _solve(mount, OFF, T0 + 1)
    _solve(mount, OFF, T0 + 2)
    _solve(mount, OFF, T0 + 3)
    assert not _recentring(mount)
    mount._recenter_at = time.monotonic() - RECENTER_MIN_INTERVAL_S - 1
    _solve(mount, OFF, T0 + 4)
    assert _recentring(mount)


def test_a_solve_before_the_mount_settled_does_not_count():
    mount = _mount()
    mount._last_motion = T0 + 1.5
    _solve(mount, OFF, T0 + 1)
    _solve(mount, OFF, T0 + 2)
    assert not _recentring(mount)


@pytest.mark.parametrize(
    "command",
    [
        {"type": "manual_movement", "offset": (1.0, 0.0)},
        {"type": "motion_start", "north": 1.0, "east": 0.0},
        {"type": "sync"},
        {"type": "stop_movement"},
        {"type": "park"},
        {"type": "follow_target", "kind": "satellite"},
        {"type": "set_track_rate", "rate": track_rates.SIDEREAL},
        {"type": "rotate_ra", "angle_deg": 10.0},
    ],
)
def test_a_manual_move_or_a_sync_ends_it_until_the_next_goto(command):
    mount = _mount()
    _command(mount, command)
    _command(mount, {"type": "motion_stop"})
    mount._parked = False
    mount.state = MountControlPhases.MOUNT_DRIFT_COMPENSATION
    _solve(mount, OFF, T0 + 1)
    _solve(mount, OFF, T0 + 2)
    assert not _recentring(mount)


def test_a_new_goto_arms_it_at_on_target():
    mount = _mount()
    _command(mount, {"type": "manual_movement", "offset": (1.0, 0.0)})
    assert not mount._recenter_armed
    _command(mount, {"type": "goto_target", "ra": TARGET[0], "dec": TARGET[1]})
    assert not mount._recenter_armed
    assert mount.refine_rounds() == mount.refine_max_iterations
    mount.target_reached = True
    _phase(mount)
    _solve(mount, TARGET, T0 + 100)
    assert mount.state == MountControlPhases.MOUNT_DRIFT_COMPENSATION
    assert mount._recenter_armed


def test_no_recentre_while_parked_or_moving():
    mount = _mount()
    mount._parked = True
    _solve(mount, OFF, T0 + 1)
    _solve(mount, OFF, T0 + 2)
    assert not _recentring(mount)
    mount._parked = False
    mount.slew_active = Mock(return_value=True)
    _solve(mount, OFF, T0 + 3)
    _solve(mount, OFF, T0 + 4)
    assert not _recentring(mount)
    mount.slew_active.return_value = False
    mount._motion_started = time.monotonic()
    _solve(mount, OFF, T0 + 5)
    _solve(mount, OFF, T0 + 6)
    assert not _recentring(mount)


def test_a_tracking_mount_recentres_too():
    """Drift compensation failed or a refine stopped: the target is still
    kept centred."""
    mount = _mount()
    mount.state = MountControlPhases.MOUNT_TRACKING
    _solve(mount, OFF, T0 + 1)
    _solve(mount, OFF, T0 + 2)
    assert _recentring(mount)


def test_the_altitude_limit_is_respected():
    mount = _mount()
    mount.altitude_limit = Mock(return_value=10.0)
    mount.altitude_deg = Mock(return_value=5.0)
    _solve(mount, OFF, T0 + 1)
    _solve(mount, OFF, T0 + 2)
    assert not _recentring(mount)
    mount.move_mount_to_target.assert_not_called()
    assert ["WARNING", "Target too low"] in list(mount.console_queue.queue)
    assert not mount._recenter_armed


def test_the_threshold_is_a_quarter_of_the_field():
    mount = _mount()
    assert mount.recenter_threshold() == RECENTER_DEFAULT_DEG
    _command(mount, {"type": "set_step_size", "step_size": 0.2, "tfov": 1.0})
    assert mount.recenter_threshold() == pytest.approx(0.25)
    # 0.2° off: inside a quarter of a 1° field.
    _solve(mount, (10.0, 20.2), T0 + 1)
    _solve(mount, (10.0, 20.2), T0 + 2)
    assert not _recentring(mount)
    _solve(mount, (10.0, 20.3), T0 + 3)
    _solve(mount, (10.0, 20.3), T0 + 4)
    assert _recentring(mount)


def test_no_recentre_during_a_follow():
    mount = _mount()
    mount._follow = Mock()
    mount.state = MountControlPhases.MOUNT_TRACKING
    _solve(mount, OFF, T0 + 1)
    _solve(mount, OFF, T0 + 2)
    assert not _recentring(mount)


def test_a_lunar_track_rate_does_not_arm_it():
    """The Moon moves off its goto position: no re-centre to that place."""
    mount = _mount()
    mount._end_recenter()
    mount.track_rate = track_rates.LUNAR
    mount.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE
    mount._refine_after = 0.0
    _solve(mount, TARGET, T0 + 1)
    assert mount.state == MountControlPhases.MOUNT_DRIFT_COMPENSATION
    assert not mount._recenter_armed
    _solve(mount, OFF, T0 + 2)
    _solve(mount, OFF, T0 + 3)
    assert not _recentring(mount)


def test_the_status_tells_that_the_target_is_off_centre():
    mount = _mount()
    assert not mount.mount_status().off_centre
    # Two solves during a sleep: the target drifts 6' between them.
    _solve(mount, OFF, T0 + 1)
    assert mount.mount_status().off_centre
    _solve(mount, (OFF[0], OFF[1] + 0.1), T0 + 31)
    assert not _recentring(mount)
    assert mount.mount_status().off_centre
    # Awake, the next solve is at the same place.
    _solve(mount, (OFF[0], OFF[1] + 0.102), T0 + 31.5)
    assert _recentring(mount)
    assert not mount.mount_status().off_centre


@pytest.mark.parametrize("change", ["centre", "off", "arrow"])
def test_no_off_centre_status_without_a_re_centre(change):
    mount = _mount()
    _solve(mount, OFF, T0 + 1)
    assert mount.mount_status().off_centre
    if change == "centre":
        _solve(mount, TARGET, T0 + 2)
    elif change == "off":
        mount.recenter_enabled.return_value = False
    else:
        _command(mount, {"type": "motion_start", "north": 1.0, "east": 0.0})
    assert not mount.mount_status().off_centre
