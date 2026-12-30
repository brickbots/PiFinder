"""The live mount status: the text lines, the publish rules and the
snapshot slot."""

import pickle
from queue import Queue
from unittest.mock import Mock

import pytest

from PiFinder.mount_client.control import (
    STATUS_HEARTBEAT_S,
    STATUS_POSITION_PERIOD_S,
    MountControlBase,
    MountControlPhases,
    angular_distance,
)
from PiFinder.state import SharedStateObj
from PiFinder.state_snapshot import SLOT_SIZES, StateSnapshot
from PiFinder.types.mount import (
    STATUS_MAX_AGE_S,
    MountStatus,
    format_distance,
    status_lines,
)

pytestmark = pytest.mark.unit


def _status(**values):
    fields = dict(
        phase="MOUNT_TARGET_ACQUISITION_MOVE",
        text="Slewing",
        distance_deg=12.4,
        step_deg=14.6 / 60,
        model="SAL-33",
        updated=1000.0,
    )
    fields.update(values)
    return MountStatus(**fields)


def test_status_lines():
    assert status_lines(_status(), now=1001.0) == ["Slewing 12.4°", "Step 14.6'"]
    tracking = _status(phase="MOUNT_TRACKING", text="Tracking", distance_deg=None)
    assert status_lines(tracking, now=1001.0) == ["Tracking", "Step 14.6'"]
    moved = _status(phase="MOUNT_TRACKING", text="Tracking", distance_deg=0.5)
    assert status_lines(moved, now=1001.0)[0] == "Tracking 30'"
    assert status_lines(_status(distance_deg=None), now=1001.0)[0] == "Slewing"


def test_status_lines_without_status():
    assert status_lines(None) == ["No mount status"]
    stale = 1000.0 + STATUS_MAX_AGE_S + 0.1
    assert status_lines(_status(), now=stale) == ["No mount status"]


def test_angular_distance():
    assert angular_distance(10, 20, 10, 20) == pytest.approx(0.0, abs=1e-9)
    assert angular_distance(0, 0, 90, 0) == pytest.approx(90.0)
    assert angular_distance(359.5, 0, 0.5, 0) == pytest.approx(1.0)
    assert angular_distance(0, 89, 180, 89) == pytest.approx(2.0)


def _mount():
    mount = MountControlBase(Queue(), Queue(), Mock(spec=SharedStateObj))
    mount.notify = Mock()
    # No plate solve: no sync offset.
    mount.latest_solve = Mock(return_value=None)
    return mount


def test_status_from_state():
    mount = _mount()
    mount.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE
    mount._refine_count = 1
    mount.target_ra, mount.target_dec = 10.0, 20.0
    mount.current_ra, mount.current_dec = 10.0, 21.0
    status = mount.mount_status(now=5.0)
    assert status.text == "Refining 2/3"
    assert status.distance_deg == pytest.approx(1.0)
    assert status.updated == 5.0


@pytest.mark.parametrize(
    "rounds_done, rounds, text",
    [
        (0, 3, "Refining 1/3"),
        (2, 3, "Refining 3/3"),
        (3, 3, "Refining 3/3"),
        (1, 1, "Refining 1/1"),
    ],
)
def test_the_refine_count_never_passes_the_rounds(rounds_done, rounds, text):
    """The check after the last round, and after the one round of a
    re-centre, shows the last round."""
    mount = _mount()
    mount.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE
    mount._refine_count = rounds_done
    mount._refine_rounds = rounds
    assert mount.status_text() == text


def test_publish_rules(monkeypatch):
    mount = _mount()
    clock = [100.0]
    monkeypatch.setattr(
        "PiFinder.mount_client.control.time.monotonic", lambda: clock[0]
    )
    publish = mount.shared_state.set_mount_status
    mount.target_ra, mount.target_dec = 10.0, 20.0

    mount.publish_status()
    assert publish.call_count == 1
    # Nothing changed: no write.
    clock[0] += 0.1
    mount.publish_status()
    assert publish.call_count == 1
    # A phase change: written at once.
    mount.state = MountControlPhases.MOUNT_STOPPED
    mount.publish_status()
    assert publish.call_count == 2
    # Only the distance changes: at most once per second.
    mount.current_ra, mount.current_dec = 10.0, 25.0
    clock[0] += 0.2
    mount.publish_status()
    assert publish.call_count == 2
    clock[0] += 1.0
    mount.publish_status()
    assert publish.call_count == 3
    # The heartbeat writes an unchanged status too.
    clock[0] += STATUS_HEARTBEAT_S
    mount.publish_status()
    assert publish.call_count == 4


