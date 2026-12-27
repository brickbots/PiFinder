"""RA rotation of the mount for the polar alignment, with a fake mount."""

import datetime
import inspect
from queue import Empty, Queue
from unittest.mock import Mock

import pytest

from PiFinder.mount_client import control as mountcontrol_interface
from PiFinder.mount_client import track_rates
from PiFinder.mount_client.control import (
    RA_ROTATION_STALE_S,
    MountControlBase,
    MountControlPhases,
    counterweight_up,
    plan_ra_rotation,
    plan_start_position,
    ra_rotation_room,
)
from PiFinder.state import Location, SharedStateObj
from PiFinder.types.mount import (
    PIER_EAST,
    PIER_WEST,
    ROTATION_DONE,
    ROTATION_FAILED,
    ROTATION_REFUSED,
    ROTATION_STALE,
    ROTATION_STOPPED,
    ROTATION_TIMEOUT,
    ROTATION_TURNING,
)

pytestmark = pytest.mark.unit

DT = datetime.datetime(2026, 11, 12, 22, 0, tzinfo=datetime.timezone.utc)
LAT = 50.85
LOCATION = Location(lat=LAT, lon=4.35, altitude=50.0, lock=True)
LST_DEG = mountcontrol_interface.local_sidereal_deg(DT, LOCATION.lon)


class RotatingMount(MountControlBase):
    """A mount at hour angle 30° west and declination +30°. It can turn
    more than 30° to the west and not 30° to the east."""

    def __init__(self, hour_angle=30.0, location=LOCATION):
        shared_state = Mock(spec=SharedStateObj)
        shared_state.datetime.return_value = DT
        shared_state.location.return_value = location
        shared_state.solution.return_value = None
        super().__init__(Queue(), Queue(), shared_state)
        self.start_motion = Mock(return_value=True)
        self.stop_motion = Mock(return_value=True)
        self.stop_mount = Mock(return_value=True)
        self.restore_slew_rate = Mock()
        self.notify = Mock()
        self.slewing = False
        self.altaz = False
        self.pier = ""
        self.state = MountControlPhases.MOUNT_TRACKING
        self.current_ra = (LST_DEG - hour_angle) % 360.0
        self.current_dec = 30.0

    def is_slewing(self) -> bool:
        return self.slewing

    def driver_altaz(self) -> bool:
        return self.altaz

    def pier_side(self) -> str:
        return self.pier

    def command(self, command: dict) -> None:
        for _step in self._process_command(command):
            pass

    def turn(self, degrees_east: float, now: float) -> None:
        """The mount reports a new position, then the main loop checks."""
        self.mount_current_position(self.current_ra + degrees_east, self.current_dec)
        self._last_position_time = now
        self.check_motion_timeout(now)

    def warnings(self) -> list:
        texts = []
        while not self.console_queue.empty():
            texts.append(self.console_queue.get_nowait()[1])
        return texts


def rotate(mount: RotatingMount, angle_deg: float, rotation_id: int = 7) -> float:
    """Send the command. Return the start time of the rotation."""
    mount.command({"type": "rotate_ra", "angle_deg": angle_deg, "id": rotation_id})
    return mount._motion_started


# Item 1: the sender chooses the direction, the mount executes it.


@pytest.mark.parametrize(
    "hour_angle, angle_deg, east",
    [(30.0, -20.0, -1.0), (70.0, 20.0, 1.0), (-70.0, -20.0, -1.0), (-30.0, 20.0, 1.0)],
)
def test_rotation_turns_in_the_direction_of_the_sign(hour_angle, angle_deg, east):
    mount = RotatingMount(hour_angle)
    started = rotate(mount, angle_deg)
    assert mount.state == MountControlPhases.MOUNT_RA_ROTATION
    assert mount.start_motion.call_args.args == (0.0, east)
    assert mount.start_motion.call_args.kwargs == {"fastest": True}
    assert mount.status_text() == "Turning RA"
    assert mount.mount_status().rotation == ROTATION_TURNING
    assert mount.mount_status().rotation_id == 7

    mount.turn(10.0 * east, started + 1)
    assert mount.state == MountControlPhases.MOUNT_RA_ROTATION
    mount.stop_motion.assert_not_called()

    mount.turn(10.5 * east, started + 2)
    mount.stop_motion.assert_called_once()
    mount.start_motion.assert_called_once()


