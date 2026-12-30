"""The pointing model that learns from each goto."""

import json
import random
from dataclasses import replace

import pytest

from PiFinder.mount_client import learning_model as lm
from PiFinder.mount_client import pointing_model as pm
from tests.mount_client.test_pointing_model import _measure, _worst

pytestmark = pytest.mark.unit

TRUTH = pm.PointingModel(True, 120.0, 3.0, 1.0, -0.8, 0.5, 0.05)
START = 1.8e9


def _places(count, seed=1):
    rng = random.Random(seed)
    return [(rng.uniform(-180, 180), rng.uniform(28, 72)) for _i in range(count)]


def _teach(learner, truth, places, start=START, noise=0.01):
    for i, point in enumerate(_measure(truth, places, noise)):
        learner.learn(point, start + 480.0 * i)


def test_some_gotos_around_the_sky_are_enough():
    learner = lm.ModelLearner(True, 51.0)
    assert not learner.ready()
    _teach(learner, TRUTH, _places(8))
    assert learner.ready()
    assert learner.points == 8
    assert _worst(TRUTH, learner.model) < 0.15
    assert learner.rms_deg() < 0.03


def test_one_point_gives_the_zero_points():
    learner = lm.ModelLearner(True, 51.0)
    point = _measure(TRUTH, [(-170.0, 40.0)])[0]
    assert learner.learn(point, START)
    assert learner.model.residual_deg(point) < 0.01
    assert not learner.ready()


def test_many_points_at_one_place_leave_the_rest_of_the_sky_unsure():
    learner = lm.ModelLearner(True, 51.0)
    rng = random.Random(2)
    spot = [(40 + rng.uniform(-3, 3), 50 + rng.uniform(-3, 3)) for _i in range(30)]
    _teach(learner, TRUTH, spot)
    unsure = learner.expected_deg()
    assert unsure > 0.15
    learner.learn(_measure(TRUTH, [(-120.0, 35.0)])[0], learner.learned + 480.0)
    assert learner.expected_deg() < unsure / 1.5


def test_many_points_at_one_place_do_not_spoil_a_good_model():
    learner = lm.ModelLearner(True, 51.0)
    _teach(learner, TRUTH, _places(12))
    good = _worst(TRUTH, learner.model)
    rng = random.Random(3)
    spot = [(40 + rng.uniform(-3, 3), 50 + rng.uniform(-3, 3)) for _i in range(40)]
    _teach(learner, TRUTH, spot, learner.learned)
    assert _worst(TRUTH, learner.model) < good + 0.06


def test_a_second_solve_at_the_same_place_is_no_new_point():
    learner = lm.ModelLearner(True, 51.0)
    first, near, far = _measure(TRUTH, [(40, 50), (40.5, 50.5), (60, 50)])
    assert learner.learn(first, START)
    assert not learner.learn(near, START + 30.0)
    assert learner.learn(near, START + 900.0)
    assert learner.learn(far, START + 930.0)


def test_the_tube_and_the_gears_are_learned():
    truth = replace(TRUTH, bend=0.2, gear_sin=0.12, gear2_cos=-0.1)
    learner = lm.ModelLearner(True, 51.0)
    _teach(learner, truth, _places(60))
    basic = pm.fit(_measure(truth, _places(60), 0.01), True)
    assert _worst(truth, learner.model) < _worst(truth, basic) / 2


def test_a_moved_mount_gets_new_zero_points_and_then_a_new_tilt():
    learner = lm.ModelLearner(True, 51.0)
    _teach(learner, TRUTH, _places(15))
    moved = replace(TRUTH, index_a=-30.0, index_b=5.0, tilt_x=0.3, tilt_y=-0.1)
    _teach(learner, moved, _places(1, 5), learner.learned)
    assert _worst(moved, learner.model) < 2.0
    _teach(learner, moved, _places(6, 6), learner.learned)
    assert _worst(moved, learner.model) < 0.15


def test_a_wrong_solve_costs_one_goto():
    learner = lm.ModelLearner(True, 51.0)
    _teach(learner, TRUTH, _places(15))
    cone = learner.model.cone
    wrong = replace(_measure(TRUTH, [(20, 50)])[0], a=100.0, b=20.0)
    learner.learn(wrong, learner.learned + 480.0)
    assert learner.model.cone == pytest.approx(cone, abs=1e-6)
    _teach(learner, TRUTH, _places(3, 7), learner.learned)
    assert _worst(TRUTH, learner.model) < 0.2


