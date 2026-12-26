"""The events of the mount control for the telemetry."""

from unittest.mock import Mock

import pytest

from PiFinder.mount_client.control import MountControlPhases
from PiFinder.mount_client.events import KEEP, MountEvents, new_events
from PiFinder.types.mount import BUILD_DONE, BUILD_FAILED, BUILD_RUNNING

from tests.mount_client.test_mount_sync_setting import _indi, _run
from tests.mount_client.test_pointing_model_build import FakeMount, _build, _sky

pytestmark = pytest.mark.unit


def _events(mount) -> list:
    """The events in the shared state, as the telemetry reads them."""
    return mount.shared_state.set_mount_events.call_args.args[0]


def _kinds(mount) -> list:
    return [event["k"] for event in _events(mount)]


def _of_kind(mount, kind) -> list:
    return [event for event in _events(mount) if event["k"] == kind]


def test_the_list_keeps_the_last_events():
    events = MountEvents(Mock())
    for _i in range(KEEP + 5):
        events.add("goto")
    last = events._shared_state.set_mount_events.call_args.args[0]
    assert len(last) == KEEP
    assert last[-1]["n"] == events.count == KEEP + 5
    assert [e["n"] for e in new_events(last, KEEP + 3)] == [KEEP + 4, KEEP + 5]
    assert new_events(None, 0) == []


def test_a_held_arrow_gives_one_command():
    events = MountEvents(Mock())
    for name in ("motion_start", "motion_start", "motion_stop", "sync", "sync"):
        events.add_command(name)
    assert events.count == 4


def test_a_goto_has_the_target_and_the_position_that_was_sent():
    mount = FakeMount()
    mount.model_on = False
    mount._pointing_offset = (2.0, -1.0)
    ra, dec = _sky(mount, 120.0, 50.0)
    _run(mount._process_command({"type": "goto_target", "ra": ra, "dec": dec}))
    (goto,) = _of_kind(mount, "goto")
    assert (goto["ra"], goto["dec"]) == pytest.approx((ra, dec), abs=1e-4)
    sent = mount.gotos[-1]
    assert (goto["mount_ra"], goto["mount_dec"]) == pytest.approx(sent, abs=1e-4)
    assert goto["sent"] is True


def test_a_build_has_its_gotos_points_and_result():
    mount = FakeMount()
    _build(mount)
    mount.publish_status()
    assert len(_of_kind(mount, "goto")) == len(mount.gotos)
    assert len(_of_kind(mount, "point")) >= 6
    start, end = _of_kind(mount, "build")
    assert start["state"] == BUILD_RUNNING
    assert end["state"] == BUILD_DONE
    assert end["rms"] < 0.1
    assert end["solved"] >= 6
    # One result for each build.
    mount.publish_status()
    assert len(_of_kind(mount, "build")) == 2


def test_a_failed_build_has_its_reason():
    mount = FakeMount()
    solve, solves = mount.latest_solve, []

    def first_only():
        solves.append(solve())
        return solves[-1] if len(solves) == 1 else None

    mount.latest_solve = first_only
    _build(mount)
    mount.publish_status()
    end = _of_kind(mount, "build")[-1]
    assert end["state"] == BUILD_FAILED
    assert end["reason"]
    assert "fault" in _kinds(mount)


def test_no_event_has_a_position_of_the_observer():
    mount = FakeMount()
    _build(mount)
    mount.publish_status()
    allowed = {"n", "t", "k", "ra", "dec", "mount_ra", "mount_dec", "sent", "taken"}
    allowed |= {"name", "state", "reason", "solved", "rms", "text", "altaz"}
    for event in _events(mount):
        assert set(event) <= allowed


def test_the_status_has_the_reported_position_and_the_event_count():
    mount = FakeMount()
    mount.model_on = False
    mount._pointing_offset = (2.0, -1.0)
    mount.events.add("sync")
    status = mount.mount_status()
    assert (status.mount_ra_deg, status.mount_dec_deg) == (
        mount.current_ra,
        mount.current_dec,
    )
    assert status.ra_deg == pytest.approx(mount.current_ra - 2.0)
    assert status.event_count == mount.events.count
    assert not status.moving


def test_a_sync_has_the_position_before_it():
    mount = _indi(sync=True)
    before = mount.current_ra, mount.current_dec
    assert mount.sync_mount(98.0, 31.0)
    (sync,) = _of_kind(mount, "sync")
    assert (sync["ra"], sync["dec"]) == (98.0, 31.0)
    assert (sync["mount_ra"], sync["mount_dec"]) == before
    assert sync["sent"] is True


def test_a_failed_sync_is_an_event():
    mount = _indi(sync=True)
    mount.device = None
    assert not mount.sync_mount(98.0, 31.0)
    assert _of_kind(mount, "sync")[0]["sent"] is False


def test_a_failed_goto_of_a_build_is_a_fault():
    mount = _indi(sync=True)
    mount.state = MountControlPhases.MOUNT_MODEL_BUILD
    mount._slewing, mount._slew_failed = True, "Goto failed!"
    mount.check_slew_end()
    assert _of_kind(mount, "fault")[0]["text"] == "Goto failed!"


def test_the_info_has_the_sync_points_of_the_driver():
    mount = _indi(sync=True)
    mount._connected_at = 1.0
    assert mount.mount_info().alignment_points is None
    values = {"ALIGNMENT_POINTSET_SIZE": 7.0}
    mount.client.props["ALIGNMENT_POINTSET_SIZE"] = Mock(elements=values)
    assert mount.mount_info().alignment_points == 7


def test_the_delete_of_old_sync_points_is_an_event():
    mount = FakeMount()
    mount.clear_sync_points = lambda: 4
    mount.align(*mount.true_position())
    assert _of_kind(mount, "sync_points_deleted")[0]["points"] == 4
