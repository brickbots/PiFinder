"""The pointing model in the mount control: the build, the gotos with the
model, and the setting. The mount here has a tilt and a cone error."""

import datetime
import json
import math
import time
from dataclasses import replace
from pathlib import Path
from queue import Queue
from unittest.mock import Mock

import pytest

from PiFinder.ui import menu_structure
from PiFinder.ui.point_model import UIPointModel
from PiFinder.types.mount import (
    BUILD_DONE,
    BUILD_FAILED,
    BUILD_RUNNING,
    BUILD_STOPPED,
    ModelBuild,
    format_distance,
)
from PiFinder.mount_client import track_rates
from PiFinder.mount_client import learning_model as lm
from PiFinder.mount_client import pointing_model as pm
from PiFinder.mount_client import settings as mount_settings
from PiFinder.mount_client.control import MountControlBase, MountControlPhases
from PiFinder.mount_client.control_indi import MountControlIndi
from PiFinder.mount_client.report import report_sections
from PiFinder.mount_client.settings import MountSettings
from PiFinder.mount_client.target_follow import angular_distance
from PiFinder.state import SharedStateObj

from tests.mount_client.test_mount_tracking import DRIVER, Client

pytestmark = pytest.mark.unit

ROOT = Path(__file__).parents[3]
NOW = datetime.datetime(2026, 12, 22, 20, 0, tzinfo=datetime.timezone.utc)
TRUTH = pm.PointingModel(True, 35.0, 2.0, 1.2, -0.7, 0.6)
PHASES = MountControlPhases


class FakeMount(MountControlBase):
    """A mount with the errors ``truth``. A goto ends at once at the position
    that it gets. A plate solve shows where the telescope then points."""

    def __init__(self, truth=TRUTH, mount_type="ALTAZ", start=(200.0, 40.0), lat=51.0):
        shared_state = Mock(spec=SharedStateObj)
        shared_state.location.return_value = Mock(lock=True, lat=lat, lon=4.0)
        shared_state.datetime.return_value = NOW
        super().__init__(Queue(), Queue(), shared_state)
        self.truth, self.type, self.model_on = truth, mount_type, True
        self.notify = Mock()
        self.sync_mount = Mock(return_value=True)
        self.zero_syncs: list = []
        self.takes_sync = True
        self.init_mount = Mock(return_value=True)
        self.refine_solve_timeout_s = 0.0
        self.clouds = lambda az, alt: False
        self.gotos: list = []
        self.sky_places: list = []
        self._clock = time.monotonic() + 3600.0
        self.side = 1
        self.state = PHASES.MOUNT_TRACKING
        frame = self._true_frame()
        self.current_ra, self.current_dec = frame.to_radec(*truth.to_mount(*start))

    def _true_frame(self):
        """The frame of the real axes. The driver can report another type."""
        return replace(self._mount_frame(), altaz=self.truth.altaz)

    def pointing_model_enabled(self):
        return self.model_on

    def sync_enabled(self):
        return not self.model_on

    def sync_zero_points(self, ra, dec):
        self.zero_syncs.append((ra, dec))
        if not self.takes_sync:
            return False
        frame = self._true_frame()
        old = frame.from_radec(self.current_ra, self.current_dec)
        new = frame.from_radec(ra, dec)
        self.truth = self.truth.shifted((new[0] - old[0], new[1] - old[1]))
        self.current_ra, self.current_dec = ra, dec
        return True

    def driver_altaz(self):
        return self.type == "ALTAZ"

    def mount_type(self):
        return self.type

    def pier_side(self):
        if self.type != "EQ_GEM":
            return ""
        return "PIER_EAST" if self.side == 1 else "PIER_WEST"

    def mount_connected(self):
        return True

    def is_mount_moving(self):
        return False

    def slew_active(self):
        return False

    def true_position(self):
        frame = self._true_frame()
        return frame.to_radec(
            *self.truth.to_sky(
                *frame.from_radec(self.current_ra, self.current_dec), self.side
            )
        )

    def latest_solve(self):
        self._clock += 10.0
        ra, dec = self.true_position()
        frame = self._true_frame()
        az, alt = pm.Frame(True, frame.lat, frame.lst).from_radec(ra, dec)
        if self.clouds(az % 360.0, alt):
            return None
        return ra, dec, self._clock

    def move_mount_to_target(self, ra, dec):
        self.gotos.append((ra, dec))
        self.current_ra, self.current_dec = ra, dec
        if self.type == "EQ_GEM" and not self.truth.altaz:
            hour_angle = self._true_frame().from_radec(ra, dec)[0]
            self.side = 1 if hour_angle >= 0 else -1
        frame = self._true_frame()
        self.sky_places.append(
            pm.Frame(True, frame.lat, frame.lst).from_radec(*self.true_position())
        )
        return True


def _run(gen) -> None:
    for _step in gen:
        pass


def _build(mount) -> None:
    _run(mount._process_command({"type": "build_model"}))
    if mount.state == PHASES.MOUNT_MODEL_BUILD:
        _run(mount._process_phase(retry_count=1, delay=0.0))


def _sky(mount, az, alt):
    frame = mount._mount_frame()
    return pm.Frame(True, frame.lat, frame.lst).to_radec(az, alt)


def _first_goto_error(mount, az, alt) -> float:
    target = _sky(mount, az, alt)
    _run(
        mount._process_command(
            {"type": "goto_target", "ra": target[0], "dec": target[1]}
        )
    )
    return angular_distance(*mount.true_position(), *target)


def _messages(mount) -> list:
    return [c.args[0] for c in mount.notify.call_args_list]


def _warnings(mount) -> list:
    return [m[1] for m in mount.console_queue.queue if m[0] == "WARNING"]


# The build


def test_the_first_goto_after_a_build_is_close():
    places = [(60.0, 25.0), (150.0, 70.0), (300.0, 45.0)]
    before = FakeMount()
    assert max(_first_goto_error(before, *place) for place in places) > 1.0
    mount = FakeMount()
    _build(mount)
    assert mount.state == PHASES.MOUNT_TRACKING
    assert _messages(mount)[-1] == "Model built"
    assert "Model point 3/6" in _messages(mount)
    for place in places:
        assert _first_goto_error(mount, *place) < 0.05
    mount.sync_mount.assert_not_called()


def _zeros(model) -> float:
    return max(abs(model.index_a), abs(model.index_b))


def _goto_and_solve(mount, az, alt) -> float:
    error = _first_goto_error(mount, az, alt)
    mount.align(*mount.true_position())
    return error


def test_one_sync_removes_the_zero_points():
    """The zero points are off by 35°. After one sync the mount knows where it
    points, and the model still fits."""
    mount = FakeMount()
    _build(mount)
    assert mount.zero_syncs == []
    for place in ((60.0, 30.0), (150.0, 65.0), (300.0, 45.0), (20.0, 40.0)):
        assert _goto_and_solve(mount, *place) < 0.05
        assert mount._learner.rms_deg() < 0.05
    assert len(mount.zero_syncs) == 1
    assert _zeros(mount.truth) < 0.2
    assert _zeros(mount._known_model()) < 0.2
    stored = mount.model_store.load(mount.model_key())
    assert stored is None or _zeros(stored.model) < 0.2