def test_second_rotation_keeps_the_direction_of_the_command():
    """After the first turn the mount is nearer to a limit. The mount does
    not choose a new direction: it turns as the command says, or refuses."""
    mount = RotatingMount(30.0)
    for _turn in range(2):
        started = rotate(mount, -20.0)
        assert mount.start_motion.call_args.args == (0.0, -1.0)
        mount.turn(-20.5, started + 1)
        mount.check_motion_timeout(started + 4)
        assert mount.mount_status().rotation == ROTATION_DONE
    # Hour angle 71°: a third turn to the west has no room.
    rotate(mount, -20.0)
    assert mount.mount_status().rotation == ROTATION_REFUSED
    assert mount.start_motion.call_count == 2


# Item 2: the limits of the sequence.


def test_room_stops_at_the_meridian_and_at_the_hour_angle_limit():
    east, west = ra_rotation_room(30.0, 30.0, LAT)
    assert east == pytest.approx(27.0)  # to 3° before the meridian
    assert west == pytest.approx(55.0)  # to hour angle 85°
    east, west = ra_rotation_room(-30.0, 30.0, LAT)
    assert (east, west) == (pytest.approx(55.0), pytest.approx(27.0))
    assert ra_rotation_room(100.0, 30.0, LAT) == (0.0, 0.0)


def test_room_stops_at_the_altitude_limit():
    # At declination -10° the altitude is 15° at hour angle 50.7°.
    _east, west = ra_rotation_room(30.0, -10.0, LAT)
    assert west == pytest.approx(20.7, abs=0.1)
    # Declination -30° never reaches 15° at this latitude.
    assert ra_rotation_room(0.0, -30.0, LAT) == (0.0, 0.0)
    # The same sky from a southern site.
    _east, west = ra_rotation_room(30.0, 10.0, -LAT)
    assert west == pytest.approx(20.7, abs=0.1)


@pytest.mark.parametrize(
    "hour_angle, lat, dec, expected",
    [
        (30.0, LAT, 30.0, -21.5),  # no room toward the meridian: turn away
        (-30.0, LAT, 30.0, 21.5),
        (70.0, LAT, 30.0, 27.5),  # toward the meridian
        (-70.0, LAT, 30.0, -27.5),
        (40.0, LAT, 30.0, 12.5),  # both fit: toward the meridian, higher
        (70.0, -33.0, -30.0, 27.5),  # southern site
        (100.0, LAT, 30.0, None),
        (-100.0, LAT, 30.0, None),
        (150.0, LAT, 30.0, None),
        (30.0, LAT, -10.0, None),  # too low at the end of the turn
    ],
)
def test_plan_for_two_rotations(hour_angle, lat, dec, expected):
    step = plan_ra_rotation(hour_angle, dec, lat, 30.0, 2, 10.0)
    if expected is None:
        assert step is None
        return
    assert step == pytest.approx(expected)
    # The two rotations and the overshoot stay inside the limits.
    end = hour_angle - 2 * step
    assert abs(end) <= mountcontrol_interface.RA_ROTATION_MAX_HA_DEG
    assert end * hour_angle > 0


@pytest.mark.parametrize("hour_angle, angle_deg", [(30.0, 30.0), (45.0, -45.0)])
def test_unsafe_rotation_is_refused(hour_angle, angle_deg):
    # East 30° from 30° crosses the meridian. West 45° from 45° passes
    # hour angle 85°.
    mount = RotatingMount(hour_angle)
    rotate(mount, angle_deg)
    mount.start_motion.assert_not_called()
    assert mount.state == MountControlPhases.MOUNT_TRACKING
    assert mount.warnings() == ["No room to turn: aim higher"]
    status = mount.mount_status()
    assert (status.rotation_id, status.rotation) == (7, ROTATION_REFUSED)


def test_rotation_needs_position_and_site():
    mount = RotatingMount()
    mount.current_ra = None
    rotate(mount, -20.0)
    assert mount.warnings() == ["No mount position: wait"]

    no_lock = Location(lat=LAT, lon=4.35, altitude=50.0, lock=False)
    mount = RotatingMount(location=no_lock)
    rotate(mount, -20.0)
    assert mount.warnings() == ["Wait for GPS lock"]
    mount.start_motion.assert_not_called()


# The pier side of a German equatorial mount.

MAX_HA = mountcontrol_interface.RA_ROTATION_MAX_HA_DEG


