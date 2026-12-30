"""The sky simulator (sky_sim.py): the pointing sources, with a fake INDI
client for the mount source."""

import datetime
import json

import numpy as np
import pytest

from PiFinder import calc_utils
from PiFinder.polar_alignment import axis_to_altaz_error
from PiFinder.mount_client.indi_client import IndiProperty
from PiFinder import obslist_formats, sky_sim
from PiFinder.sky_sim import SkySimSettings, SkySimulator
from PiFinder.state import Location
from PiFinder.types.positioning import FailedSolve, SuccessfulSolve

pytestmark = pytest.mark.unit

NOW = datetime.datetime(2026, 11, 11, 22, 0, tzinfo=datetime.timezone.utc)
DEVICE = "Telescope Simulator"


class FakeClient:
    def __init__(self):
        self.listeners = []
        self.position = IndiProperty(
            DEVICE, "EQUATORIAL_EOD_COORD", "number", elements={"RA": 2.0, "DEC": 20.0}
        )

    def add_listener(self, callback):
        self.listeners.append(callback)

    def is_connected(self):
        return True

    def connect(self, timeout=5.0):
        return True

    def devices(self):
        return [DEVICE]

    def device_interface(self, device):
        return 5

    def get_property(self, device, name):
        return self.position if name == "EQUATORIAL_EOD_COORD" else None

    def move(self, ra_hours, dec, state="Ok"):
        """The driver reports a new position."""
        self.position = IndiProperty(
            DEVICE,
            "EQUATORIAL_EOD_COORD",
            "number",
            state=state,
            elements={"RA": ra_hours, "DEC": dec},
        )
        for callback in self.listeners:
            callback("set", DEVICE, "EQUATORIAL_EOD_COORD", self.position)

    def point(self, ra_hours, dec, state="Ok"):
        """The driver reports where the telescope points, without the syncs."""
        prop = IndiProperty(
            DEVICE,
            "EQUATORIAL_PE",
            "number",
            state=state,
            elements={"RA_PE": ra_hours, "DEC_PE": dec},
        )
        for callback in self.listeners:
            callback("set", DEVICE, "EQUATORIAL_PE", prop)

    def locate(self, lon):
        """The driver reports a new longitude (degrees East, 0..360)."""
        prop = IndiProperty(
            DEVICE,
            "GEOGRAPHIC_COORD",
            "number",
            state="Ok",
            elements={"LAT": 50.85, "LONG": lon, "ELEV": 60.0},
        )
        for callback in self.listeners:
            callback("set", DEVICE, "GEOGRAPHIC_COORD", prop)


def _sim(location=None, **settings):
    values = dict(offset_ra_deg=1.5, offset_dec_deg=-0.8, noise_arcsec=0.0, seed=1)
    values.update(settings)
    clock = [1000.0]
    client = FakeClient()
    sim = SkySimulator(
        SkySimSettings(**values),
        lambda: NOW,
        client=client,
        clock=lambda: clock[0],
        location=location,
    )
    return sim, client, clock


def _jnow(solve):
    return calc_utils.j2000_to_jnow(solve.aligned.RA, solve.aligned.Dec, NOW)


def test_solve_is_mount_position_plus_pointing_error():
    sim, _client, clock = _sim()
    solve = sim.next_message()
    assert isinstance(solve, SuccessfulSolve)
    assert _jnow(solve) == pytest.approx((30.0 + 1.5, 20.0 - 0.8), abs=1e-6)
    assert solve.last_solve_success == 1000.0
    # The next solve comes one period later.
    clock[0] += 0.5
    assert sim.next_message() is None
    clock[0] += 0.5
    assert isinstance(sim.next_message(), SuccessfulSolve)


def test_no_solve_while_the_mount_slews():
    sim, client, _clock = _sim()
    client.move(3.0, 25.0, state="Busy")
    assert isinstance(sim.next_message(), FailedSolve)


