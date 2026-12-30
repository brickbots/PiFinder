"""The kind of a mount from its points (mount_kind.py)."""

import random
from dataclasses import replace

import pytest

from PiFinder.mount_client import pointing_model as pm
from PiFinder.mount_client.mount_kind import KindFinder, side_of

pytestmark = pytest.mark.unit

LAT = 51.0
KINDS = (pm.ALTAZ, pm.EQUATORIAL, pm.EQUATORIAL_FLIPS)
# Common errors of a small mount.
ERRORS = dict(
    index_a=4.0, index_b=1.0, tilt_x=0.8, tilt_y=-0.5, cone=0.5, axes=0.1, lat=LAT
)


class Night:
    """Gotos of a mount of one kind, with the errors of the plate solves and
    of the gears."""

    def __init__(self, kind, seed=1, reports_side=False, **errors):
        self.random = random.Random(seed)
        self.reports_side = reports_side
        self.kind, self.finder = kind, KindFinder()
        self.truth = pm.PointingModel(kind == pm.ALTAZ, **(errors or ERRORS))
        self.now = 1_000_000.0

    def goto(self, off=(0.0, 0.0)):
        frame = pm.Frame(self.truth.altaz, LAT, self.random.uniform(0.0, 360.0))
        horizon = pm.Frame(True, LAT, frame.lst)
        place = self.random.uniform(-180.0, 180.0), self.random.uniform(25.0, 75.0)
        ra, dec = horizon.to_radec(*place)
        a, b = frame.from_radec(ra, dec)
        side = side_of(a) if self.kind == pm.EQUATORIAL_FLIPS else 1
        mount_a, mount_b = self.truth.to_mount(a, b, side)
        mount = frame.to_radec(
            mount_a + self.random.gauss(off[0], 0.02),
            mount_b + self.random.gauss(off[1], 0.02),
        )
        points = [
            pm.Point(*f.from_radec(ra, dec), *f.from_radec(*mount))
            for f in (horizon, pm.Frame(False, LAT, frame.lst))
        ]
        if self.reports_side:
            points[1] = replace(points[1], side=side)
        self.now += 300.0
        self.finder.add(*points, self.reports_side, LAT, self.now)
        return self.finder.find()


@pytest.mark.parametrize("seed", range(6))
@pytest.mark.parametrize("kind", KINDS)
def test_the_points_show_the_kind(kind, seed):
    night = Night(kind, seed)
    found = [night.goto() for _goto in range(14)]
    assert found[:2] == [None, None]
    assert found[-1] == kind
    if kind != pm.EQUATORIAL_FLIPS:
        assert set(found) == {None, kind}
    else:
        assert pm.ALTAZ not in found


@pytest.mark.parametrize("seed", range(3))
def test_a_reported_side_needs_no_flips(seed):
    night = Night(pm.EQUATORIAL_FLIPS, seed, reports_side=True)
    found = [night.goto() for _goto in range(14)]
    assert found[-1] == pm.EQUATORIAL
    assert set(found) == {None, pm.EQUATORIAL}


@pytest.mark.parametrize("seed", range(6))
@pytest.mark.parametrize("kind", KINDS)
def test_small_errors_give_no_wrong_kind(kind, seed):
    night = Night(kind, seed, index_a=0.2, index_b=0.1, tilt_x=0.03, cone=0.02)
    found = {night.goto() for _goto in range(20)}
    wrong = {pm.ALTAZ: {pm.EQUATORIAL, pm.EQUATORIAL_FLIPS}}.get(kind, {pm.ALTAZ})
    assert not found & wrong


@pytest.mark.parametrize("kind", (pm.ALTAZ, pm.EQUATORIAL))
def test_one_wrong_solve_does_not_change_the_kind(kind):
    night = Night(kind)
    for _goto in range(12):
        night.goto()
    assert night.goto(off=(8.0, -5.0)) == kind
    assert {night.goto() for _goto in range(6)} == {kind}


@pytest.mark.parametrize("seed", range(3))
@pytest.mark.parametrize(
    "old, new",
    [
        (pm.ALTAZ, pm.EQUATORIAL),
        (pm.ALTAZ, pm.EQUATORIAL_FLIPS),
        (pm.EQUATORIAL, pm.ALTAZ),
    ],
)
def test_the_kind_changes_with_the_mode_of_the_mount(old, new, seed):
    night = Night(old, seed)
    for _goto in range(40):
        night.goto()
    assert night.finder.find() == old
    night.kind = new
    night.truth = pm.PointingModel(new == pm.ALTAZ, **ERRORS)
    assert [night.goto() for _goto in range(50)][-1] == new


def test_a_sync_moves_the_points():
    night = Night(pm.ALTAZ, index_a=30.0, tilt_x=0.8, cone=0.5)
    for _goto in range(10):
        night.goto()
    before = night.finder.points(pm.ALTAZ)
    night.finder.shift((-30.0, 0.5), (1.0, 2.0))
    for old, new in zip(before, night.finder.points(pm.ALTAZ)):
        assert new.mount_a == pytest.approx(pm.wrap180(old.mount_a - 30.0))
        assert new.mount_b == pytest.approx(old.mount_b + 0.5)
    night.truth = night.truth.shifted((-30.0, 0.5))
    assert {night.goto() for _goto in range(6)} == {pm.ALTAZ}


def test_no_point_near_a_pole():
    finder = KindFinder()
    near, far = pm.Point(0.0, 87.0, 0.0, 87.0), pm.Point(0.0, 40.0, 0.0, 40.0)
    finder.add(near, far, False, LAT, 1.0)
    finder.add(far, near, False, LAT, 1.0)
    assert finder.points(pm.ALTAZ) == []
    finder.add(far, far, False, LAT, 1.0)
    assert len(finder.points(pm.ALTAZ)) == 1
    finder.clear()
    assert finder.points(pm.ALTAZ) == [] and finder.find() is None