@pytest.mark.parametrize(
    "hour_angle, pier, up",
    [
        (30.0, PIER_EAST, False),
        (-30.0, PIER_WEST, False),
        (30.0, PIER_WEST, True),
        (-30.0, PIER_EAST, True),
        (0.0, PIER_WEST, False),
        (0.0, PIER_EAST, False),
        (30.0, "", False),
        (-30.0, "", False),
    ],
)
def test_counterweight_up_follows_the_indi_pier_side(hour_angle, pier, up):
    """PIER_WEST points east of the meridian (hour angle below 0) and
    PIER_EAST west of it with the counterweight down."""
    assert counterweight_up(hour_angle, pier) is up


@pytest.mark.parametrize("lat, dec", [(LAT, 30.0), (-LAT, -30.0)])
def test_room_with_the_counterweight_down_is_the_hour_angle_rule(lat, dec):
    """The normal pier side gives the room of an unknown pier side, in both
    hemispheres."""
    assert ra_rotation_room(30.0, dec, lat, pier_side=PIER_EAST) == (
        ra_rotation_room(30.0, dec, lat)
    )
    assert ra_rotation_room(-30.0, dec, lat, pier_side=PIER_WEST) == (
        ra_rotation_room(-30.0, dec, lat)
    )
    assert ra_rotation_room(30.0, dec, lat) == (
        pytest.approx(27.0),
        pytest.approx(MAX_HA - 30.0),
    )


@pytest.mark.parametrize("lat, dec", [(LAT, 30.0), (-LAT, -30.0)])
def test_room_with_the_counterweight_up_is_only_toward_the_meridian(lat, dec):
    """West of the meridian on PIER_WEST, or east of it on PIER_EAST: a turn
    away from the meridian lifts the counterweight more. Only the turn
    toward the meridian has room, to 3° before it."""
    assert ra_rotation_room(30.0, dec, lat, pier_side=PIER_WEST) == (
        pytest.approx(27.0),
        0.0,
    )
    assert ra_rotation_room(-30.0, dec, lat, pier_side=PIER_EAST) == (
        0.0,
        pytest.approx(27.0),
    )


def test_room_on_the_meridian_follows_the_pier_side():
    """On the meridian the turn away from the pier side goes toward the
    counterweight-down side."""
    east, west = ra_rotation_room(0.0, 30.0, LAT, pier_side=PIER_WEST)
    assert (east, west) == (pytest.approx(MAX_HA), 0.0)
    east, west = ra_rotation_room(0.0, 30.0, LAT, pier_side=PIER_EAST)
    assert (east, west) == (0.0, pytest.approx(MAX_HA))
    assert ra_rotation_room(0.0, 30.0, LAT) == (0.0, pytest.approx(MAX_HA))


@pytest.mark.parametrize(
    "hour_angle, lat, dec, pier, expected",
    [
        # Counterweight down: the plan of an unknown pier side.
        (30.0, LAT, 30.0, PIER_EAST, -21.5),
        (-30.0, LAT, 30.0, PIER_WEST, 21.5),
        (70.0, -33.0, -30.0, PIER_EAST, 27.5),
        (-70.0, -33.0, -30.0, PIER_WEST, -27.5),
        # Counterweight up: toward the meridian only.
        (10.0, LAT, 30.0, PIER_WEST, None),
        (-10.0, LAT, 30.0, PIER_EAST, None),
        (30.0, LAT, 30.0, PIER_WEST, None),
        (40.0, LAT, 30.0, PIER_WEST, 12.5),
        (-40.0, LAT, 30.0, PIER_EAST, -12.5),
        (10.0, -33.0, -30.0, PIER_WEST, None),
        (40.0, -33.0, -30.0, PIER_WEST, 12.5),
        (-40.0, -33.0, -30.0, PIER_EAST, -12.5),
    ],
)
def test_plan_with_the_pier_side(hour_angle, lat, dec, pier, expected):
    step = plan_ra_rotation(hour_angle, dec, lat, 30.0, 2, 10.0, pier_side=pier)
    if expected is None:
        assert step is None
        return
    assert step == pytest.approx(expected)
    # The end of both turns is on the same side of the meridian.
    end = hour_angle - 2 * step
    assert end * hour_angle > 0


@pytest.mark.parametrize(
    "location", [LOCATION, Location(lat=-LAT, lon=4.35, altitude=50.0, lock=True)]
)
def test_counterweight_up_refuses_a_turn_away_from_the_meridian(location):
    """Hour angle 30° west on PIER_WEST: a turn to the west is refused. A
    turn to the east, toward the meridian, has room for 20°."""
    mount = RotatingMount(location=location)
    if location.lat < 0:
        mount.current_dec = -30.0
    mount.pier = PIER_WEST
    rotate(mount, -20.0)
    mount.start_motion.assert_not_called()
    assert mount.warnings() == ["Flip sides: press 5"]
    assert mount.mount_status().rotation == ROTATION_REFUSED

    rotate(mount, 20.0)
    assert mount.start_motion.call_args.args == (0.0, 1.0)
    assert mount.mount_status().rotation == ROTATION_TURNING