def test_a_sync_is_tracked_and_a_slew_is_not():
    sim, client, _clock = _sim()
    client.move(2.0, 20.0)
    # A sync: the reported position jumps while the mount stands still.
    client.move(2.1, 19.2)
    assert (sim.source.sync_ra, sim.source.sync_dec) == pytest.approx((1.5, -0.8))
    # The telescope still points where it pointed before the sync.
    assert sim.source.physical(31.5, 19.2) == pytest.approx((30.0, 20.0))
    assert _jnow(sim.next_message()) == pytest.approx((31.5, 19.2), abs=1e-6)
    # A slew: Busy, then the end position. No sync.
    client.move(2.5, 21.0, state="Busy")
    client.move(3.0, 22.0)
    client.move(3.0, 22.0)
    assert (sim.source.sync_ra, sim.source.sync_dec) == pytest.approx((1.5, -0.8))


def test_a_new_location_of_the_mount_is_not_a_sync():
    """The mount gets the true longitude -4.35. Its reported RA moves by the
    change of longitude; the telescope does not move."""
    true_location = Location(lat=50.85, lon=-4.35, lock=True)
    sim, client, clock = _sim(location=lambda: true_location)
    client.move(2.0, 20.0)
    client.move(2.0, 20.0)
    # With longitude 0 the mount reports 4.35° too much RA.
    before = sim.next_message()
    assert _jnow(before) == pytest.approx((30.0 - 4.35 + 1.5, 19.2), abs=1e-6)
    client.locate(355.65)
    client.move(2.0 - 4.35 / 15.0, 20.0)
    assert sim.source.sync_jumps == []
    clock[0] += 1.0
    after = sim.next_message()
    assert _jnow(after) == pytest.approx(_jnow(before), abs=1e-6)
    # A sync after the location still counts.
    client.move(2.1 - 4.35 / 15.0, 19.2)
    assert sim.source.sync_jumps == [pytest.approx((1.5, -0.8))]


def test_the_true_position_of_the_driver_replaces_the_jump_detection():
    """The INDI simulator sends where it points, and jumps from 0,0 to
    its start position with state Ok."""
    sim, client, clock = _sim()
    client.move(0.0, 0.0)
    client.point(0.0, 0.0, state="Idle")
    client.move(0.0, 0.0)
    client.point(2.0, 90.0)
    client.move(2.0, 90.0)
    assert sim.source.sync_jumps == []
    client.point(2.0, 20.0)
    client.move(2.0, 20.0)
    assert _jnow(sim.next_message()) == pytest.approx((31.5, 19.2), abs=1e-6)
    # A sync: the driver reports the solve, and the telescope stands still.
    client.move(2.1, 19.2)
    assert sim.source.sync_jumps == [pytest.approx((1.5, -0.8))]
    clock[0] += 1.0
    assert _jnow(sim.next_message()) == pytest.approx((31.5, 19.2), abs=1e-6)


def test_startup_positions_are_not_a_sync():
    """The driver first reports 0,0 and then the pole, with state Idle."""
    sim, client, _clock = _sim()
    client.move(0.0, 0.0, state="Idle")
    client.move(0.0, 90.0, state="Idle")
    client.move(0.0, 90.0)
    assert (sim.source.sync_ra, sim.source.sync_dec) == (0.0, 0.0)


def test_failures_and_scenario_events():
    sim, _client, clock = _sim(
        failure_rate=0.0,
        events=[{"t": 5, "failure_rate": 1.0}, {"t": 10, "offset_ra_deg": 0.0}],
    )
    assert isinstance(sim.next_message(), SuccessfulSolve)
    clock[0] += 5
    assert isinstance(sim.next_message(), FailedSolve)
    clock[0] += 5
    sim.settings.failure_rate = 0.0
    solve = sim.next_message()
    assert _jnow(solve)[0] == pytest.approx(30.0, abs=1e-6)


def test_noise_is_seeded_and_small():
    first, _c, _k = _sim(noise_arcsec=10.0, seed=7)
    second, _c, _k = _sim(noise_arcsec=10.0, seed=7)
    a, b = first.next_message(), second.next_message()
    assert (a.aligned.RA, a.aligned.Dec) == (b.aligned.RA, b.aligned.Dec)
    ra, dec = _jnow(a)
    assert abs(dec - 19.2) < 60 / 3600
    assert abs(ra - 31.5) < 60 / 3600


def test_settings_from_file(tmp_path):
    path = tmp_path / "sim.json"
    path.write_text(json.dumps({"rate_hz": 2.0, "offset_ra_deg": 0.5}))
    settings = SkySimSettings.load(path)
    assert (settings.rate_hz, settings.offset_ra_deg) == (2.0, 0.5)
    assert SkySimSettings.load("default") == SkySimSettings()
    path.write_text(json.dumps({"bogus": 1}))
    with pytest.raises(ValueError):
        SkySimSettings.load(path)


