"""The live mount status: the text lines, the publish rules and the
snapshot slot."""

from queue import Queue
from unittest.mock import Mock

import pytest

from PiFinder.mountcontrol_interface import (
    STATUS_HEARTBEAT_S,
    STATUS_POSITION_PERIOD_S,
    MountControlBase,
    MountControlPhases,
    angular_distance,
)
from PiFinder.state import SharedStateObj
from PiFinder.state_snapshot import StateSnapshot
from PiFinder.types.mount import (
    STATUS_MAX_AGE_S,
    SYNC_OFFSET_SHOW_DEG,
    MountStatus,
    format_distance,
    format_offset,
    needs_sync,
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


def test_publish_rules(monkeypatch):
    mount = _mount()
    clock = [100.0]
    monkeypatch.setattr("PiFinder.mountcontrol_interface.time.time", lambda: clock[0])
    publish = mount.shared_state.set_mount_status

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
    mount.target_ra, mount.target_dec = 10.0, 20.0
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
    monkeypatch.setattr("PiFinder.mountcontrol_interface.time.time", lambda: clock[0])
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


def test_sync_offset_follows_the_distance_publish_rule(monkeypatch):
    mount = _mount()
    clock = [100.0]
    monkeypatch.setattr("PiFinder.mountcontrol_interface.time.time", lambda: clock[0])
    publish = mount.shared_state.set_mount_status
    mount.state = MountControlPhases.MOUNT_TRACKING
    mount.current_ra, mount.current_dec = 10.0, 20.0
    mount.publish_status()
    assert publish.call_count == 1
    assert publish.call_args.args[0].sync_offset_deg is None
    # A solve 2° away: the offset shows at the next period, not at once.
    mount.latest_solve.return_value = (10.0, 22.0, clock[0])
    clock[0] += 0.2
    mount.publish_status()
    assert publish.call_count == 1
    clock[0] += 1.0
    mount.latest_solve.return_value = (10.0, 22.0, clock[0])
    mount.publish_status()
    assert publish.call_count == 2
    assert publish.call_args.args[0].sync_offset_deg == pytest.approx(2.0)
    # Each loop does not read the solve: at most once per period.
    calls = mount.latest_solve.call_count
    for _i in range(5):
        clock[0] += 0.1
        mount.publish_status()
    assert mount.latest_solve.call_count <= calls + 1


def _offset_status(offset, parked=False, phase="MOUNT_TRACKING"):
    return MountStatus(
        phase,
        "Tracking",
        None,
        0.25,
        "x",
        1000.0,
        parked=parked,
        sync_offset_deg=offset,
    )


def test_needs_sync():
    now = 1000.5
    assert needs_sync(_offset_status(SYNC_OFFSET_SHOW_DEG), now)
    assert needs_sync(_offset_status(12.0), now)
    assert not needs_sync(_offset_status(SYNC_OFFSET_SHOW_DEG - 0.01), now)
    assert not needs_sync(_offset_status(None), now)
    assert not needs_sync(_offset_status(5.0, parked=True), now)
    assert not needs_sync(_offset_status(5.0, phase="MOUNT_UNKNOWN"), now)
    assert not needs_sync(_offset_status(5.0), now + 60)
    assert not needs_sync(None, now)


@pytest.mark.parametrize(
    "offset, whole, text",
    [
        (2.34, False, "2.3°"),
        (9.9, False, "9.9°"),
        (9.96, False, "10°"),
        (23.4, False, "23°"),
        (140.0, False, "140°"),
        (2.34, True, "2°"),
    ],
)
def test_format_offset(offset, whole, text):
    assert format_offset(offset, whole) == text