def test_counterweight_up_east_of_the_meridian():
    mount = RotatingMount(hour_angle=-30.0)
    mount.pier = PIER_EAST
    rotate(mount, 20.0)
    mount.start_motion.assert_not_called()
    assert mount.warnings() == ["Flip sides: press 5"]
    rotate(mount, -20.0)
    assert mount.start_motion.call_args.args == (0.0, -1.0)


@pytest.mark.parametrize("pier", ["", PIER_EAST])
def test_turn_away_from_the_meridian_with_the_counterweight_down(pier):
    mount = RotatingMount()
    mount.pier = pier
    rotate(mount, -20.0)
    assert mount.start_motion.call_args.args == (0.0, -1.0)
    assert mount.mount_status().pier_side == pier


# Item 3: no rotation during a goto, and every exit stops the motion.


def test_rotation_is_refused_during_a_goto():
    mount = RotatingMount()
    mount.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE
    rotate(mount, -20.0)
    assert mount.state == MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE

    mount = RotatingMount()
    mount.slewing = True
    rotate(mount, -20.0)
    assert mount.warnings() == ["Mount slewing: wait"]
    mount.start_motion.assert_not_called()
    assert mount.mount_status().rotation == ROTATION_REFUSED


def test_phase_change_stops_the_rotation():
    mount = RotatingMount()
    started = rotate(mount, -20.0)
    # A mount event changes the phase during the rotation.
    mount.state = MountControlPhases.MOUNT_STOPPED
    mount.check_motion_timeout(started + 0.1)
    mount.stop_motion.assert_called_once()
    assert mount._rotation is None and mount._motion_started is None
    assert mount.state == MountControlPhases.MOUNT_STOPPED
    assert mount.mount_status().rotation == ROTATION_STOPPED


@pytest.mark.parametrize(
    "command",
    [
        {"type": "stop_movement"},
        {"type": "motion_stop"},
        {"type": "motion_start", "north": 1.0, "east": 0.0},
        {"type": "goto_target", "ra": 10.0, "dec": 20.0},
    ],
)
def test_any_command_stops_the_rotation(command):
    mount = RotatingMount()
    mount.move_mount_to_target = Mock(return_value=True)
    rotate(mount, -20.0)
    mount.command(command)
    assert mount.stop_motion.call_count >= 1
    assert mount._rotation is None
    assert mount.mount_status().rotation == ROTATION_STOPPED


def test_slow_rotation_stops_on_the_timeout():
    mount = RotatingMount()
    started = rotate(mount, -20.0)
    end = started + mountcontrol_interface.RA_ROTATION_TIMEOUT_S + 1
    mount.turn(-1.0, end)
    mount.stop_motion.assert_called_once()
    assert mount.warnings() == ["Rotation too slow"]
    assert mount.mount_status().rotation == ROTATION_TIMEOUT


def test_rotation_stops_without_new_positions():
    mount = RotatingMount()
    started = rotate(mount, -20.0)
    mount.turn(-1.0, started + 1)
    mount.check_motion_timeout(started + 3)
    mount.stop_motion.assert_not_called()
    mount.check_motion_timeout(started + 1 + 3.1)
    mount.stop_motion.assert_called_once()
    assert mount.warnings() == ["No mount position"]
    assert mount.mount_status().rotation == ROTATION_STALE


def test_rotation_stops_when_the_mount_turns_the_wrong_way():
    mount = RotatingMount()
    started = rotate(mount, -20.0)
    mount.turn(2.5, started + 1)
    mount.stop_motion.assert_called_once()
    assert mount.warnings() == ["Wrong RA direction"]
    assert mount.mount_status().rotation == ROTATION_FAILED


def test_failed_stop_aborts_the_mount():
    mount = RotatingMount()
    mount.stop_motion.return_value = False
    started = rotate(mount, -20.0)
    mount.turn(-20.5, started + 1)
    mount.stop_mount.assert_called_once()
    assert mount.warnings() == ["Move not stopped!"]
    assert mount.mount_status().rotation == ROTATION_FAILED


# The slew rate from before the rotation.