def test_polar_error_turns_the_mount_pole_onto_the_axis():
    """The mount pole (Dec 90) lands on the axis of the mount: an alt/az
    error that axis_to_altaz_error reads back."""
    sim, _client, _clock = _sim(
        offset_ra_deg=0.0,
        offset_dec_deg=0.0,
        polar_error_alt_deg=0.5,
        polar_error_az_deg=-0.3,
        latitude_deg=50.85,
        longitude_deg=4.35,
    )
    ra, dec = sim.true_pointing(10.0, 90.0, NOW)
    axis = np.array(
        [
            np.cos(np.radians(dec)) * np.cos(np.radians(ra)),
            np.cos(np.radians(dec)) * np.sin(np.radians(ra)),
            np.sin(np.radians(dec)),
        ]
    )
    t = calc_utils.sf_utils.ts.from_datetime(NOW)
    lst = (float(t.gast) * 15.0 + 4.35) % 360.0
    d_alt, d_az = axis_to_altaz_error(axis, 50.85, lst)
    assert d_alt == pytest.approx(0.5, abs=1e-3)
    assert d_az == pytest.approx(-0.3, abs=1e-3)


def test_no_polar_error_keeps_the_position():
    sim, _client, _clock = _sim(offset_ra_deg=0.0, offset_dec_deg=0.0)
    assert sim.true_pointing(123.0, 45.0, NOW) == pytest.approx((123.0, 45.0))
    sim, _client, _clock = _sim(polar_error_alt_deg=1.0)
    with pytest.raises(ValueError):
        sim.true_pointing(123.0, 45.0, NOW)


def test_a_continuous_move_is_not_a_sync():
    sim, client, clock = _sim()
    client.move(2.0, 20.0)
    on = IndiProperty(
        DEVICE, "TELESCOPE_MOTION_WE", "switch", elements={"MOTION_EAST": True}
    )
    off = IndiProperty(
        DEVICE, "TELESCOPE_MOTION_WE", "switch", elements={"MOTION_EAST": False}
    )
    for callback in client.listeners:
        callback("set", DEVICE, "TELESCOPE_MOTION_WE", on)
    client.move(2.1, 20.0)
    client.move(2.2, 20.0)
    assert isinstance(sim.next_message(), FailedSolve)
    for callback in client.listeners:
        callback("set", DEVICE, "TELESCOPE_MOTION_WE", off)
    clock[0] += 3.0
    assert sim.source.sync_ra == 0.0
    solve = sim.next_message()
    assert isinstance(solve, SuccessfulSolve)
    ra, _dec = _jnow(solve)
    assert ra == pytest.approx(2.2 * 15.0 + 1.5, abs=0.01)


def test_attitude_without_polar_error_keeps_the_roll():
    sim, _client, _clock = _sim(offset_ra_deg=0.0, offset_dec_deg=0.0, roll_deg=12.0)
    assert sim.true_attitude(40.0, 20.0, NOW) == pytest.approx((40.0, 20.0, 12.0))


def test_attitude_with_polar_error_matches_the_position():
    sim, _client, _clock = _sim(
        offset_ra_deg=0.0,
        offset_dec_deg=0.0,
        roll_deg=12.0,
        polar_error_alt_deg=1.0,
        polar_error_az_deg=2.0,
        latitude_deg=50.85,
        longitude_deg=4.35,
    )
    ra, dec, roll = sim.true_attitude(40.0, 20.0, NOW)
    assert (ra, dec) == pytest.approx(sim.true_pointing(40.0, 20.0, NOW), abs=1e-6)
    # A tilt of a few degrees turns the roll by a few degrees at most.
    assert roll != pytest.approx(12.0, abs=1e-6)
    assert abs(roll - 12.0) < 5.0