def test_the_first_solve_without_a_build_gives_the_sync():
    mount = FakeMount()
    for place in ((60.0, 30.0), (150.0, 65.0), (300.0, 45.0), (20.0, 40.0)):
        _goto_and_solve(mount, *place)
    assert len(mount.zero_syncs) == 1
    assert _zeros(mount.truth) < 3.0
    assert _goto_and_solve(mount, 100.0, 50.0) < 0.2


def test_a_mount_that_refuses_the_sync_keeps_its_model():
    mount = FakeMount()
    mount.takes_sync = False
    _build(mount)
    for place in ((60.0, 30.0), (150.0, 65.0), (300.0, 45.0)):
        assert _goto_and_solve(mount, *place) < 0.05
    assert len(mount.zero_syncs) == 1
    assert _zeros(mount._known_model()) == pytest.approx(35.0, abs=0.2)


def test_a_restart_of_the_mount_gives_one_more_sync():
    mount = FakeMount()
    _build(mount)
    _goto_and_solve(mount, 60.0, 30.0)
    assert len(mount.zero_syncs) == 1
    frame = mount._mount_frame()
    a, b = frame.from_radec(mount.current_ra, mount.current_dec)
    mount.truth = mount.truth.shifted((20.0, 0.0))
    mount.current_ra, mount.current_dec = frame.to_radec(a + 20.0, b)
    for place in ((150.0, 60.0), (300.0, 45.0), (20.0, 40.0)):
        _goto_and_solve(mount, *place)
    assert len(mount.zero_syncs) == 2
    assert _zeros(mount.truth) < 2.0


@pytest.mark.parametrize(
    "truth, mount_type, place",
    [
        # The track rate of an equatorial mount does not depend on the sync.
        (pm.PointingModel(False, 9.0, 0.0, 0.3, 0.2), "EQ_FORK", (150.0, 40.0)),
        (pm.PointingModel(True, 0.5, -0.5, 0.3, 0.2), "ALTAZ", (150.0, 40.0)),
        # Near the zenith, the azimuth of a sync is not exact.
        (TRUTH, "ALTAZ", (150.0, 80.0)),
    ],
)
def test_no_zero_point_sync(truth, mount_type, place):
    mount = FakeMount(truth, mount_type)
    mount.current_ra, mount.current_dec = mount._mount_frame().to_radec(
        *truth.to_mount(*mount._mount_frame().from_radec(*_sky(mount, *place)))
    )
    mount.align(*mount.true_position())
    assert mount._learner.points == 1
    assert mount.zero_syncs == []


def test_the_build_stays_near_its_plan():
    """The mount zero points are off by 35°, but no goto goes low."""
    mount = FakeMount()
    _build(mount)
    assert len(mount.sky_places) == 6
    assert all(30.0 < alt < 70.0 for _az, alt in mount.sky_places)


@pytest.mark.parametrize("start", [(100.0, 40.0), (250.0, 50.0)])
def test_a_german_mount(start):
    truth = pm.PointingModel(False, 3.0, -0.6, 0.8, 0.5, 0.5)
    mount = FakeMount(truth, "EQ_GEM", start=(20.0, 30.0))
    mount.current_ra, mount.current_dec = _sky(mount, *start)
    hour_angle = mount._mount_frame().from_radec(mount.current_ra, 0.0)[0]
    mount.side = 1 if hour_angle >= 0 else -1
    _build(mount)
    assert _messages(mount)[-1] == "Model built"
    for place in ((80.0, 40.0), (140.0, 30.0), (250.0, 45.0)):
        assert _first_goto_error(mount, *place) < 0.1


def test_a_point_without_a_solve_gets_a_higher_try():
    mount = FakeMount()
    mount.clouds = lambda az, alt: alt < 45.0 and 210.0 < az < 250.0
    _build(mount)
    assert _messages(mount)[-1] == "Model built"
    assert mount._known_model().points == 6
    assert len(mount.gotos) == 7


# Trees and clouds. The start of FakeMount is at azimuth 200°.


@pytest.mark.parametrize("half_width", [90.0, 60.0, 30.0])
def test_trees_around_a_part_of_the_sky(half_width):
    """The build finds enough places in the part that is open, and the model
    is good there and also in the rest of the sky."""
    mount = FakeMount()
    mount.clouds = lambda az, alt: abs(pm.wrap180(az - 200.0)) > half_width
    _build(mount)
    assert _messages(mount)[-1] == "Model built"
    assert mount._known_model().points >= pm.MIN_POINTS
    for place in ((200.0, 55.0), (180.0, 40.0), (20.0, 50.0)):
        assert _first_goto_error(mount, *place) < 0.1


def test_trees_all_around_leave_only_the_high_sky():
    mount = FakeMount(start=(200.0, 65.0))
    mount.clouds = lambda az, alt: alt < 60.0
    _build(mount)
    assert _messages(mount)[-1] == "Model built"
    assert _first_goto_error(mount, 90.0, 62.0) < 0.1


def test_no_solves_end_the_build_early():
    """The start had a solve, and then no place has one."""
    mount = FakeMount()
    mount.clouds = lambda az, alt: bool(mount.gotos)
    _build(mount)
    assert _warnings(mount) == ["Model failed"]
    assert mount._known_model() is None
    assert mount.state == PHASES.MOUNT_TRACKING
    build = mount.mount_status(time.monotonic()).build
    assert build == ModelBuild(BUILD_FAILED, solved=0, reason="Too few solves")
    # Three places of the plan and three of the search, not twelve.
    assert mount._build_point_number == 6
    assert len(mount.gotos) <= 9


def test_no_solve_at_the_start_moves_nothing():
    mount = FakeMount()
    mount.clouds = lambda az, alt: True
    _build(mount)
    assert _warnings(mount) == ["No plate solve"]
    assert mount.gotos == []


def test_an_old_solve_is_not_a_point():
    """Behind trees, the last good solve stays in the shared state."""
    mount = FakeMount()
    solve = mount.latest_solve
    last = []

    def stuck():
        if len(mount.gotos) < 2:
            last[:] = [solve()]
            return last[0]
        return last[0][0], last[0][1], time.monotonic() - 1.0

    mount.latest_solve = stuck
    _build(mount)
    assert _warnings(mount) == ["Model failed"]
    assert mount._build_solved == 1


def test_clouds_that_go_away():
    mount = FakeMount()
    mount.clouds = lambda az, alt: 1 <= len(mount.gotos) <= 5
    _build(mount)
    assert _messages(mount)[-1] == "Model built"
    assert _first_goto_error(mount, 100.0, 50.0) < 0.1


def test_one_wrong_solve_does_not_change_the_model():
    mount = FakeMount()
    solve = mount.latest_solve

    def wrong():
        ra, dec, when = solve()
        return (ra + 25.0 if len(mount.gotos) == 3 else ra), dec, when

    mount.latest_solve = wrong
    _build(mount)
    assert _messages(mount)[-1] == "Model built"
    mount.latest_solve = solve
    assert _first_goto_error(mount, 100.0, 50.0) < 0.1


def test_the_search_goes_to_no_place_under_the_altitude_limit():
    mount = FakeMount()
    mount.altitude_limit = lambda: 40.0
    mount.clouds = lambda az, alt: abs(pm.wrap180(az - 200.0)) > 30.0
    _build(mount)
    assert len(mount.sky_places) > 6
    assert min(alt for _az, alt in mount.sky_places) > 43.0