def _done(mount, started):
    mount.turn(-20.5, started + 1)
    mount.check_motion_timeout(started + 4)


def _stopped(mount, started):
    mount.command({"type": "stop_movement"})


def _slow(mount, started):
    mount.turn(-1.0, started + mountcontrol_interface.RA_ROTATION_TIMEOUT_S + 1)


def _stale(mount, started):
    mount.turn(-1.0, started + 1)
    mount.check_motion_timeout(started + 1 + RA_ROTATION_STALE_S + 0.1)


def _wrong_way(mount, started):
    mount.turn(2.5, started + 1)


def _not_still(mount, started):
    mount.turn(-20.5, started + 1)
    now = started + 1
    while mount._rotation is not None and now < started + 60:
        now += 1.0
        mount.turn(-0.1, now)


def _phase_change(mount, started):
    mount.state = MountControlPhases.MOUNT_STOPPED
    mount.check_motion_timeout(started + 0.1)


@pytest.mark.parametrize(
    "end, result",
    [
        (_done, ROTATION_DONE),
        (_stopped, ROTATION_STOPPED),
        (_slow, ROTATION_TIMEOUT),
        (_stale, ROTATION_STALE),
        (_wrong_way, ROTATION_FAILED),
        (_not_still, ROTATION_TIMEOUT),
        (_phase_change, ROTATION_STOPPED),
    ],
)
def test_every_end_of_the_rotation_restores_the_slew_rate(end, result):
    mount = RotatingMount()
    started = rotate(mount, -20.0)
    mount.restore_slew_rate.assert_not_called()
    end(mount, started)
    assert mount.mount_status().rotation == result
    mount.restore_slew_rate.assert_called_once()


def test_failed_start_restores_the_slew_rate():
    """start_motion can set the fastest rate before the move fails."""
    mount = RotatingMount()
    mount.start_motion.return_value = False
    rotate(mount, -20.0)
    assert mount.mount_status().rotation == ROTATION_FAILED
    mount.restore_slew_rate.assert_called_once()


def test_refused_rotation_does_not_touch_the_slew_rate():
    mount = RotatingMount()
    mount.altaz = True
    rotate(mount, -20.0)
    assert mount.mount_status().rotation == ROTATION_REFUSED
    mount.restore_slew_rate.assert_not_called()


# Item 5: the result, the phase after the rotation and the wait until still.


def test_done_only_when_the_mount_is_still():
    mount = RotatingMount()
    started = rotate(mount, -20.0)
    mount.turn(-20.5, started + 1)
    assert mount.mount_status().rotation == ROTATION_TURNING
    # The mount still moves after the stop: the wait starts again.
    mount.turn(-0.5, started + 2.5)
    mount.check_motion_timeout(started + 4)
    assert mount.mount_status().rotation == ROTATION_TURNING
    mount.check_motion_timeout(started + 4.6)
    assert mount.mount_status().rotation == ROTATION_DONE
    assert mount.state == MountControlPhases.MOUNT_TRACKING
    mount.stop_motion.assert_called_once()
    mount.stop_mount.assert_not_called()


def test_mount_that_never_stands_still_is_aborted():
    mount = RotatingMount()
    started = rotate(mount, -20.0)
    mount.turn(-20.5, started + 1)
    # Half a second off the limit, so float rounding cannot decide the step.
    now = started + 1.5
    while mount._rotation is not None and now < started + 60:
        now += 1.0
        mount.turn(-0.1, now)
    assert now == pytest.approx(
        started + 1.5 + mountcontrol_interface.RA_ROTATION_STILL_TIMEOUT_S
    )
    mount.stop_mount.assert_called_once()
    assert mount.warnings() == ["Mount not still"]
    assert mount.mount_status().rotation == ROTATION_TIMEOUT


@pytest.mark.parametrize(
    "previous, expected",
    [
        (MountControlPhases.MOUNT_STOPPED, MountControlPhases.MOUNT_STOPPED),
        (MountControlPhases.MOUNT_TRACKING, MountControlPhases.MOUNT_TRACKING),
        (
            MountControlPhases.MOUNT_DRIFT_COMPENSATION,
            MountControlPhases.MOUNT_TRACKING,
        ),
    ],
)
def test_phase_after_the_rotation(previous, expected):
    mount = RotatingMount()
    mount.state = previous
    started = rotate(mount, -20.0)
    mount.turn(-20.5, started + 1)
    mount.check_motion_timeout(started + 4)
    assert mount.state == expected