def test_scenario_by_name_and_bad_sources(tmp_path):
    """A name loads sky_sim/NAME.pifinder: a scenario (no objects) or a tour;
    a source without its values fails."""
    assert SkySimSettings.load("clouds").events
    assert SkySimSettings.load("dobsonian").source == "fixed_altaz"
    for name in ("tracking_m31", "pushto_m13", "tour_summer"):
        assert SkySimSettings.load(name).source == "path"
    path = tmp_path / "sim.json"
    for values in (
        {"source": "bogus"},
        {"source": "fixed_radec", "ra_deg": 1.0},
        {"source": "fixed_altaz"},
        {"source": "path", "path": [{"t": 0, "ra": 1.0}]},
    ):
        path.write_text(json.dumps(values))
        with pytest.raises(ValueError):
            SkySimSettings.load(path)


def _scripted(clock_start=1000.0, location=None, **settings):
    values = dict(offset_ra_deg=0.0, offset_dec_deg=0.0, noise_arcsec=0.0, seed=1)
    values.update(settings)
    clock = [clock_start]
    sim = SkySimulator(
        SkySimSettings(**values),
        lambda: NOW,
        clock=lambda: clock[0],
        location=location or (lambda: None),
    )
    return sim, clock


def _j2000(solve):
    return solve.aligned.RA, solve.aligned.Dec


def test_fixed_radec_needs_no_mount():
    sim, _clock = _scripted(source="fixed_radec", ra_deg=10.68, dec_deg=41.27)
    assert _j2000(sim.next_message()) == pytest.approx((10.68, 41.27), abs=1e-6)


def test_altaz_to_radec():
    """The zenith is at Dec = latitude and RA = local sidereal time; due
    south the hour angle is 0."""
    lat, lon = 51.0, 4.0
    lst = (sky_sim._gmst_deg(NOW) + lon) % 360.0
    ra, dec = sky_sim.altaz_to_radec(90.0, 0.0, lat, lon, NOW)
    assert dec == pytest.approx(lat)
    ra, dec = sky_sim.altaz_to_radec(45.0, 180.0, lat, lon, NOW)
    assert (ra, dec) == pytest.approx((lst, lat - 45.0))
    # East of the meridian the hour angle is negative: RA > LST.
    ra, _dec = sky_sim.altaz_to_radec(30.0, 100.0, lat, lon, NOW)
    assert (ra - lst) % 360.0 < 180.0


def test_fixed_altaz_drifts_and_needs_a_location():
    sim, _clock = _scripted(source="fixed_altaz", alt_deg=45.0, az_deg=180.0)
    assert sim.next_message() is None
    sim, _clock = _scripted(
        source="fixed_altaz",
        alt_deg=45.0,
        az_deg=180.0,
        location=lambda: Location(lat=51.0, lon=4.0, lock=True),
    )
    first = _j2000(sim.next_message())
    assert first[1] == pytest.approx(6.0, abs=0.3)
    # One hour later the sky has turned 15 degrees through the view.
    later = NOW + datetime.timedelta(hours=1)
    ra_now, _dec = sky_sim.altaz_to_radec(45.0, 180.0, 51.0, 4.0, NOW)
    ra_later, _dec = sky_sim.altaz_to_radec(45.0, 180.0, 51.0, 4.0, later)
    assert (ra_later - ra_now) % 360.0 == pytest.approx(15.04, abs=0.01)
    # The settings location comes before PiFinder's.
    sim, _clock = _scripted(
        source="fixed_altaz",
        alt_deg=45.0,
        az_deg=180.0,
        lat_deg=-30.0,
        lon_deg=4.0,
        location=lambda: Location(lat=51.0, lon=4.0, lock=True),
    )
    assert _j2000(sim.next_message())[1] == pytest.approx(-75.0, abs=0.3)


def test_path_moves_blurs_and_stops():
    path = [
        {"t": 0, "ra": 100.0, "dec": 0.0},
        {"t": 10, "ra": 100.0, "dec": 0.0},
        {"t": 20, "ra": 110.0, "dec": 0.0},
        {"t": 22, "ra": 120.0, "dec": 0.0},
    ]
    sim, clock = _scripted(source="path", path=path, blur_deg_s=2.0)
    assert _j2000(sim.next_message()) == pytest.approx((100.0, 0.0), abs=1e-6)
    # Half way through the slow leg (1 deg/s): a solve.
    clock[0] += 15
    assert _j2000(sim.next_message()) == pytest.approx((105.0, 0.0), abs=1e-6)
    # The fast leg (5 deg/s): blur.
    clock[0] += 6
    assert isinstance(sim.next_message(), FailedSolve)
    # After the last waypoint the telescope stays there.
    clock[0] += 10
    assert _j2000(sim.next_message()) == pytest.approx((120.0, 0.0), abs=1e-6)