def test_too_few_solves_keep_the_last_model():
    mount = FakeMount()
    _build(mount)
    first = mount._known_model()
    ra, dec = mount.true_position()
    az = mount._mount_frame().from_radec(ra, dec)[0] % 360.0
    mount.clouds = lambda a, alt: abs(pm.wrap180(a - az)) > 5.0
    _build(mount)
    assert _warnings(mount) == ["Model failed"]
    assert mount._known_model() == first
    assert mount.state == PHASES.MOUNT_TRACKING


def test_a_stop_ends_the_build():
    mount = FakeMount()
    _run(mount._process_command({"type": "build_model"}))
    step = mount._process_phase()
    mount.is_mount_moving = Mock(side_effect=[False] + [True] * 50)
    next(step)
    assert mount.state == PHASES.MOUNT_MODEL_BUILD
    mount.stop_mount = Mock(side_effect=lambda: mount.mount_stopped() or True)
    _run(mount._process_command({"type": "stop_movement"}))
    assert mount.state == PHASES.MOUNT_STOPPED
    assert mount._known_model() is None


def test_the_status_shows_the_point():
    mount = FakeMount()
    mount.state = PHASES.MOUNT_MODEL_BUILD
    assert mount.status_text() == "Model"
    mount._build_point_number, mount._build_point_count = 2, 6
    assert mount.status_text() == "Model 2/6"


def test_the_build_needs_the_setting_a_place_a_time_and_a_solve():
    def refused(change) -> list:
        mount = FakeMount()
        change(mount)
        _build(mount)
        assert mount.gotos == []
        return _warnings(mount)

    assert refused(lambda m: setattr(m, "model_on", False)) == ["Model is off"]
    assert refused(
        lambda m: setattr(m.shared_state.location, "return_value", None)
    ) == ["No location"]
    assert refused(
        lambda m: setattr(m.shared_state.datetime, "return_value", None)
    ) == ["No time"]
    assert refused(lambda m: setattr(m, "clouds", lambda az, alt: True)) == [
        "No plate solve"
    ]


def test_the_build_respects_the_altitude_limits():
    mount = FakeMount()
    mount.altitude_limit = Mock(return_value=40.0)
    mount.upper_altitude_limit = Mock(return_value=60.0)
    assert mount._build_altitudes() == (45.0, 55.0)


# Use of the model


def test_a_mount_restart_gives_new_zero_points_and_keeps_tilt_and_cone():
    mount = FakeMount()
    _build(mount)
    mount.truth = pm.PointingModel(True, -80.0, 9.0, 1.2, -0.7, 0.6)
    frame = mount._mount_frame()
    mount.current_ra, mount.current_dec = frame.to_radec(
        *mount.truth.to_mount(100.0, 40.0)
    )
    assert _first_goto_error(mount, 280.0, 60.0) < 0.05


def test_a_small_local_error_does_not_move_a_distant_goto():
    mount = FakeMount()
    _build(mount)
    mount.align(*mount.true_position())
    assert len(mount.zero_syncs) == 1
    model = mount._known_model()
    ra, dec = mount.true_position()
    mount.align(ra, dec - 0.1)
    # The place of the last point: nothing new for the rest of the sky.
    assert mount._known_model() == model
    assert mount.pointing()[1] == pytest.approx(dec - 0.1, abs=1e-3)
    mount._drop_far_shift(ra, dec)
    assert mount._model_shift != (0.0, 0.0)
    mount._drop_far_shift(ra + 90.0, dec)
    assert mount._model_shift == (0.0, 0.0)


def test_a_status_with_the_model_reads_the_site_one_time_in_a_loop_pass():
    mount = FakeMount()
    _build(mount)
    state = mount.shared_state
    state.location.reset_mock()
    state.datetime.reset_mock()
    mount.site.start_pass()
    mount.publish_status()
    mount.publish_info()
    assert mount._active_model() is not None
    assert state.location.call_count == 1
    assert state.datetime.call_count == 1


def test_the_model_stays_after_a_new_connect_for_some_hours(tmp_path):
    store = lm.ModelStore(tmp_path / lm.FILE_NAME)
    mount = FakeMount()
    mount.model_store = store
    _build(mount)
    for hours, used in ((3, True), (20, False), (-5, False)):
        later = FakeMount()
        later.model_store = store
        later.shared_state.datetime.return_value = NOW + datetime.timedelta(hours=hours)
        later.state = PHASES.MOUNT_INIT_TELESCOPE
        _run(later._process_phase(retry_count=1, delay=0.0))
        assert (later._active_model() is not None) is used


def _night(mount, places) -> list:
    """The first slew error of a goto to each place, with a REFINE solve at
    its end."""
    errors = []
    for minute, (az, alt) in enumerate(places):
        mount.shared_state.datetime.return_value = NOW + datetime.timedelta(
            minutes=8 * minute
        )
        # The mount tracks: it still points at its last place.
        errors.append(_first_goto_error(mount, az, alt))
        mount.state = PHASES.MOUNT_TRACKING
        mount.align(*mount.true_position())
    return errors


PLACES = [(210, 60), (150, 35), (80, 55), (300, 45), (20, 65), (250, 30), (120, 70)]


@pytest.mark.parametrize("lat", [51.0, 69.0, -35.0])
@pytest.mark.parametrize("mount_type", ["ALTAZ", "EQ_FORK"])
def test_the_model_learns_from_the_gotos(lat, mount_type):
    mount = FakeMount(
        pm.PointingModel(mount_type == "ALTAZ", 35.0, 2.0, 1.2, -0.7, 0.6),
        mount_type,
        lat=lat,
    )
    if mount_type != "ALTAZ":
        frame = mount._mount_frame()
        hour_angle, dec = pm._swap(200.0, 40.0, lat)
        mount.current_ra, mount.current_dec = frame.to_radec(
            *mount.truth.to_mount(hour_angle, dec)
        )
    assert mount.model_state() == "learning"
    errors = _night(mount, PLACES)
    assert errors[0] > 0.2
    assert max(errors[4:]) < 0.05
    assert mount.model_state() == "ready"


# Azimuth and altitude of the gotos of a longer night.
MORE_PLACES = [*PLACES, (180, 30), (330, 60), (40, 35), (270, 50), (100, 40)]


@pytest.mark.parametrize("reported", ["EQ_FORK", "EQ_GEM", ""])
def test_the_solves_show_an_altaz_mount(reported):
    """The driver reports another type, or none."""
    mount = FakeMount(mount_type=reported)
    assert not mount.is_altaz()
    errors = _night(mount, MORE_PLACES)
    assert mount.measured_kind() == pm.ALTAZ
    assert mount.is_altaz() and mount._learner.altaz
    assert max(errors[-3:]) < 0.05
    # An alt-az mount gets one sync for its zero points.
    assert len(mount.zero_syncs) == 1
    # A restart of PiFinder keeps the measured type.
    stored = lm.ModelLearner.from_dict(mount._learner.to_dict())
    assert stored.kind == pm.ALTAZ and stored.driver_altaz is False
    # Without the PiFinder model, the driver tells the type.
    mount.model_on = False
    assert not mount.is_altaz()


def test_the_solves_show_an_equatorial_mount():
    truth = pm.PointingModel(False, 4.0, 1.0, 0.8, -0.5, 0.5)
    mount = FakeMount(truth, "ALTAZ")
    mount.move_mount_to_target(*_sky(mount, 200.0, 40.0))
    errors = _night(mount, MORE_PLACES)
    assert mount.measured_kind() == pm.EQUATORIAL
    assert not mount.is_altaz()
    assert max(errors[-3:]) < 0.05