def test_a_new_setup_keeps_the_errors_of_the_mount():
    learner = lm.ModelLearner(True, 51.0)
    _teach(learner, TRUTH, _places(15))
    learner.new_setup()
    assert learner.points == 0
    assert learner.model.tilt_deg == 0.0
    assert learner.model.cone == pytest.approx(0.5, abs=0.05)


DAY = 22 * 3600.0


def test_the_model_of_a_mount_that_did_not_move_stays_the_next_night():
    learner = lm.ModelLearner(True, 51.0)
    _teach(learner, TRUTH, _places(15))
    evening = learner.learned + DAY
    assert learner.stale(evening) and not learner.stale(learner.learned + 3600.0)
    first, second, third = _measure(TRUTH, _places(3, 8))
    learner.learn(first, evening)
    assert learner.points == 1
    assert not learner.stale(evening)
    assert _worst(TRUTH, learner.model) < 0.15
    # More points must confirm it.
    unsure = learner.expected_deg()
    assert unsure > 0.5 and not learner.ready()
    learner.learn(second, evening + 480.0)
    learner.learn(third, evening + 960.0)
    assert learner.expected_deg() < unsure / 2


def test_a_new_setup_the_next_night_forgets_the_tilt():
    learner = lm.ModelLearner(True, 51.0)
    _teach(learner, TRUTH, _places(15))
    evening = learner.learned + DAY
    moved = replace(TRUTH, index_a=-30.0, index_b=5.0, tilt_x=-0.5, tilt_y=0.6)
    learner.learn(_measure(moved, [(20.0, 50.0)])[0], evening)
    assert learner.points == 1
    assert learner.model.tilt_deg < 0.1
    assert learner.model.cone == pytest.approx(0.5, abs=0.05)


def test_a_mount_that_only_seems_to_stand_still_gets_its_new_tilt():
    learner = lm.ModelLearner(True, 51.0)
    _teach(learner, TRUTH, _places(15))
    evening = learner.learned + DAY
    place = pm.Point(20.0, 50.0, *TRUTH.to_mount(20.0, 50.0))
    moved = replace(TRUTH, tilt_x=-0.3, tilt_y=0.9)
    d_a, d_b = moved.shift_at(place)
    moved = replace(moved, index_a=moved.index_a + d_a, index_b=moved.index_b + d_b)
    learner.learn(place, evening)
    _teach(learner, moved, _places(5, 9), evening + 480.0)
    assert _worst(moved, learner.model) < 0.2


def test_a_camera_mounted_again_gets_a_new_cone_error():
    learner = lm.ModelLearner(True, 51.0)
    _teach(learner, TRUTH, _places(15))
    evening = learner.learned + DAY
    truth = replace(TRUTH, index_a=10.0, tilt_x=0.2, cone=0.0)
    _teach(learner, truth, _places(6, 10), evening)
    assert learner.model.cone == pytest.approx(0.0, abs=0.12)
    assert _worst(truth, learner.model) < 0.2


def test_a_small_bump_is_corrected_in_some_gotos():
    learner = lm.ModelLearner(True, 51.0)
    _teach(learner, TRUTH, _places(15))
    bumped = replace(TRUTH, tilt_x=TRUTH.tilt_x + 0.25, index_a=TRUTH.index_a + 0.1)
    _teach(learner, bumped, _places(5, 11), learner.learned + 480.0)
    assert _worst(bumped, learner.model) < 0.12


BUILD = [(140, 45), (170, 35), (50, 65), (110, 50), (-130, 65), (-70, 50), (-10, 35)]