# Tours: the scenario files and the saved tours


@pytest.fixture
def user_tours(monkeypatch, tmp_path):
    monkeypatch.setattr(sky_sim, "USER_SCENARIO_DIR", tmp_path / "sky_sim")
    return tmp_path / "sky_sim"


def test_every_repository_tour_and_scenario_loads(user_tours):
    entries = {t["id"]: t for t in sky_sim.list_tours() if t["origin"] == "repo"}
    assert {"repo:clouds.pifinder", "repo:dobsonian.pifinder"} == {
        i for i, t in entries.items() if t["kind"] == "scenario"
    }
    assert {
        "repo:tracking_m31.pifinder",
        "repo:pushto_m13.pifinder",
        "repo:tour_summer.pifinder",
        "repo:tour_winter.pifinder",
    } == {i for i, t in entries.items() if t["kind"] == "tour"}
    for tour in entries.values():
        assert "error" not in tour, tour
        assert tour["description"], tour["name"]
        assert not tour["deletable"]


def test_a_tour_by_name_has_the_default_timing(user_tours):
    settings = SkySimSettings.load("tracking_m31")
    first, last = settings.path
    assert (first["t"], last["t"]) == (0.0, sky_sim.DWELL_S)
    assert first["name"] == "M 31"
    assert first["ra"] == pytest.approx(10.68, abs=0.01)
    assert settings.offset_ra_deg == 0.0


def test_a_saved_tour_is_a_pifinder_list(user_tours):
    points = [{"ra": 10.0, "dec": 20.0}, {"ra": 12.0, "dec": 21.0, "name": "B"}]
    path = sky_sim.save_tour("my_tour", points)
    assert path == user_tours / "my_tour.pifinder"
    assert json.loads(path.read_text())["version"] == 1
    saved = [t for t in sky_sim.list_tours() if t["deletable"]]
    assert [t["id"] for t in saved] == ["sky_sim:my_tour.pifinder"]
    assert [o["name"] for o in saved[0]["objects"]] == ["Point 1", "B"]
    assert SkySimSettings.load("my_tour").path[2]["ra"] == pytest.approx(12.0)
    assert sky_sim.delete_tour("my_tour")
    assert not sky_sim.delete_tour("my_tour")


@pytest.mark.parametrize(
    "name, points",
    [
        ("tracking_m31", [{"ra": 1.0, "dec": 2.0}]),
        ("clouds", [{"ra": 1.0, "dec": 2.0}]),
        ("../escape", [{"ra": 1.0, "dec": 2.0}]),
        ("", [{"ra": 1.0, "dec": 2.0}]),
        ("no_dec", [{"ra": 1.0}]),
        ("off_sky", [{"ra": 1.0, "dec": 95.0}]),
        ("empty", []),
        ("not_a_list", {"ra": 1.0}),
    ],
)
def test_save_tour_refuses(user_tours, name, points):
    with pytest.raises(ValueError):
        sky_sim.save_tour(name, points)
    assert not user_tours.exists() or not list(user_tours.iterdir())


def test_tour_file_stays_in_its_folder(user_tours):
    assert sky_sim.tour_file("repo:tour_summer.pifinder") is not None
    for tour_id in (
        "repo:nothing.pifinder",
        "repo:clouds.json",
        "repo:../docs/ax/catalog/obslist-formats/example.pifinder",
        "obslists:../x.pifinder",
        "elsewhere:tour_summer.pifinder",
    ):
        assert sky_sim.tour_file(tour_id) is None, tour_id


def test_a_path_from_the_web_page_runs(user_tours):
    values = {
        "source": "path",
        "description": "2 points",
        "rate_hz": 2.0,
        "offset_ra_deg": 0.0,
        "offset_dec_deg": 0.0,
        "noise_arcsec": 0.0,
        "path": [
            {"t": 0, "ra": 10.0, "dec": 20.0},
            {"t": 10, "ra": 12.0, "dec": 20.0},
        ],
    }
    clock = [1000.0]
    simulator = SkySimulator(
        SkySimSettings.from_dict(values),
        lambda: NOW,
        clock=lambda: clock[0],
        name="trajectory",
    )
    assert simulator.status()["name"] == "trajectory"
    assert simulator.status()["source"] == "path"
    # The path starts at the first solve.
    assert isinstance(simulator.next_message(), SuccessfulSolve)
    clock[0] += 5.0
    message = simulator.next_message()
    assert isinstance(message, SuccessfulSolve)
    assert message.camera.RA == pytest.approx(11.0, abs=0.01)
    assert message.camera.Dec == pytest.approx(20.0, abs=0.01)