def test_a_build_shows_the_mount_type():
    mount = FakeMount(mount_type="EQ_FORK")
    _build(mount)
    assert _messages(mount)[-1] == "Model built"
    assert mount.measured_kind() == pm.ALTAZ
    for place in PLACES:
        assert _first_goto_error(mount, *place) < 0.05


def test_a_new_type_from_the_driver_ends_the_measured_type():
    """The user puts the mount in another mode."""
    mount = FakeMount(mount_type="EQ_FORK")
    _build(mount)
    mount.type = "ALTAZ"
    assert mount.measured_kind() == ""
    mount.truth, mount.type = replace(TRUTH, altaz=False), "EQ_GEM"
    mount._learner.driver_altaz = True
    assert mount.measured_kind() == "" and not mount.is_altaz()


def test_small_errors_leave_the_type_of_the_driver():
    truth = pm.PointingModel(True, 0.3, 0.2, 0.02, 0.01, 0.02)
    mount = FakeMount(truth, "ALTAZ")
    assert max(_night(mount, PLACES)[4:]) < 0.05
    assert mount.is_altaz()


def test_the_model_learns_again_after_the_tripod_moved():
    mount = FakeMount()
    assert max(_night(mount, PLACES)[4:]) < 0.05
    mount.truth = pm.PointingModel(True, 37.0, 2.0, 0.6, -0.2, 0.6)
    errors = _night(mount, PLACES)
    assert max(errors) > 0.3
    assert max(errors[4:]) < 0.05


def test_with_the_setting_off_the_mount_learns_nothing():
    mount = FakeMount()
    mount.model_on = False
    mount.align(*mount.true_position())
    assert mount._learner is None


def test_the_polar_alignment_keeps_only_the_errors_of_the_mount():
    mount = FakeMount()
    _build(mount)
    mount._rotation_fault = Mock(return_value="")
    mount.start_motion = Mock(return_value=True)
    mount._start_rotation(20.0)
    assert mount._active_model() is None
    kept = mount.model_store.load("")
    assert kept.points == 0
    assert kept.model.tilt_deg == 0.0
    assert kept.model.cone == pytest.approx(0.6, abs=0.05)


def test_without_a_location_the_offset_is_used():
    mount = FakeMount()
    _build(mount)
    mount.shared_state.location.return_value = None
    mount._pointing_offset = (1.0, -2.0)
    assert mount.to_mount(50.0, 20.0) == (51.0, 18.0)


def test_with_the_setting_off_the_model_does_nothing():
    mount = FakeMount()
    _build(mount)
    mount.model_on = False
    mount._pointing_offset = (0.0, 0.0)
    assert mount.to_mount(50.0, 20.0) == (50.0, 20.0)


# The setting


def _indi(**changes) -> MountControlIndi:
    shared_state = Mock(spec=SharedStateObj)
    shared_state.location.return_value = None
    shared_state.datetime.return_value = None
    settings = MountSettings(True, "Telescope Simulator", **changes)
    mount = MountControlIndi(Queue(), Queue(), shared_state, None, settings)
    mount.client = Client(DRIVER)
    mount.device = "Mount"
    mount.state = PHASES.MOUNT_TRACKING
    mount._mount_current_position(100.0, 30.0)
    return mount


class PositionClient(Client):
    """A driver that shows the position of a sync, when it takes the sync."""

    takes_sync = True

    def set_number(self, device, name, values):
        if name == "EQUATORIAL_EOD_COORD" and self.takes_sync:
            self.props[name].elements = dict(values)
        return super().set_number(device, name, values)


@pytest.mark.parametrize("takes_sync", [True, False])
def test_the_zero_point_sync_waits_for_the_position(takes_sync):
    mount = _indi(pointing_model=mount_settings.MODEL_PIFINDER)
    position = {"EQUATORIAL_EOD_COORD": {"RA": 100.0 / 15.0, "DEC": 30.0}}
    mount.client = PositionClient({**DRIVER, **position})
    mount.client.takes_sync = takes_sync
    assert mount.sync_zero_points(120.0, 35.0) is takes_sync
    assert ("switch", "ON_COORD_SET", "SYNC") in mount.client.sent
    expected = (120.0, 35.0) if takes_sync else (100.0, 30.0)
    assert (mount.current_ra, mount.current_dec) == pytest.approx(expected)


NEAREST = "Nearest Math Plugin"
BUILT_IN = "INBUILT_MATH_PLUGIN"
START_MATH = ("switch", "ALIGNMENT_SUBSYSTEM_MATH_PLUGIN_INITIALISE")


class AlignmentClient(PositionClient):
    """A driver with the INDI alignment subsystem and ``points`` sync points."""

    deletes = True

    def __init__(self, points: int):
        super().__init__(
            {
                **DRIVER,
                "EQUATORIAL_EOD_COORD": {"RA": 100.0 / 15.0, "DEC": 30.0},
                "TELESCOPE_TRACK_STATE": {"TRACK_ON": True, "TRACK_OFF": False},
                "ALIGNMENT_POINTSET_SIZE": {"ALIGNMENT_POINTSET_SIZE": float(points)},
                "ALIGNMENT_POINTSET_ACTION": {"APPEND": True, "CLEAR": False},
                "ALIGNMENT_POINTSET_COMMIT": {"ALIGNMENT_POINTSET_COMMIT": False},
                "ALIGNMENT_SUBSYSTEM_MATH_PLUGINS": {BUILT_IN: False, NEAREST: True},
                "ALIGNMENT_SUBSYSTEM_MATH_PLUGIN_INITIALISE": {
                    "ALIGNMENT_SUBSYSTEM_MATH_PLUGIN_INITIALISE": False
                },
            }
        )

    @property
    def points(self) -> float:
        return self.get_value(
            "Mount", "ALIGNMENT_POINTSET_SIZE", "ALIGNMENT_POINTSET_SIZE"
        )

    @points.setter
    def points(self, points: float) -> None:
        size = {"ALIGNMENT_POINTSET_SIZE": points}
        self.props["ALIGNMENT_POINTSET_SIZE"].elements = size

    def set_switch(self, device, name, element, on=True):
        super().set_switch(device, name, element, on)
        self.props[name].updates += 1
        clear = self.get_value(device, "ALIGNMENT_POINTSET_ACTION", "CLEAR")
        if name == "ALIGNMENT_POINTSET_COMMIT" and clear and self.deletes:
            self.points = 0.0
        return True

    def set_number(self, device, name, values):
        if name == "EQUATORIAL_EOD_COORD":
            self.points += 1.0
        return super().set_number(device, name, values)

    def math(self) -> str:
        elements = self.props["ALIGNMENT_SUBSYSTEM_MATH_PLUGINS"].elements
        return next(name for name, on in elements.items() if on)


def _with_points(points, pointing_model=mount_settings.MODEL_PIFINDER):
    mount = _indi(pointing_model=pointing_model)
    mount.client = AlignmentClient(points)
    return mount