@pytest.mark.parametrize(
    "first",
    [
        [],
        [(0, 85), (140, 45), (140, 48)],
        [(0, 84), (120, 83), (-160, 84.5)],
        [(140, 45), (60, 60), (20, 84)],
        [(0, 88), (120, 86), (-160, 89)],
    ],
)
@pytest.mark.parametrize("tilt", [(1.5, -1.2), (-2.5, 0.4), (0.0, 0.0)])
def test_the_first_points_do_not_spoil_a_build(first, tilt):
    truth = pm.PointingModel(True, 77.0, 2.0, *tilt)
    known = lm.ModelLearner(True, 51.0)
    _teach(known, truth, first, noise=0.002)
    points = _measure(truth, BUILD, 0.002)
    learner = lm.learner_of(points, known, START + 3600.0)
    assert learner.rms_deg() < 0.006
    assert _worst(truth, learner.model) < 0.04


def _wrong_first(truth, size=4.3) -> pm.Point:
    """A solve and a mount position that do not belong together, as after a
    change of the mount's location."""
    point = _measure(truth, [(0.0, 51.0)])[0]
    return replace(
        point, mount_a=point.mount_a + size, mount_b=point.mount_b - size / 4
    )


def test_a_wrong_first_point_does_not_spoil_a_build():
    known = lm.ModelLearner(True, 51.0)
    known.learn(_wrong_first(TRUTH), START)
    _teach(known, TRUTH, [(140, 45), (143, 47)], START + 60.0, 0.002)
    points = _measure(TRUTH, BUILD, 0.002)
    learner = lm.learner_of(points, known, START + 3600.0)
    assert learner.rms_deg() < 0.006
    assert _worst(TRUTH, learner.model) < 0.04


@pytest.mark.parametrize("change", [-3.0, 3.0])
def test_wrong_known_terms_do_not_spoil_a_build(change):
    known = lm.ModelLearner(True, 51.0)
    wrong = replace(TRUTH, cone=TRUTH.cone + change)
    _teach(known, wrong, _places(16), noise=0.002)
    known.kind = pm.ALTAZ
    points = _measure(TRUTH, BUILD, 0.002)
    learner = lm.learner_of(points, known, START + 7200.0)
    assert learner.points == len(BUILD)
    assert learner.ready()
    assert learner.kind == pm.ALTAZ
    assert _worst(TRUTH, learner.model) < 0.04


@pytest.mark.parametrize("seed", range(6))
@pytest.mark.parametrize("size", [4.3, 20.0, 90.0])
def test_a_wrong_first_point_goes_after_some_gotos(seed, size):
    learner = lm.ModelLearner(True, 51.0)
    learner.learn(_wrong_first(TRUTH, size), START)
    _teach(learner, TRUTH, _places(8, seed), START + 480.0)
    assert _worst(TRUTH, learner.model) < 0.15
    assert learner.rms_deg() < 0.03


def test_a_solve_at_the_zenith_is_no_point():
    learner = lm.ModelLearner(True, 51.0)
    assert not learner.learn(_measure(TRUTH, [(20.0, 88.0)])[0], START)
    assert learner.points == 0


def test_a_bad_number_is_no_point():
    learner = lm.ModelLearner(True, 51.0)
    assert not learner.learn(pm.Point(float("nan"), 40.0, 10.0, 40.0), START)
    assert learner.points == 0


def test_a_clock_that_goes_back_does_no_harm():
    learner = lm.ModelLearner(True, 51.0)
    _teach(learner, TRUTH, _places(8))
    learner.learn(_measure(TRUTH, [(10.0, 45.0)])[0], START - 1e6)
    assert _worst(TRUTH, learner.model) < 0.15


def test_the_store_keeps_the_learner_of_one_mount(tmp_path):
    path = tmp_path / "data" / lm.FILE_NAME
    learner = lm.ModelLearner(True, 51.0)
    _teach(learner, TRUTH, _places(6))
    lm.ModelStore(path).save("LX200 OnStep", learner)
    store = lm.ModelStore(path)
    loaded = store.load("LX200 OnStep")
    assert loaded.to_dict() == learner.to_dict()
    assert loaded.expected_deg() == pytest.approx(learner.expected_deg())
    assert store.load("SAL-33") is None


@pytest.mark.parametrize(
    "change",
    [
        {"terms": {}},
        {"covariance": [[1.0]]},
        {"covariance": None},
        {"points": "x"},
        {"lat": float("nan")},
        {"learned": float("inf")},
    ],
)
def test_a_damaged_learner_gives_no_model(tmp_path, change):
    path = tmp_path / lm.FILE_NAME
    data = {**lm.ModelLearner(True, 51.0).to_dict(), **change}
    path.write_text(json.dumps({"mount": "m", "learner": data}))
    assert lm.ModelStore(path).load("m") is None