def test_radec_to_altaz_is_the_inverse_of_altaz_to_radec():
    for alt, az in [(10.0, 20.0), (45.0, 180.0), (80.0, 300.0)]:
        ra, dec = sky_sim.altaz_to_radec(alt, az, 51.0, 4.4, NOW)
        back = sky_sim.radec_to_altaz(ra, dec, 51.0, 4.4, NOW)
        assert back == pytest.approx((alt, az), abs=1e-6)


def _drifting(values, clock):
    values = {
        "offset_ra_deg": 0.0,
        "offset_dec_deg": 0.0,
        "noise_arcsec": 0.0,
        "lat_deg": 51.0,
        "lon_deg": 4.4,
        **values,
    }
    now = lambda: NOW + datetime.timedelta(seconds=clock[0] - 1000.0)  # noqa: E731
    return SkySimulator(SkySimSettings.from_dict(values), now, clock=lambda: clock[0])


def test_without_tracking_the_sky_drifts():
    clock = [1000.0]
    simulator = _drifting(
        {"source": "fixed_radec", "ra_deg": 83.8, "dec_deg": -5.4, "tracking": False},
        clock,
    )
    first = simulator.next_message()
    clock[0] += 3600.0
    later = simulator.next_message()
    # The telescope keeps its alt/az: one hour later it points 15° east in RA.
    assert later.camera.RA - first.camera.RA == pytest.approx(15.04, abs=0.05)
    assert later.camera.Dec == pytest.approx(first.camera.Dec, abs=0.05)
    assert simulator.status()["tracking"] is False


def test_a_tour_publishes_its_position_and_target():
    clock = [1000.0]
    path = [
        {"t": 0, "ra": 10.0, "dec": 20.0, "name": "A"},
        {"t": 10, "ra": 10.0, "dec": 20.0, "name": "A"},
        {"t": 20, "ra": 30.0, "dec": 20.0, "name": "B"},
    ]
    simulator = _drifting(
        {"source": "path", "path": path, "select_objects": True}, clock
    )
    simulator.next_message()
    assert simulator.status()["target"] == {
        "stop": 0,
        "name": "A",
        "ra": 10.0,
        "dec": 20.0,
    }
    assert simulator.status()["position"] == pytest.approx((10.0, 20.0), abs=0.01)
    clock[0] += 15.0
    simulator.next_message()
    # Half way to B, and B is the target.
    assert simulator.status()["target"]["name"] == "B"
    assert simulator.status()["position"][0] == pytest.approx(20.0, abs=0.5)


def test_without_tracking_a_stop_drifts_and_the_next_object_is_reached():
    clock = [1000.0]
    path = [
        {"t": 0, "ra": 10.0, "dec": 20.0},
        {"t": 600, "ra": 10.0, "dec": 20.0},
        {"t": 610, "ra": 30.0, "dec": 20.0},
    ]
    simulator = _drifting({"source": "path", "path": path, "tracking": False}, clock)
    simulator.next_message()
    clock[0] += 590.0
    # Ten minutes on the first object: the sky drifted by about 2.5°.
    drifted = simulator.next_message()
    assert drifted.camera.RA - 10.0 == pytest.approx(2.46, abs=0.1)
    clock[0] += 20.0
    # The telescope arrived on the second object at its time of arrival.
    arrived = simulator.next_message()
    assert arrived.camera.RA == pytest.approx(30.0, abs=0.1)