def test_the_pifinder_model_deletes_the_old_sync_points():
    mount = _with_points(3)
    mount._learner = Mock()
    mount.model_store = Mock()
    mount._drop_sync_points()
    assert mount.client.points == 0
    # The stored model is from the positions with the old points.
    mount._learner.new_setup.assert_called_once()
    # The driver uses the points until this command.
    assert START_MATH in [send[:2] for send in mount.client.sent]
    track = [s[2] for s in mount.client.sent if s[1] == "TELESCOPE_TRACK_STATE"]
    assert track == ["TRACK_OFF", "TRACK_ON"]
    assert mount.client.get_value("Mount", "ALIGNMENT_POINTSET_ACTION", "APPEND")
    # With no points, the calculation of the driver does not matter.
    assert mount.client.math() == NEAREST
    mount._drop_sync_points()
    mount._learner.new_setup.assert_called_once()


@pytest.mark.parametrize(
    "setting", [mount_settings.MODEL_OFF, mount_settings.MODEL_MOUNT]
)
def test_without_the_pifinder_model_the_sync_points_stay(setting):
    mount = _with_points(3, setting)
    mount._drop_sync_points()
    mount.align(100.0, 30.0)
    mount._start_model_build()
    assert mount.client.points >= 3
    names = {send[1] for send in mount.client.sent}
    assert not [name for name in names if name.startswith("ALIGNMENT")]


def test_no_delete_during_a_slew():
    mount = _with_points(3)
    mount.slew_active = lambda: True
    mount._drop_sync_points()
    assert mount.client.sent == []


def test_a_driver_that_keeps_its_points_gets_one_command():
    mount = _with_points(3)
    mount.client.deletes = False
    mount._drop_sync_points()
    assert mount.client.points == 3
    assert mount.client.get_value("Mount", "TELESCOPE_TRACK_STATE", "TRACK_ON")
    sent = list(mount.client.sent)
    mount._drop_sync_points()
    assert mount.client.sent == sent


def test_the_zero_point_sync_uses_the_built_in_calculation():
    mount = _with_points(0)
    for ra in (120.0, 125.0):
        assert mount.sync_zero_points(ra, 30.0)
        assert mount.client.math() == BUILT_IN
        assert mount.client.points == 1
    # This point is not an old one.
    mount._drop_sync_points()
    assert mount.client.points == 1


@pytest.mark.parametrize(
    "setting", [mount_settings.MODEL_OFF, mount_settings.MODEL_MOUNT]
)
def test_another_setting_gives_the_driver_its_calculation_back(setting):
    mount = _with_points(0)
    assert mount.sync_zero_points(120.0, 30.0)
    new = MountSettings(True, "Telescope Simulator", pointing_model=setting)
    mount._load_settings = lambda: new
    mount.reload_settings()
    assert mount.client.math() == NEAREST
    assert mount.client.points == 0


def test_the_zero_point_sync_can_correct_the_azimuth_only():
    mount = FakeMount()
    mount.sync_corrects_altitude = lambda: False
    for place in ((60.0, 30.0), (150.0, 65.0), (300.0, 45.0), (20.0, 40.0)):
        _goto_and_solve(mount, *place)
    assert len(mount.zero_syncs) == 1
    assert abs(mount.truth.index_a) < 3.0
    assert mount.truth.index_b == pytest.approx(TRUTH.index_b)
    assert _goto_and_solve(mount, 100.0, 50.0) < 0.2


def test_an_open_alignment_gets_no_zero_point_sync():
    mount = _indi(pointing_model=mount_settings.MODEL_PIFINDER)
    mount._alignment_open = True
    assert not mount.sync_zero_points(120.0, 35.0)
    assert mount.client.sent == []


class RefusingClient(Client):
    """The driver has the track mode Custom, and refuses it for this mount."""

    def set_switch(self, device, name, element, on=True):
        self.sent.append(("switch", name, element))
        self.props[name].updates += 1
        self.props[name].state = "Alert"
        return True


def test_a_refused_custom_track_mode_is_not_sent_again():
    mount = _indi()
    mount.client = RefusingClient(DRIVER)
    assert mount._has_custom_tracking()
    assert not mount.set_track_rates(0.001, 0.0)
    assert not mount.set_track_rates(0.001, 0.0)
    assert not mount._has_custom_tracking()
    assert mount.client.sent == [("switch", "TELESCOPE_TRACK_MODE", "TRACK_CUSTOM")]


def test_the_setting_is_off_by_default():
    assert MountSettings().pointing_model == mount_settings.MODEL_OFF
    defaults = json.loads((ROOT / "default_config.json").read_text())
    assert defaults["mount_control_pointing_model"] == mount_settings.MODEL_OFF
    assert not MountControlBase(Queue(), Queue(), Mock()).pointing_model_enabled()


def test_the_model_turns_the_sync_off():
    assert _indi().sync_enabled()
    mount = _indi(pointing_model=mount_settings.MODEL_PIFINDER)
    assert mount.settings.sync
    assert not mount.sync_enabled()
    _run(mount._process_command({"type": "sync", "ra": 98.0, "dec": 31.0}))
    assert ("switch", "ON_COORD_SET", "SYNC") not in mount.client.sent


def test_a_change_keeps_the_connection_and_ends_a_build():
    mount = _indi(pointing_model=mount_settings.MODEL_PIFINDER)
    mount.disconnect_mount = Mock()
    mount.state = PHASES.MOUNT_MODEL_BUILD
    new = MountSettings(True, "Telescope Simulator")
    mount._load_settings = lambda: new
    mount.reload_settings()
    mount.disconnect_mount.assert_not_called()
    assert mount.state == PHASES.MOUNT_TRACKING
    assert mount.sync_enabled()


def test_a_refused_goto_skips_the_point_only():
    mount = _indi(pointing_model=mount_settings.MODEL_PIFINDER)
    mount.state = PHASES.MOUNT_MODEL_BUILD
    mount._slewing = True
    mount._slew_failed = "Goto failed!"
    mount.check_slew_end()
    assert mount.state == PHASES.MOUNT_MODEL_BUILD
    assert mount._build_goto_failed
    assert not mount._slewing


def test_the_web_form():
    form = {"connection": "usb", "baud": "9600"}
    assert (
        mount_settings.settings_from_form(form).pointing_model
        == mount_settings.MODEL_OFF
    )
    on = mount_settings.settings_from_form({**form, "pointing_model": "pifinder"})
    assert on.pointing_model == mount_settings.MODEL_PIFINDER
    with pytest.raises(ValueError):
        mount_settings.settings_from_form({**form, "pointing_model": "x"})


def test_the_menu_opens_the_page_that_asks():
    items = {i["name"]: i for i in menu_structure._mount_control_menu["items"]}
    entry = items["Point model"]
    assert entry["config_option"] == "mount_control_pointing_model"
    assert [i["value"] for i in entry["items"]] == list(mount_settings.MODEL_CHOICES)
    assert items["Build model"]["class"] is UIPointModel


def test_the_status_tells_the_place_and_the_time_left():
    assert len(pm._PLAN) == pm.PLAN_POINTS
    mount = FakeMount()
    assert mount.mount_status(time.monotonic()).build is None
    seen = []
    show = mount._show_build_point

    def record(places):
        show(places)
        seen.append(mount.mount_status(time.monotonic()).build)

    mount._show_build_point = record
    _build(mount)
    assert [(b.state, b.point, b.total) for b in seen] == [
        (BUILD_RUNNING, n, 6) for n in range(1, 7)
    ]
    assert seen[0].ends_at - time.monotonic() == pytest.approx(
        6 * pm.PLACE_SECS, abs=20
    )
    # The places so far were quick, so the time left becomes short.
    assert seen[-1].ends_at < seen[0].ends_at
    assert mount.mount_status(time.monotonic()).build == ModelBuild(
        BUILD_DONE, solved=6
    )


