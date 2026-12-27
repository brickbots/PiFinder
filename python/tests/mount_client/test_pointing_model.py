"""The pointing model: the fit, the plan of the points and the file."""

import math
import random

import numpy as np
import pytest

from PiFinder.mount_client import pointing_model as pm

pytestmark = pytest.mark.unit

LAT = 51.0
FRAME = pm.Frame(True, LAT, 120.0)
EQ_FRAME = pm.Frame(False, LAT, 120.0)


def _sky_angle(a, b) -> float:
    dot = float(np.dot(pm._vector(*a), pm._vector(*b)))
    return math.degrees(math.acos(max(-1.0, min(1.0, dot))))


def _measure(truth, targets, noise=0.0, side=1, seed=1):
    rng = random.Random(seed)
    points = []
    for a, b in targets:
        mount_a, mount_b = truth.to_mount(a, b, side)
        points.append(
            pm.Point(
                a,
                b,
                mount_a + rng.gauss(0, noise) / math.cos(math.radians(b)),
                mount_b + rng.gauss(0, noise),
                side,
            )
        )
    return points


def _worst(truth, model, side=1) -> float:
    """The largest goto error (degrees on the sky) over the sky."""
    worst = 0.0
    for a in range(0, 360, 20):
        for b in range(15, 80, 8):
            sent = model.to_mount(a, b, side)
            worst = max(worst, _sky_angle(truth.to_sky(*sent, side), (a, b)))
    return worst


def test_the_frames_go_there_and_back():
    for frame in (FRAME, EQ_FRAME):
        for ra in range(0, 360, 37):
            for dec in (-30.0, 0.0, 45.0, 80.0):
                back = frame.to_radec(*frame.from_radec(ra, dec))
                assert _sky_angle(back, (ra, dec)) < 1e-6


def test_the_altaz_frame_agrees_with_the_altitude_of_pifinder():
    import datetime

    from PiFinder import calc_utils
    from PiFinder.mount_client.control import local_sidereal_deg

    dt = datetime.datetime(2026, 12, 22, 20, 0, tzinfo=datetime.timezone.utc)
    frame = pm.Frame(True, LAT, local_sidereal_deg(dt, 4.0))
    alt, az = calc_utils.FastAltAz(LAT, 4.0, dt).radec_to_altaz(80.0, 30.0)
    a, b = frame.from_radec(80.0, 30.0)
    assert b == pytest.approx(alt, abs=0.02)
    assert pm.wrap180(a - az) == pytest.approx(0.0, abs=0.03)


@pytest.mark.parametrize("side", [1, -1])
def test_to_sky_is_the_inverse_of_to_mount(side):
    model = pm.PointingModel(True, 40.0, -3.0, 2.0, -1.0, 0.7, 0.1)
    for a in range(0, 360, 30):
        for b in (0.0, 30.0, 60.0, 80.0):
            back = model.to_sky(*model.to_mount(a, b, side), side)
            assert _sky_angle(back, (a, b)) < 1e-6


@pytest.mark.parametrize("index", [0.0, 75.0, 179.0])
def test_the_fit_removes_tilt_and_cone(index):
    truth = pm.PointingModel(True, index, 1.0, 1.5, -0.8, 0.6, 0.0)
    targets = [(10.0, 45.0)] + pm.plan(10.0, FRAME, 35.0, 65.0)
    model = pm.fit(_measure(truth, targets, noise=0.01), True)
    assert pm.usable(model)
    assert model.points == 7
    assert model.cone == pytest.approx(0.6, abs=0.1)
    assert model.tilt_deg == pytest.approx(truth.tilt_deg, abs=0.1)
    # One index shift, as after one sync, is off by degrees.
    one = pm.fit(_measure(truth, targets[:1]), True)
    assert _worst(truth, one) > 1.5
    assert _worst(truth, model) < 0.15


def test_the_fit_of_a_german_mount_uses_both_sides():
    truth = pm.PointingModel(False, 2.0, -0.5, 0.8, 0.4, 0.5, 0.05)
    east = _measure(truth, [(-60, 20), (-30, 50), (-80, 65)], 0.005, side=1)
    west = _measure(truth, [(60, 10), (30, 40), (75, 60)], 0.005, side=-1, seed=2)
    model = pm.fit(east + west, False)
    assert model.cone == pytest.approx(0.5, abs=0.1)
    for side in (1, -1):
        for a, b in ((-50, 30), (40, 55), (20, 5)):
            sent = model.to_mount(a, b, side)
            assert _sky_angle(truth.to_sky(*sent, side), (a, b)) < 0.1