def test_the_sim_file_of_a_tour_sets_its_timing_and_settings(user_tours):
    tour = sky_sim.scenario_path("pushto_m13")
    assert tour.suffix == ".pifinder"
    values = sky_sim.tour_values(tour, {"noise_arcsec": 99, "blur_deg_s": 5.0}, 1, 1)
    # The "sky_sim" settings win over the values and the timing of the caller.
    assert values["blur_deg_s"] == 2.0
    assert values["noise_arcsec"] == 10
    first_stop, leave, arrive = values["path"][:3]
    assert leave["t"] - first_stop["t"] == 15
    # Vega to M13 is about 22.5°: 7.5 s at 3°/s.
    assert arrive["t"] - leave["t"] == pytest.approx(7.5, abs=0.3)
    # The overrides (the switches of the page) win over the "sky_sim" settings.
    values = sky_sim.tour_values(tour, overrides={"tracking": False})
    assert values["tracking"] is False


def test_the_sky_sim_settings_of_a_tour_cannot_set_the_source(user_tours):
    user_tours.mkdir()
    path = user_tours / "pair.pifinder"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "name": "Pair",
                "objects": [{"catalog_code": "M", "sequence": 31}],
                "sky_sim": {"source": "mount"},
            }
        )
    )
    with pytest.raises(ValueError):
        sky_sim.tour_values(path)
    (bad,) = [t for t in sky_sim.list_tours() if t["name"] == "pair"]
    assert "source" in bad["error"]


def test_a_saved_tour_keeps_its_sky_sim_settings(user_tours):
    points = [{"ra": 10.0, "dec": 20.0}, {"ra": 20.0, "dec": 20.0}]
    path = sky_sim.save_tour("timed", points, {"slew_deg_s": 2.0, "dwell_s": 5})
    data = json.loads(path.read_text())
    assert data["version"] == 1
    assert data["sky_sim"] == {"slew_deg_s": 2.0, "dwell_s": 5}
    # The device reads it as a plain observing list.
    entries = obslist_formats.read_file(str(path)).entries
    assert [e.name for e in entries] == ["Point 1", "Point 2"]
    (tour,) = [t for t in sky_sim.list_tours() if t["deletable"]]
    assert tour["sky_sim"] == {"slew_deg_s": 2.0, "dwell_s": 5}
    times = [p["t"] for p in SkySimSettings.load("timed").path]
    assert times == pytest.approx([0, 5, 9.7, 14.7], abs=0.1)
    # Saved again without timing: no "sky_sim".
    sky_sim.save_tour("timed", points)
    assert "sky_sim" not in json.loads(path.read_text())
    assert sky_sim.delete_tour("timed")
    assert not list(user_tours.iterdir())
    with pytest.raises(ValueError):
        sky_sim.save_tour("bad", points, {"source": "mount"})
    with pytest.raises(ValueError):
        sky_sim.save_tour("bad", points, {"speed": 3})


def test_a_scenario_in_the_obslists_is_not_listed(user_tours, monkeypatch, tmp_path):
    monkeypatch.setattr(sky_sim.utils, "data_dir", tmp_path)
    folder = tmp_path / "obslists"
    folder.mkdir()
    (folder / "empty.pifinder").write_text(
        '{"version": 1, "name": "Empty", "objects": []}'
    )
    assert not [t for t in sky_sim.list_tours() if t["origin"] == "obslists"]


def _path_sim(clock, at_end="hold", blur=2.0):
    path = [
        {"t": 0, "ra": 10.0, "dec": 20.0},
        {"t": 10, "ra": 40.0, "dec": 20.0},
    ]
    return _drifting(
        {"source": "path", "path": path, "at_end": at_end, "blur_deg_s": blur}, clock
    )


@pytest.mark.parametrize("at_end", ["hold", "stop"])
def test_a_path_is_done_after_its_last_waypoint(at_end):
    clock = [1000.0]
    simulator = _path_sim(clock, at_end)
    simulator.next_message()
    assert not simulator.done()
    assert simulator.status()["duration"] == 10.0
    clock[0] += 12.0
    message = simulator.next_message()
    assert simulator.done()
    assert simulator.status()["done"] is True
    # It stays on the last waypoint.
    assert message.camera.RA == pytest.approx(40.0, abs=0.05)


def test_a_looping_path_slews_back_to_the_first_waypoint():
    clock = [1000.0]
    simulator = _path_sim(clock, "loop")
    simulator.next_message()
    # 10 s to the second waypoint, then 10 s back at the same speed.
    assert simulator.duration() == pytest.approx(20.0, abs=0.3)
    clock[0] += 15.0
    simulator.next_message()
    assert not simulator.done()
    assert simulator.position[0] == pytest.approx(25.0, abs=0.5)
    assert simulator.status()["target"]["stop"] == 0
    clock[0] += 7.0
    simulator.next_message()
    # The second round: a fifth of the way to the second waypoint.
    assert simulator.position[0] == pytest.approx(16.0, abs=0.5)