def test_failed_start_is_reported():
    mount = RotatingMount()
    mount.start_motion.return_value = False
    rotate(mount, -20.0)
    assert mount.state == MountControlPhases.MOUNT_TRACKING
    assert mount.warnings() == ["Mount did not move!"]
    assert mount.mount_status().rotation == ROTATION_FAILED


def test_status_carries_the_position_and_the_rotation():
    mount = RotatingMount()
    mount.shared_state.set_mount_status = Mock()
    mount.publish_status()
    rotate(mount, -20.0, rotation_id=42)
    mount.publish_status()
    status = mount.shared_state.set_mount_status.call_args.args[0]
    assert (status.rotation_id, status.rotation) == (42, ROTATION_TURNING)
    assert status.ra_deg == mount.current_ra and status.dec_deg == 30.0
    mount.command({"type": "stop_movement"})
    mount.publish_status()
    status = mount.shared_state.set_mount_status.call_args.args[0]
    assert (status.rotation_id, status.rotation) == (42, ROTATION_STOPPED)


# Item 6: the mount type.


def test_altaz_mount_is_refused():
    mount = RotatingMount()
    mount.altaz = True
    rotate(mount, -20.0)
    mount.start_motion.assert_not_called()
    assert mount.warnings() == ["Alt-az mount: turn by hand"]
    assert mount.mount_status().altaz is True
    assert mount.mount_status().rotation == ROTATION_REFUSED


def test_parked_mount_is_refused():
    mount = RotatingMount()
    mount._parked = True
    rotate(mount, -20.0)
    mount.start_motion.assert_not_called()
    assert mount.warnings() == ["Mount parked: unpark first"]
    assert mount.mount_status().rotation == ROTATION_REFUSED


@pytest.mark.parametrize("limit, turns", [(None, True), (30.0, True), (45.0, False)])
def test_rotation_keeps_the_altitude_limit(limit, turns):
    """A turn of 20° to the west and the overshoot end at hour angle 56°,
    altitude 43.9°. The ends must be above the altitude limit."""
    mount = RotatingMount()
    mount.altitude_limit = Mock(return_value=limit)
    rotate(mount, -20.0)
    assert mount.start_motion.called is turns
    if not turns:
        assert mount.warnings() == ["No room to turn: aim higher"]
        assert mount.mount_status().rotation == ROTATION_REFUSED


def test_room_with_a_higher_altitude_limit():
    # At declination +30° the altitude is 30° at hour angle 78.1°.
    _east, west = ra_rotation_room(30.0, 30.0, LAT, min_alt_deg=30.0)
    assert west == pytest.approx(48.1, abs=0.1)


def test_stop_drops_a_waiting_rotation():
    """The polar alignment sends a stop when the mount process does not
    answer a rotate_ra command (mount lost, no answer). When the mount
    process reads its queue again, it runs the stop and never the
    rotation."""
    mount = RotatingMount()
    mount.mount_queue.put({"type": "rotate_ra", "angle_deg": -20.0, "id": 1})
    mount.mount_queue.put({"type": "stop_movement"})
    assert mount._take_urgent() == {"type": "stop_movement"}
    assert not mount._pending
    with pytest.raises(Empty):
        mount._next_command()


# The GoTo start of the polar alignment.


@pytest.mark.parametrize(
    "lat, hour_angle, expected",
    [
        (LAT, -30.0, (-75.0, 82.0)),  # east of the meridian: stay east
        (LAT, 10.0, (75.0, 82.0)),
        (34.0, 0.0, (75.0, 82.0)),  # on the meridian: west
        (-33.0, -50.0, (-75.0, -82.0)),  # southern site
    ],
)
def test_start_is_8_degrees_from_the_pole_with_room(lat, hour_angle, expected):
    start = plan_start_position(lat, hour_angle, 30.0, 2, 11.0)
    assert start == pytest.approx(expected)
    # Two full turns toward the meridian have room from there.
    step = plan_ra_rotation(start[0], start[1], lat, 30.0, 2, 11.0)
    assert step is not None and abs(step) == pytest.approx(30.0)
    assert (step > 0) == (start[0] > 0)  # east turns from the west side


@pytest.mark.parametrize("lat", [5.0, 12.0, 20.0, -8.0, 70.0, 89.0])
@pytest.mark.parametrize("min_alt", [15.0, 30.0])
def test_start_has_room_at_every_latitude(lat, min_alt):
    """Near the equator the pole is low. The start then is farther from
    the pole, but the turns have room inside the limits."""
    start = plan_start_position(lat, 20.0, 30.0, 2, 11.0, min_alt)
    assert start is not None
    step = plan_ra_rotation(start[0], start[1], lat, 30.0, 2, 11.0, min_alt)
    assert step is not None and abs(step) >= 11.0


