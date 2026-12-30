"""The integrator loop uses the movement of the mount during a goto."""

import threading
import time
from queue import Queue

import pytest
import quaternion

from PiFinder import integrator
from PiFinder.pointing_model import mount_dead_reckoning
from PiFinder.pointing_model.quaternion_transforms import axis_angle2quat
from PiFinder.state import SharedStateObj
from PiFinder.types.positioning import (
    ImuSample,
    Pointing,
    SolveSource,
    SuccessfulSolve,
)
from tests.test_mount_dead_reckoning import UTC, _j2000, _status

pytestmark = pytest.mark.integration


def _wait(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_a_goto_moves_the_published_position(monkeypatch):
    """The IMU stands still during the goto. It then turns the wrong way, and
    counts again only some seconds after the stop."""
    monkeypatch.setattr(integrator.MultiprocLogging, "configurer", lambda q: None)
    monkeypatch.setattr(mount_dead_reckoning, "SETTLE_S", 1.0)
    shared_state = SharedStateObj()
    shared_state.set_datetime(UTC)
    solves: Queue = Queue()
    # The integrator stops when the shared state is gone.
    test_over = threading.Event()
    real_power_state = shared_state.power_state

    def power_state():
        if test_over.is_set():
            raise EOFError("test over")
        return real_power_state()

    monkeypatch.setattr(shared_state, "power_state", power_state)

    def imu(turn_rad: float) -> None:
        quat = axis_angle2quat([0, 0, 1], turn_rad)
        shared_state.set_imu(ImuSample(quat, time.monotonic(), 3, False))

    def mount(ra: float, dec: float, **values) -> None:
        status = _status(ra, dec, time.monotonic(), **values)
        shared_state.set_mount_status(status)

    def near(ra: float, dec: float) -> bool:
        solution = shared_state.solution()
        here = solution and solution.pointing.aligned.estimate
        ra, dec = _j2000(ra, dec)
        return bool(here) and abs(here.RA - ra) < 0.05 and abs(here.Dec - dec) < 0.05

    runner = threading.Thread(
        target=integrator.integrator,
        args=(shared_state, solves, Queue(), None),
        daemon=True,
    )
    runner.start()
    try:
        imu(0.0)
        mount(80.0, 20.0)
        now = time.monotonic()
        here = Pointing(*_j2000(80.0, 20.0), 10.0)
        solves.put(
            SuccessfulSolve(
                camera=here,
                aligned=here,
                imu_anchor=quaternion.one,
                last_solve_attempt=now,
                last_solve_success=now,
            )
        )
        assert _wait(lambda: near(80.0, 20.0))
        time.sleep(0.5)

        for ra, dec in ((90.0, 25.0), (110.0, 35.0), (140.0, 50.0)):
            mount(ra, dec, moving=True)
            assert _wait(lambda: near(ra, dec)), (ra, dec)
            assert shared_state.solution().solve_source == SolveSource.MOUNT

        mount(140.0, 50.0)
        imu(0.3)
        time.sleep(0.4)
        assert near(140.0, 50.0)

        # The IMU starts from the end of the goto, without its false turn.
        time.sleep(1.2)
        assert near(140.0, 50.0)
        imu(0.4)
        assert _wait(lambda: shared_state.solution().solve_source == SolveSource.IMU)
        assert not near(140.0, 50.0)
    finally:
        test_over.set()
        runner.join(timeout=10)
    assert not runner.is_alive(), "the integrator did not stop"