def test_position_is_in_the_status_and_written_on_a_move(monkeypatch):
    mount = _mount()
    clock = [100.0]
    monkeypatch.setattr(
        "PiFinder.mount_client.control.time.monotonic", lambda: clock[0]
    )
    publish = mount.shared_state.set_mount_status
    mount.state = MountControlPhases.MOUNT_TRACKING
    mount.current_ra, mount.current_dec = 10.0, 20.0
    mount.publish_status()
    assert publish.call_count == 1
    status = publish.call_args.args[0]
    assert (status.ra_deg, status.dec_deg) == (10.0, 20.0)
    # A move without a target (an arrow key): the position alone changes,
    # and goes out at most every STATUS_POSITION_PERIOD_S.
    mount.current_ra = 10.5
    clock[0] += STATUS_POSITION_PERIOD_S / 2
    mount.publish_status()
    assert publish.call_count == 1
    clock[0] += STATUS_POSITION_PERIOD_S
    mount.publish_status()
    assert publish.call_count == 2
    assert publish.call_args.args[0].ra_deg == 10.5


def test_target_and_mount_type_are_in_the_status(monkeypatch):
    mount = _mount()
    clock = [100.0]
    monkeypatch.setattr(
        "PiFinder.mount_client.control.time.monotonic", lambda: clock[0]
    )
    publish = mount.shared_state.set_mount_status
    mount.publish_status()
    status = publish.call_args.args[0]
    assert (status.target_ra_deg, status.target_dec_deg) == (None, None)
    assert status.mount_type == ""
    # A new target alone goes out at most every STATUS_POSITION_PERIOD_S:
    # a follow moves the target.
    mount.target_ra, mount.target_dec = 82.5, 22.0
    clock[0] += STATUS_POSITION_PERIOD_S / 2
    mount.publish_status()
    assert publish.call_count == 1
    clock[0] += STATUS_POSITION_PERIOD_S
    mount.publish_status()
    assert publish.call_count == 2
    status = publish.call_args.args[0]
    assert (status.target_ra_deg, status.target_dec_deg) == (82.5, 22.0)
    # A new mount type too.
    mount.mount_type = Mock(return_value="ALTAZ")
    clock[0] += 0.1
    mount.publish_status()
    assert publish.call_count == 3
    assert publish.call_args.args[0].mount_type == "ALTAZ"
    # And a new track rate.
    assert publish.call_args.args[0].track_rate == "sidereal"
    mount.track_rate = "lunar"
    clock[0] += 0.1
    mount.publish_status()
    assert publish.call_count == 4
    assert publish.call_args.args[0].track_rate == "lunar"


def test_full_status_fits_the_snapshot_slot():
    status = _status(
        error="Cannot unpark the mount, check the hand controller",
        error_count=12,
        parked=True,
        slew_rate="RATE_CENTERING",
        tracking_off=True,
        track_rate="sidereal",
        ra_deg=123.456789,
        dec_deg=-45.678912,
        target_ra_deg=234.567891,
        target_dec_deg=-56.789123,
        mount_type="EQ_FORK",
    )
    assert len(pickle.dumps(status)) < SLOT_SIZES["mount_status"]


def test_snapshot_slot():
    assert StateSnapshot().mount_status() is None
    status = _status()
    assert StateSnapshot({"mount_status": status}).mount_status() is status


def test_last_fault_is_in_the_status_until_a_good_init():
    mount = _mount()
    mount.warn("Mount not found")
    assert mount.console_queue.get_nowait() == ["WARNING", "Mount not found"]
    assert mount.mount_status().error == "Mount not found"
    mount.init_mount = Mock(return_value=True)
    mount.state = MountControlPhases.MOUNT_INIT_TELESCOPE
    for _step in mount._process_phase():
        pass
    assert mount.mount_status().error == ""


def test_failed_init_keeps_the_specific_fault():
    mount = _mount()
    mount.disconnect_mount = Mock(return_value=True)

    def fail(**_kwargs):
        mount._last_error = "No INDI server"
        return False

    mount.init_mount = fail
    mount.state = MountControlPhases.MOUNT_INIT_TELESCOPE
    for _step in mount._process_phase(retry_count=1, delay=0.0):
        pass
    assert mount.state == MountControlPhases.MOUNT_UNKNOWN
    assert mount.console_queue.get_nowait() == ["WARNING", "No INDI server"]
    assert mount.mount_status().error == "No INDI server"


@pytest.mark.parametrize(
    "distance, text",
    [
        (12.44, "12.4°"),
        (0.5, "30'"),
        (7.3 / 60, "7'"),
        (40 / 3600, "<1'"),
        (0.0, "<1'"),
    ],
)
def test_format_distance(distance, text):
    """No finer than the plate solve: whole arcminutes below one degree."""
    assert format_distance(distance) == text