def test_a_stopped_build_is_not_a_failed_one():
    mount = FakeMount()
    # As the INDI driver does: a stop that was sent calls mount_stopped().
    mount.stop_mount = Mock(side_effect=lambda: mount.mount_stopped() or True)
    _run(mount._process_command({"type": "build_model"}))
    assert mount.mount_status(time.monotonic()).build.state == BUILD_RUNNING
    _run(mount._process_command({"type": "stop_movement"}))
    mount.stop_mount.assert_called()
    assert mount.mount_status(time.monotonic()).build == ModelBuild(BUILD_STOPPED)


def test_the_status_page_shows_the_model():
    mount = FakeMount()
    settings = MountSettings(
        True, "SAL-33", pointing_model=mount_settings.MODEL_PIFINDER
    )

    def rows():
        now = time.monotonic()
        return {
            section.header: dict(section.rows)
            for section in report_sections(
                mount.mount_status(now), mount.mount_info(), settings, now=now
            )
        }

    assert rows()["PiFinder model"] == {"State": "Learning"}
    _build(mount)
    shown = rows()
    assert shown["PiFinder model"]["State"] == "Ready"
    assert shown["PiFinder model"]["Last build"] == "Done"
    assert shown["PiFinder model"]["Points"] == "6"
    assert shown["PiFinder model"]["Tilt"] == "1.39°"
    assert float(shown["PiFinder model"]["Cone"][:-1]) == pytest.approx(0.6, abs=0.05)
    assert shown["Settings"]["Point model"] == "PiFinder"


def test_the_result_is_there_before_the_build_phase_ends(monkeypatch):
    mount = FakeMount()
    phases = []
    learner_of = lm.learner_of

    def slow(*args):
        phases.append(mount.state)
        return learner_of(*args)

    monkeypatch.setattr(lm, "learner_of", slow)
    _build(mount)
    assert phases == [PHASES.MOUNT_MODEL_BUILD]
    assert mount.state == PHASES.MOUNT_TRACKING


def test_a_goto_that_ends_on_target_is_a_point():
    mount = FakeMount()
    _build(mount)
    before = mount._learner.points
    az, alt = 120.0, 40.0
    _first_goto_error(mount, az, alt)
    mount.target_ra, mount.target_dec = mount.true_position()
    mount.state = PHASES.MOUNT_TARGET_ACQUISITION_REFINE
    mount._refine_after = 0.0
    mount._refine_count = 0
    mount._sync_stale = False
    _run(mount._process_phase())
    assert mount.state == PHASES.MOUNT_DRIFT_COMPENSATION
    assert mount._learner.points == before + 1


class RateMount(FakeMount):
    """A mount that takes custom rates. ``rates`` are the RA and the Dec
    motion of the mount (degrees/second)."""

    rates = None

    def has_target_rates(self):
        return self.rates is not None

    def change_target_rates(self, ra_rate_deg_s, dec_rate_deg_s, error_deg_s):
        assert 0.0 < error_deg_s < 0.1 / 3600.0
        old = self.rates or (0.0, 0.0)
        self.rates = (old[0] + ra_rate_deg_s, old[1] + dec_rate_deg_s)
        return True

    def track(self, minutes, now) -> float:
        """The distance from the target after a time with these rates."""
        ra_rate, dec_rate = self.rates or (0.0, 0.0)
        self.current_ra += ra_rate * minutes * 60.0
        self.current_dec += dec_rate * minutes * 60.0
        self.shared_state.datetime.return_value = now + datetime.timedelta(
            minutes=minutes
        )
        return angular_distance(*self.true_position(), self.target_ra, self.target_dec)


def _on_target(mount, az, alt) -> None:
    mount.rates = None
    _first_goto_error(mount, az, alt)
    mount.state = PHASES.MOUNT_DRIFT_COMPENSATION
    mount.target_ra, mount.target_dec = mount.true_position()
    mount._start_target_tracking()


@pytest.mark.parametrize("lat", [51.0, -35.0])
@pytest.mark.parametrize("mount_type", ["ALTAZ", "EQ_FORK"])
@pytest.mark.parametrize("place", [(120.0, 40.0), (250.0, 60.0), (10.0, 35.0)])
@pytest.mark.parametrize("index", [2.0, 130.0])
def test_the_model_tracks_without_plate_solves(lat, mount_type, place, index):
    truth = pm.PointingModel(mount_type == "ALTAZ", index, 0.5, 1.2, -0.7, 0.6)
    mount = RateMount(truth, mount_type, lat=lat)
    if mount_type != "ALTAZ":
        mount.current_ra, mount.current_dec = mount._mount_frame().to_radec(
            *truth.to_mount(*pm._swap(200.0, 40.0, lat))
        )
    _build(mount)
    _on_target(mount, *place)
    drifted = mount.track(10.0, NOW)
    _on_target(mount, *place)
    mount.clouds = lambda az, alt: True
    for _minute in range(10):
        mount._model_rates_due = 0.0
        _run(mount._process_phase())
        off = mount.track(1.0, mount.shared_state.datetime.return_value)
    assert mount.rates is not None
    assert off < min(0.015, drifted / 3)


@pytest.mark.parametrize("index", [2.0, 130.0, -90.0])
def test_a_measured_drift_goes_to_the_axes_of_the_mount(index):
    mount = RateMount(pm.PointingModel(True, index, 0.5, 1.2, -0.7, 0.6))
    _build(mount)
    _on_target(mount, 120.0, 40.0)
    (ra_ra, ra_dec), (dec_ra, dec_dec) = mount._sky_to_mount_motion()
    ra, dec = mount.true_position()
    mount.current_ra += 0.05 * ra_ra - 0.02 * ra_dec
    mount.current_dec += 0.05 * dec_ra - 0.02 * dec_dec
    moved = mount.true_position()
    assert moved == pytest.approx((ra + 0.05, dec - 0.02), abs=0.001)


@pytest.mark.parametrize("case", ["learning", "off", "no tracking", "parked"])
def test_the_model_sets_no_track_rates(case):
    mount = RateMount()
    if case != "learning":
        _build(mount)
    _on_target(mount, 120.0, 40.0)
    if case == "off":
        mount.model_on = False
    if case == "no tracking":
        mount.tracking_off = lambda: True
    if case == "parked":
        mount._parked = True
    _run(mount._process_phase())
    assert mount.rates is None


class BodyMount(RateMount):
    """A mount with a lunar and a solar rate of its own. ``custom`` tells if
    it takes other rates."""

    custom = True
    applied = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.shared_state.location.return_value.altitude = 50.0

    def change_target_rates(self, *args):
        return self.custom and super().change_target_rates(*args)

    def apply_track_rate(self, rate):
        self.applied = rate
        location = self.shared_state.location()
        self.rates = track_rates.body_rates(
            rate,
            location.lat,
            location.lon,
            location.altitude,
            self.shared_state.datetime(),
        )
        return True