def test_a_declination_shift_that_does_not_flip():
    truth = pm.PointingModel(False, 1.5, 0.0, 1.0, 1.4, 0.0, 0.0, -0.8)
    east = _measure(truth, [(-60, 20), (-30, 50), (-80, 65)], 0.005, side=-1)
    west = _measure(truth, [(60, 10), (30, 40), (75, 60)], 0.005, side=1, seed=2)
    model = pm.fit(east + west, False)
    assert model.rms_deg < 0.05
    for side, places in ((-1, ((-50, 30), (-20, 5))), (1, ((40, 55), (70, 25)))):
        for a, b in places:
            sent = model.to_mount(a, b, side)
            assert _sky_angle(truth.to_sky(*sent, side), (a, b)) < 0.1


def test_one_point_gives_only_an_index_shift():
    model = pm.fit([pm.Point(100.0, 45.0, 130.0, 47.0)], True)
    assert model.to_mount(100.0, 45.0) == pytest.approx((130.0, 47.0), abs=0.01)
    assert model.tilt_deg < 0.05
    assert abs(model.cone) < 0.05
    assert not pm.usable(model)


def test_one_wrong_solve_is_dropped():
    truth = pm.PointingModel(True, 5.0, 0.2, 1.0, 0.5, 0.4)
    points = _measure(truth, [(10.0, 45.0)] + pm.plan(10.0, FRAME, 35.0, 65.0), 0.005)
    wrong = points[3]
    points[3] = pm.Point(wrong.a + 20.0, wrong.b - 9.0, wrong.mount_a, wrong.mount_b)
    model = pm.fit(points, True)
    assert model.points == 6
    assert _worst(truth, model) < 0.15


def test_points_without_a_pattern_are_not_usable():
    rng = random.Random(3)
    points = [
        pm.Point(a, 45.0, a + rng.uniform(-9, 9), 45.0 + rng.uniform(-9, 9))
        for a in range(0, 360, 60)
    ]
    assert not pm.usable(pm.fit(points, True))


def test_a_shift_puts_the_model_on_a_point():
    model = pm.PointingModel(True, 5.0, 0.2, 1.0, 0.5, 0.4)
    point = pm.Point(80.0, 50.0, 120.0, 48.0)
    assert model.shifted(model.shift_at(point)).residual_deg(point) < 1e-9


def test_the_plan_goes_around_the_sky_at_different_altitudes():
    points = pm.plan(200.0, FRAME, 35.0, 65.0)
    assert len(points) == 6
    assert {alt for _az, alt in points} == {35.0, 50.0, 65.0}
    azimuths = sorted(az for az, _alt in points)
    gaps = [b - a for a, b in zip(azimuths, azimuths[1:])]
    assert max(gaps) <= 80.0


@pytest.mark.parametrize("lat", [-34.0, 0.0, 51.0, 65.0])
def test_the_plan_of_a_german_mount_flips_one_time(lat):
    frame = pm.Frame(False, lat, 0.0)
    for start in range(0, 360, 45):
        points = pm.plan(start, frame, 35.0, 65.0, german=True)
        assert len(points) >= pm.MIN_POINTS
        places = [pm._swap(az, alt, lat) for az, alt in points]
        assert all(abs(dec) <= 80.0 and abs(ha) >= 5.0 for ha, dec in places)
        sides = [ha < 0 for ha, _dec in places]
        assert sum(a != b for a, b in zip(sides, sides[1:])) <= 1


@pytest.mark.parametrize("altaz, lat", [(True, 51.0), (False, 51.0), (False, -35.0)])
def test_the_tube_and_the_gears_have_an_exact_inverse(altaz, lat):
    small = (0.2, -0.1, 0.1, 0.08, -0.07, 0.05, 0.04, -0.05)
    model = pm.PointingModel(altaz, 20.0, 1.0, 1.5, -1.0, 0.5, 0.1, 0.0, *small, lat)
    for a, b in ((-150.0, 20.0), (10.0, 70.0), (100.0, -30.0), (60.0, 80.0)):
        assert _sky_angle(model.to_sky(*model.to_mount(a, b)), (a, b)) < 1e-4


def test_a_bent_tube_points_down():
    model = pm.PointingModel(True, bend=0.1)
    assert model.to_sky(0.0, 0.0)[1] == pytest.approx(0.1, abs=1e-3)
    # An equatorial mount on the meridian: declination and altitude move
    # together south of the zenith.
    model = pm.PointingModel(False, bend=0.1, lat=51.0)
    assert model.to_sky(0.0, -39.0)[1] == pytest.approx(-38.9, abs=1e-3)