def test_a_bouncing_tour_goes_back_through_its_objects():
    stops = [(10.0, "A"), (20.0, "B"), (30.0, "C")]
    path = []
    t = 0.0
    for i, (ra, name) in enumerate(stops):
        if i:
            t += 5.0
        path.append({"t": t, "ra": ra, "dec": 0.0, "name": name})
        t += 2.0
        path.append({"t": t, "ra": ra, "dec": 0.0, "name": name})
    round_ = sky_sim.path_round(path, "bounce")
    names = [p["name"] for p in round_]
    assert names == ["A", "A", "B", "B", "C", "C", "B", "B", "A"]
    assert [p["t"] for p in round_] == [0, 2, 7, 9, 14, 16, 21, 23, 28]
    assert [p["stop"] for p in round_] == [0, 0, 1, 1, 2, 2, 1, 1, 0]
    loop = sky_sim.path_round(path, "loop")
    assert [p["name"] for p in loop] == ["A", "A", "B", "B", "C", "C", "A"]
    # Back from C to A is 20°, at the 2°/s of the other moves: 10 s.
    assert loop[-1]["t"] == pytest.approx(26.0, abs=0.1)
    # The other ends keep the path, with the stop index.
    held = sky_sim.path_round(path, "hold")
    assert [p["t"] for p in held] == [p["t"] for p in path]
    assert [p["stop"] for p in held] == [0, 0, 1, 1, 2, 2]


def test_a_bad_at_end_is_refused():
    with pytest.raises(ValueError):
        SkySimSettings.from_dict({"source": "mount", "at_end": "explode"})


def test_the_simulated_imu_follows_a_fast_move():
    clock = [1000.0]
    # 30° in 10 s is 3°/s: above the blur limit, so the solves fail.
    simulator = _path_sim(clock, blur=2.0)
    assert simulator.imu_pointing() is None  # before the first solve
    simulator.next_message()
    clock[0] += 5.0
    assert isinstance(simulator.next_message(), FailedSolve)
    clock[0] += 0.2
    pointing = simulator.imu_pointing()
    assert pointing.RA == pytest.approx(25.6, abs=0.5)
    # Not again before IMU_PERIOD_S.
    assert simulator.imu_pointing() is None
    clock[0] += 10.0
    # The telescope does not move: no IMU update.
    assert simulator.imu_pointing() is None


def test_the_target_changes_between_two_solves():
    clock = [1000.0]
    path = [
        {"t": 0, "ra": 10.0, "dec": 20.0, "name": "A"},
        {"t": 5, "ra": 10.0, "dec": 20.0, "name": "A"},
        {"t": 25, "ra": 20.0, "dec": 20.0, "name": "B"},
    ]
    # 0.5°/s: below the blur limit, the solves do not fail.
    simulator = _drifting(
        {"source": "path", "path": path, "rate_hz": 0.1, "blur_deg_s": 2.0}, clock
    )
    simulator.next_message()
    assert simulator.status()["target"]["name"] == "A"
    assert not simulator.status()["moving"]
    assert not simulator.poll_target()
    clock[0] += 5.2
    # No solve is due (one per 10 s), but the target is B now.
    assert simulator.next_message() is None
    assert simulator.poll_target()
    status = simulator.status()
    assert status["target"]["name"] == "B"
    # A slow move: below the blur limit, and still "moving".
    assert status["moving"]
    assert not simulator.poll_target()


def test_a_failed_solve_carries_the_time_of_the_last_success():
    clock = [1000.0]
    simulator = _path_sim(clock, blur=2.0)
    first = simulator.next_message()
    assert isinstance(first, SuccessfulSolve)
    clock[0] += 5.0
    failed = simulator.next_message()
    # 3°/s is above the blur limit: the solve fails, and the mount still
    # sees the last good solve (it syncs on it before a goto).
    assert isinstance(failed, FailedSolve)
    assert failed.last_solve_success == first.last_solve_success == 1000.0