def test_no_start_without_room():
    assert plan_start_position(LAT, 0.0, 30.0, 2, 11.0, 89.0) is None


# Item 7: the names of the attributes.

# The fake mount replaces these methods with mocks on purpose.
FAKE_METHODS = {
    "start_motion",
    "stop_motion",
    "stop_mount",
    "restore_slew_rate",
    "notify",
}


def test_attributes_do_not_hide_methods():
    """An attribute of the mount must not have the name of a method. A merge
    can add a method with the name of an attribute and show no conflict. The
    attribute then replaces the method, and a call to it fails with a
    TypeError. The satellite follow had a method _position_time, and the RA
    rotation had an attribute with the same name."""
    mount = RotatingMount()
    started = rotate(mount, -20.0)
    mount.turn(-20.5, started + 1)
    mount.check_motion_timeout(started + 4)
    assert mount.mount_status().rotation == ROTATION_DONE
    hidden = []
    for name in vars(mount):
        member = inspect.getattr_static(MountControlBase, name, None)
        if name not in FAKE_METHODS and (
            callable(member) or isinstance(member, property)
        ):
            hidden.append(name)
    assert hidden == []


# Tracking off: the mount tracks during the RA rotations.


def _untracked(mount: RotatingMount) -> RotatingMount:
    """The tracking setting off. The calls of set_tracking and start_motion
    go to mount.calls in their order."""
    mount.calls = []
    mount.tracking_enabled = Mock(return_value=False)
    mount.can_set_tracking = Mock(return_value=True)
    mount.set_tracking = Mock(
        side_effect=lambda on: mount.calls.append(("tracking", on)) or True
    )
    mount.start_motion = Mock(
        side_effect=lambda *a, **k: mount.calls.append(("motion", a)) or True
    )
    mount.mount_connected = Mock(return_value=True)
    mount.slew_active = lambda: mount._rotation is not None
    return mount


def _rotation_done(mount: RotatingMount, angle_deg: float = -10.0) -> None:
    """A rotation that ends with the mount still, with the main loop
    checks."""
    started = rotate(mount, angle_deg)
    mount.check_tracking()
    mount.turn(angle_deg - 0.5, started + 1)
    mount.check_motion_timeout(started + 4)
    assert mount.mount_status().rotation == ROTATION_DONE
    mount.check_tracking()


def test_tracking_off_turns_tracking_on_before_the_rotation():
    mount = _untracked(RotatingMount())
    rotate(mount, -10.0)
    assert mount.calls == [("tracking", True), ("motion", (0.0, -1.0))]
    mount.notify.assert_called_with("Tracking on")
    assert mount._rotation_tracking


def test_tracking_stays_on_between_the_rotations():
    mount = _untracked(RotatingMount())
    _rotation_done(mount)
    # The end of the move does not stop the tracking.
    assert ("tracking", False) not in mount.calls
    mount.state = MountControlPhases.MOUNT_TRACKING
    assert mount.status_text() == "Tracking"
    _rotation_done(mount)
    assert [c for c in mount.calls if c[0] == "tracking"] == [("tracking", True)]
    mount.notify.assert_called_once_with("Tracking on")
    # The end of the polar alignment applies the setting again.
    mount.command({"type": "end_rotation_tracking"})
    assert mount.calls[-1] == ("tracking", False)
    assert not mount._rotation_tracking
    mount.command({"type": "end_rotation_tracking"})
    assert mount.calls.count(("tracking", False)) == 1
    assert mount.status_text() == "No tracking"


def test_a_stop_ends_the_tracking_for_the_rotations():
    mount = _untracked(RotatingMount())
    rotate(mount, -10.0)
    mount.command({"type": "stop_movement"})
    assert mount.mount_status().rotation == ROTATION_STOPPED
    mount.stop_mount.assert_called_once()
    assert mount.calls[-1] == ("tracking", False)
    assert not mount._rotation_tracking


def test_a_park_ends_the_tracking_for_the_rotations():
    """The park stops the tracking. The unpark applies the setting."""
    mount = _untracked(RotatingMount())
    _rotation_done(mount)
    mount.park_mount = Mock(return_value=True)
    mount.command({"type": "park"})
    assert not mount._rotation_tracking
    assert ("tracking", False) not in mount.calls