def _moon_error(mount, minutes: int) -> float:
    """The largest distance from a target that moves like the body."""
    ra, dec = mount.target_ra, mount.target_dec
    worst = 0.0
    for _minute in range(minutes):
        mount._model_rates_due = min(mount._model_rates_due, 0.0)
        now = mount.shared_state.datetime.return_value
        motion = mount._target_motion()
        _run(mount._process_phase())
        mount.track(1.0, now)
        ra, dec = ra + motion[0] * 60.0, dec + motion[1] * 60.0
        worst = max(worst, angular_distance(*mount.true_position(), ra, dec))
    return worst


@pytest.mark.parametrize("rate", ["lunar", "solar"])
@pytest.mark.parametrize("mount_type", ["ALTAZ", "EQ_FORK"])
@pytest.mark.parametrize("place", [(120.0, 40.0), (250.0, 30.0)])
def test_the_model_tracks_the_moon_and_the_sun(rate, mount_type, place):
    truth = pm.PointingModel(mount_type == "ALTAZ", 2.0, 0.5, 1.2, -0.7, 0.6)
    errors = {}
    for model_on in (False, True):
        mount = BodyMount(truth, mount_type)
        if mount_type != "ALTAZ":
            mount.current_ra, mount.current_dec = mount._mount_frame().to_radec(
                *truth.to_mount(*pm._swap(200.0, 40.0, 51.0))
            )
        _build(mount)
        _on_target(mount, *place)
        mount._set_track_rate(rate)
        mount.model_on = model_on
        errors[model_on] = _moon_error(mount, 20)
        assert (mount._model_rate_in_use() is not None) == model_on
    assert errors[True] < 0.02
    assert errors[True] < errors[False] / 3


def test_the_moon_without_the_model_gets_the_rate_of_the_mount():
    mount = BodyMount()
    _build(mount)
    _on_target(mount, 120.0, 40.0)
    mount._set_track_rate("lunar")
    lunar = mount.rates
    _run(mount._process_phase())
    assert mount.rates != lunar
    # The user turns the model off: the lunar rate of the mount comes back.
    mount.model_on = False
    mount._model_rates_due = 0.0
    mount.applied = None
    _run(mount._process_phase())
    assert mount.applied == "lunar"
    assert mount.rates == pytest.approx(lunar)
    assert mount._model_rate_in_use() is None


def test_a_mount_that_refuses_the_rates_keeps_its_lunar_rate():
    mount = BodyMount()
    _build(mount)
    _on_target(mount, 120.0, 40.0)
    mount._set_track_rate("lunar")
    mount.custom = False
    mount.change_target_rates = Mock(side_effect=mount.change_target_rates)
    for _step in range(5):
        _run(mount._process_phase())
    assert mount.change_target_rates.call_count == 1
    assert mount.applied == "lunar"
    # The next target tries again.
    mount._start_target_tracking()
    _run(mount._process_phase())
    assert mount.change_target_rates.call_count == 2


@pytest.mark.parametrize("wrong", [(1, 1), (-1, 1), (1, -1), (-1, -1)])
def test_the_moon_turns_an_axis_with_a_wrong_direction(monkeypatch, wrong):
    """The mount turns some axes the other way. The motion that it reports
    corrects them, and the right ones stay."""

    class Wrong(BodyMount):
        directions = (1, 1)

        def change_target_rates(self, ra_rate_deg_s, dec_rate_deg_s, _error):
            self.rates = tuple(
                rate + change * now * real
                for rate, change, now, real in zip(
                    self.rates or (0.0, 0.0),
                    (ra_rate_deg_s, dec_rate_deg_s),
                    self.directions,
                    wrong,
                )
            )
            return True

        def measured_directions(self, ra, dec):
            self.directions = tuple(
                -now if moved < 0 else now
                for now, moved in zip(self.directions, (ra, dec))
            )
            return ra < 0, dec < 0

    mount = Wrong()
    _build(mount)
    _on_target(mount, 120.0, 40.0)
    clock = Mock(return_value=1000.0)
    monkeypatch.setattr("PiFinder.mount_client.control.time.monotonic", clock)
    mount.track_rate = "lunar"
    wanted = (2.0 / 3600.0, -0.5 / 3600.0)
    mount._target_motion = lambda: (0.0, 0.0)
    mount._target_rates = lambda motion: wanted
    for _second in range(120):
        clock.return_value += 1.0
        mount.current_ra += (mount.rates or (0.0, 0.0))[0]
        mount.current_dec += (mount.rates or (0.0, 0.0))[1]
        mount.current_time = clock.return_value
        mount._track_with_model()
    assert mount.directions == wrong
    assert mount.rates == pytest.approx(wanted)


def test_the_sidereal_rate_after_the_moon_starts_the_model_again():
    mount = BodyMount()
    _build(mount)
    _on_target(mount, 120.0, 40.0)
    mount._set_track_rate("lunar")
    _run(mount._process_phase())
    moon = mount.rates
    mount._set_track_rate("sidereal")
    mount.rates = None
    _run(mount._process_phase())
    assert mount.rates is not None and mount.rates != moon
    assert mount._model_rates == mount.rates


def test_the_track_rates_follow_the_model_with_the_time(monkeypatch):
    mount = RateMount()
    _build(mount)
    _on_target(mount, 120.0, 40.0)
    clock = Mock(return_value=1000.0)
    monkeypatch.setattr("PiFinder.mount_client.control.time.monotonic", clock)
    mount._track_with_model()
    first = mount.rates
    assert mount.mount_info().pointing_model.track_rate_deg_s > 0.05 / 3600.0
    # A measured drift changed the rates: the next step keeps that change.
    mount.rates = (first[0] + 1e-5, first[1])
    mount.shared_state.datetime.return_value = NOW + datetime.timedelta(hours=2)
    mount._track_with_model()
    assert mount.rates == (first[0] + 1e-5, first[1])
    clock.return_value += 61.0
    mount._track_with_model()
    model = mount._model_rates
    assert model != first
    assert mount.rates == pytest.approx((model[0] + 1e-5, model[1]))


def test_at_a_new_place_the_solves_tell_if_the_mount_moved():
    mount = FakeMount()
    _night(mount, PLACES)
    cone = mount._learner.model.cone
    # The next evening, 5 degrees further south, on another setup.
    mount.shared_state.location.return_value.lat = 46.0
    mount.truth = pm.PointingModel(True, -80.0, 1.0, -0.6, 0.4, 0.6)
    evening = NOW + datetime.timedelta(hours=22)
    mount.shared_state.datetime.return_value = evening
    assert mount._active_model() is None
    errors = []
    for minute, (az, alt) in enumerate(PLACES):
        mount.shared_state.datetime.return_value = evening + datetime.timedelta(
            minutes=8 * minute
        )
        errors.append(_first_goto_error(mount, az, alt))
        mount.state = PHASES.MOUNT_TRACKING
        mount.align(*mount.true_position())
    assert max(errors[4:]) < 0.05
    assert mount._learner.lat == 46.0
    assert mount._learner.model.cone == pytest.approx(cone, abs=0.05)


# A manual move


def _arrow_to(mount, az, alt):
    """A manual move ends with the telescope at this place."""
    frame = mount._true_frame()
    mount.current_ra, mount.current_dec = frame.to_radec(
        *mount.truth.to_mount(*frame.from_radec(*_sky(mount, az, alt)))
    )
    mount._manual_move_done()


def _ticks(mount, count=3):
    for _i in range(count):
        _run(mount._process_phase(retry_count=1, delay=0.0))