@pytest.mark.parametrize(
    "text", ["", "[]", '{"mount": "m"}', '{"mount": "m", "model": {"altaz": true}}']
)
def test_a_damaged_file_gives_no_model(tmp_path, text):
    path = tmp_path / lm.FILE_NAME
    path.write_text(text)
    assert lm.ModelStore(path).load("m") is None


# A point after a manual move


def _manual(learner, point, now):
    """True when the model learned from the point."""
    return learner.accept_manual(point, now) and learner.learn(point, now)


def _taught(count=6):
    learner = lm.ModelLearner(True, 51.0)
    _teach(learner, TRUTH, _places(count))
    return learner


def _wrong(point, d_a=6.0, d_b=-4.0):
    return replace(point, mount_a=point.mount_a + d_a, mount_b=point.mount_b + d_b)


def test_a_manual_move_teaches_a_model_that_knows_the_mount():
    learner = _taught()
    points = learner.points
    good = _measure(TRUTH, [(-80.0, 45.0)], 0.01)[0]
    assert _manual(learner, good, learner.learned + 60.0)
    assert learner.points == points + 1


@pytest.mark.parametrize("count", (0, 1, 3))
def test_a_manual_move_does_not_teach_a_model_with_few_points(count):
    learner = _taught(count)
    point = _measure(TRUTH, [(-80.0, 45.0)])[0]
    assert not _manual(learner, point, learner.learned + 60.0)
    assert learner.points == count


def test_a_manual_move_does_not_teach_a_model_of_an_earlier_night():
    learner = _taught()
    point = _measure(TRUTH, [(-80.0, 45.0)])[0]
    assert not learner.accept_manual(point, learner.learned + lm.MAX_AGE_S + 60.0)


def test_one_wrong_point_after_a_manual_move_changes_nothing():
    learner = _taught()
    good = _worst(TRUTH, learner.model)
    first, second = _measure(TRUTH, [(-80.0, 45.0), (-40.0, 60.0)], 0.01)
    now = learner.learned
    assert not _manual(learner, _wrong(first), now + 60.0)
    assert _worst(TRUTH, learner.model) == good
    assert _manual(learner, second, now + 200.0)
    assert _worst(TRUTH, learner.model) < good + 0.05


def test_two_manual_moves_with_the_same_error_show_that_the_mount_moved():
    learner = _taught()
    points = learner.points
    moved = TRUTH.shifted((6.0, 0.0))
    first, second = _measure(moved, [(-80.0, 45.0), (-40.0, 60.0)], 0.01)
    now = learner.learned
    assert not _manual(learner, first, now + 60.0)
    assert _manual(learner, second, now + 200.0)
    assert learner.points == points + 2
    assert _worst(moved, learner.model) < 0.8


def test_the_same_place_does_not_confirm_a_wrong_point():
    learner = _taught()
    first, near = _measure(TRUTH, [(-80.0, 45.0), (-79.5, 45.2)], 0.01)
    now = learner.learned
    assert not _manual(learner, _wrong(first), now + 60.0)
    assert not _manual(learner, _wrong(near), now + 120.0)


def test_two_wrong_points_with_other_errors_change_nothing():
    learner = _taught()
    good = _worst(TRUTH, learner.model)
    first, second = _measure(TRUTH, [(-80.0, 45.0), (-40.0, 60.0)], 0.01)
    now = learner.learned
    assert not _manual(learner, _wrong(first), now + 60.0)
    assert not _manual(learner, _wrong(second, -5.0, 3.0), now + 200.0)
    assert _worst(TRUTH, learner.model) == good


def test_a_goto_removes_the_point_that_waits():
    learner = _taught()
    first, goto, second = _measure(
        TRUTH, [(-80.0, 45.0), (10.0, 40.0), (-40.0, 60.0)], 0.01
    )
    now = learner.learned
    assert not _manual(learner, _wrong(first), now + 60.0)
    assert learner.learn(goto, now + 120.0)
    assert not _manual(learner, _wrong(second), now + 200.0)