def test_a_disconnect_or_a_connect_ends_the_tracking_for_the_rotations():
    mount = _untracked(RotatingMount())
    _rotation_done(mount)
    mount.mount_connected.return_value = False
    mount.check_tracking()
    assert not mount._rotation_tracking
    assert ("tracking", False) not in mount.calls

    mount = _untracked(RotatingMount())
    _rotation_done(mount)
    mount.state = MountControlPhases.MOUNT_INIT_TELESCOPE
    mount.init_mount = Mock(return_value=True)
    for _step in mount._process_phase():
        pass
    assert not mount._rotation_tracking


def test_a_tracking_setting_change_ends_the_tracking_for_the_rotations():
    mount = _untracked(RotatingMount())
    _rotation_done(mount)
    mount.apply_tracking = Mock(return_value=True)
    mount.tracking_enabled.return_value = True
    mount.tracking_setting_changed()
    mount.apply_tracking.assert_called_once()
    assert not mount._rotation_tracking
    mount.command({"type": "end_rotation_tracking"})
    assert ("tracking", False) not in mount.calls


def _with_rates(mount: RotatingMount, reported=None) -> RotatingMount:
    """apply_track_rate goes to mount.calls. The mount reports the track
    rate ``reported`` (None: no report)."""
    mount.apply_track_rate = Mock(
        side_effect=lambda rate: mount.calls.append(("rate", rate)) or True
    )
    mount.reported_track_rate = Mock(return_value=reported)
    return mount


def test_the_rotations_track_at_the_sidereal_rate():
    """A stored lunar rate stays stored: the mount tracks at the sidereal
    rate for the rotations, and the status shows no lunar rate."""
    mount = _with_rates(_untracked(RotatingMount()))
    mount.track_rate = track_rates.LUNAR
    rotate(mount, -10.0)
    assert mount.calls == [
        ("tracking", True),
        ("rate", track_rates.SIDEREAL),
        ("motion", (0.0, -1.0)),
    ]
    assert mount.track_rate == track_rates.LUNAR
    _rotation_done(mount)
    mount.state = MountControlPhases.MOUNT_TRACKING
    assert mount.status_text() == "Tracking"
    # The INDI device shows that the mount tracks, at the sidereal rate.
    status = mount.mount_status()
    assert not status.tracking_off
    assert status.track_rate == track_rates.SIDEREAL
    assert mount.calls.count(("rate", track_rates.SIDEREAL)) == 1
    mount.command({"type": "end_rotation_tracking"})
    assert mount.calls[-1] == ("tracking", False)
    assert mount.track_rate == track_rates.LUNAR
    status = mount.mount_status()
    assert status.tracking_off
    assert status.track_rate == track_rates.LUNAR


def test_a_mount_at_the_sidereal_rate_gets_no_rate():
    mount = _with_rates(_untracked(RotatingMount()), reported=track_rates.SIDEREAL)
    rotate(mount, -10.0)
    assert mount.calls == [("tracking", True), ("motion", (0.0, -1.0))]


def test_tracking_on_setting_sends_no_extra_commands():
    mount = _untracked(RotatingMount())
    mount.tracking_enabled.return_value = True
    _rotation_done(mount)
    mount.command({"type": "end_rotation_tracking"})
    assert [c for c in mount.calls if c[0] == "tracking"] == []
    assert not mount._rotation_tracking


def test_a_rotation_without_position_reports_ends_after_the_stale_time(
    monkeypatch,
):
    """The position time and the rotation clock are both monotonic. The
    wall clock has another base and does not count."""
    clock = {"monotonic": 1000.0, "wall": 1.8e9}
    monkeypatch.setattr(
        mountcontrol_interface.time, "monotonic", lambda: clock["monotonic"]
    )
    monkeypatch.setattr(mountcontrol_interface.time, "time", lambda: clock["wall"])
    mount = RotatingMount()
    started = rotate(mount, -20.0)
    assert started == 1000.0
    clock["monotonic"] += 1.0
    clock["wall"] += 1.0
    mount.mount_current_position(mount.current_ra - 5.0, mount.current_dec)
    mount.check_motion_timeout(1001.0 + RA_ROTATION_STALE_S - 0.1)
    assert mount.mount_status().rotation == ROTATION_TURNING
    mount.check_motion_timeout(1001.0 + RA_ROTATION_STALE_S + 0.1)
    assert mount.mount_status().rotation == ROTATION_STALE
    mount.stop_motion.assert_called_once()
    assert "No mount position" in mount.warnings()