def _built():
    mount = FakeMount()
    _build(mount)
    return mount


def _points(mount):
    return mount._learner.points


def test_the_model_learns_once_from_a_manual_move():
    mount = _built()
    before = _points(mount)
    _arrow_to(mount, 100.0, 50.0)
    _ticks(mount, 1)
    assert _points(mount) == before
    _ticks(mount, 5)
    assert _points(mount) == before + 1


def test_a_push_without_a_manual_move_teaches_nothing():
    mount = _built()
    before = _points(mount)
    mount.truth = mount.truth.shifted((5.0, 0.0))
    _ticks(mount, 5)
    assert _points(mount) == before


def test_a_push_after_a_manual_move_does_not_change_the_model():
    mount = _built()
    model = mount._learner.model
    _arrow_to(mount, 100.0, 50.0)
    mount.truth = mount.truth.shifted((5.0, 0.0))
    _ticks(mount, 5)
    assert mount._learner.model == model
    events = mount.shared_state.set_mount_events.call_args.args[0]
    assert [event["k"] for event in events[-2:]] == ["point", "point_refused"]


def _known_mount():
    """A build, and the first point after the connect."""
    mount = _built()
    _goto_and_solve(mount, 20.0, 40.0)
    return mount


def _slip(mount, angle=5.2) -> None:
    """A clutch slips: the azimuth motor position does not change."""
    mount.truth = mount.truth.shifted((angle, 0.0))


def test_a_goto_after_a_slip_gives_one_warning():
    """The angle is on the sky: 5.2° of azimuth at an altitude of 40°. The
    goto takes a solve before it starts, and this one shows the slip."""
    mount = _known_mount()
    on_sky = pytest.approx(5.2 * math.cos(math.radians(40.0)), abs=0.1)
    assert mount.mount_info().moved_at is None
    _slip(mount)
    _goto_and_solve(mount, 100.0, 50.0)
    angle = format_distance(mount.mount_info().moved_deg)
    assert _warnings(mount) == [f"Mount moved {angle}\nCheck the clutches"]
    assert mount.mount_info().moved_deg == on_sky
    assert mount.mount_info().moved_at is not None
    events = mount.shared_state.set_mount_events.call_args.args[0]
    assert [e["deg"] for e in events if e["k"] == "mount_moved"] == [on_sky]
    for place in PLACES:
        _goto_and_solve(mount, *place)
    assert len(_warnings(mount)) == 1


def test_arrow_moves_after_a_slip_give_a_warning_at_the_second_place():
    mount = _known_mount()
    _slip(mount)
    _arrow_to(mount, 100.0, 40.0)
    _ticks(mount)
    assert _warnings(mount) == []
    _arrow_to(mount, 160.0, 50.0)
    _ticks(mount)
    assert len(_warnings(mount)) == 1
    _arrow_to(mount, 220.0, 45.0)
    _ticks(mount)
    assert len(_warnings(mount)) == 1


@pytest.mark.parametrize("angle", (0.0, 0.4))
def test_a_small_change_gives_no_warning(angle):
    mount = _known_mount()
    _slip(mount, angle)
    for place in PLACES:
        _goto_and_solve(mount, *place)
    assert _warnings(mount) == []


def test_the_first_point_after_a_connect_gives_no_warning():
    mount = _known_mount()
    mount._load_model()
    _slip(mount, 40.0)
    for place in PLACES:
        _goto_and_solve(mount, *place)
    assert _warnings(mount) == []


def _drop_at_the_first_goto(mount, angle=1.0) -> None:
    """Until the first goto, the telescope is off in altitude by this angle: the
    play of the gears."""
    mount.truth = mount.truth.shifted((0.0, -angle))
    move = mount.move_mount_to_target

    def first_move(ra, dec):
        mount.truth = mount.truth.shifted((0.0, angle))
        mount.move_mount_to_target = move
        return move(ra, dec)

    mount.move_mount_to_target = first_move


def _restart(mount) -> None:
    """The mount has a new start: its zero points are other ones."""
    mount.model_store.save(mount.model_key(), mount._learner)
    mount._load_model()
    _slip(mount, 40.0)
    _drop_at_the_first_goto(mount)


def test_the_play_before_the_first_goto_does_not_spoil_a_known_model():
    mount = _known_mount()
    points = _points(mount)
    _restart(mount)
    mount.align(*mount.true_position())
    mount.align(*mount.true_position())
    errors = [_goto_and_solve(mount, *place) for place in PLACES]
    assert _warnings(mount) == []
    assert max(errors[1:]) < 0.05
    assert _points(mount) > points


def test_a_slip_after_the_first_goto_still_gives_a_warning():
    mount = _known_mount()
    _restart(mount)
    mount.align(*mount.true_position())
    _goto_and_solve(mount, *PLACES[0])
    assert _warnings(mount) == []
    _slip(mount)
    _goto_and_solve(mount, *PLACES[1])
    assert len(_warnings(mount)) == 1


def test_the_store_never_has_the_point_before_the_first_goto():
    mount = _known_mount()
    points = _points(mount)
    _restart(mount)
    mount.align(*mount.true_position())
    # The zero point sync stores the model.
    assert _points(mount) == points + 1
    assert mount.model_store.load(mount.model_key()).points == points


def test_a_build_leaves_out_the_point_before_the_first_goto():
    mount = FakeMount()
    _drop_at_the_first_goto(mount)
    _build(mount)
    assert _points(mount) == 6
    assert mount._learner.ready()
    for place in PLACES:
        assert _first_goto_error(mount, *place) < 0.05


def test_a_build_after_a_goto_uses_its_start():
    mount = FakeMount()
    _goto_and_solve(mount, 200.0, 45.0)
    _build(mount)
    assert _points(mount) == 7


def test_the_first_goto_of_a_new_night_gives_no_warning():
    mount = _known_mount()
    now = mount.shared_state.datetime()
    mount.shared_state.datetime.return_value = now + datetime.timedelta(hours=20)
    _slip(mount, 40.0)
    for place in PLACES:
        _goto_and_solve(mount, *place)
    assert _warnings(mount) == []


def test_a_new_mount_and_a_build_give_no_warning():
    mount = FakeMount()
    for place in PLACES:
        _goto_and_solve(mount, *place)
    _slip(mount)
    _build(mount)
    for place in PLACES:
        _goto_and_solve(mount, *place)
    assert _warnings(mount) == []


def test_a_moving_sky_teaches_nothing():
    mount = _built()
    before = _points(mount)
    _arrow_to(mount, 100.0, 50.0)
    for _i in range(5):
        mount.truth = mount.truth.shifted((0.2, 0.0))
        _ticks(mount, 1)
    assert _points(mount) == before


@pytest.mark.parametrize("state", (PHASES.MOUNT_STOPPED, PHASES.MOUNT_TARGET_FOLLOW))
def test_another_state_ends_the_manual_move(state):
    mount = _built()
    _arrow_to(mount, 100.0, 50.0)
    mount.state = state
    next(mount._process_phase(retry_count=1, delay=0.0), None)
    assert not mount._moved_manually


def test_without_the_model_a_manual_move_teaches_nothing():
    mount = _built()
    before = _points(mount)
    mount.model_on = False
    _arrow_to(mount, 100.0, 50.0)
    _ticks(mount, 5)
    assert _points(mount) == before
