"""The integrator takes its solves from the sky simulator, with no camera,
no solver and no INDI server."""

import threading
import time
from queue import Queue

import pytest

from PiFinder import integrator
from PiFinder.state import SharedStateObj

pytestmark = pytest.mark.integration


def test_integrator_publishes_the_simulated_pointing(monkeypatch):
    # The integrator process sets up queue logging; this thread does not.
    monkeypatch.setattr(integrator.MultiprocLogging, "configurer", lambda q: None)
    shared_state = SharedStateObj()
    # The integrator stops when the shared state is gone. The test uses
    # that to stop the thread, so it does not run during the later tests.
    test_over = threading.Event()
    real_power_state = shared_state.power_state

    def power_state():
        if test_over.is_set():
            raise EOFError("test over")
        return real_power_state()

    shared_state.power_state = power_state
    runner = threading.Thread(
        target=integrator.integrator,
        args=(shared_state, Queue(), Queue(), None),
        kwargs={"sky_sim": "tracking_m31"},
        daemon=True,
    )
    runner.start()
    try:
        deadline = time.monotonic() + 15
        pointing = None
        while time.monotonic() < deadline:
            solution = shared_state.solution()
            if solution is not None and solution.pointing.aligned.estimate is not None:
                pointing = solution.pointing.aligned.estimate
                break
            time.sleep(0.1)
    finally:
        test_over.set()
        runner.join(timeout=10)
    assert not runner.is_alive(), "the integrator did not stop"
    assert pointing is not None, "no solve from the sky simulator"
    assert pointing.RA == pytest.approx(10.6847, abs=0.05)
    assert pointing.Dec == pytest.approx(41.2687, abs=0.05)


class Recorder:
    def __init__(self):
        self.sky_sim = "unset"

    def set_sky_sim(self, value):
        self.sky_sim = value

    def datetime(self):
        return None

    def location(self):
        return None


def test_a_web_command_starts_and_stops_the_simulator():
    shared_state = Recorder()
    console = Queue()
    simulator = integrator._sky_sim_command(
        ("sky_sim_start", {"name": "tracking_m31"}), None, shared_state, console
    )
    assert simulator is not None
    assert shared_state.sky_sim["name"] == "tracking_m31"
    custom = {"source": "fixed_radec", "ra_deg": 1.0, "dec_deg": 2.0}
    simulator = integrator._sky_sim_command(
        ("sky_sim_start", {"name": "point", "settings": custom}),
        simulator,
        shared_state,
        console,
    )
    assert simulator.settings.ra_deg == 1.0
    assert shared_state.sky_sim["source"] == "fixed_radec"
    assert (
        integrator._sky_sim_command(
            ("sky_sim_stop", None), simulator, shared_state, console
        )
        is None
    )
    assert shared_state.sky_sim is None
    kinds = [console.get()[0] for _ in range(3)]
    assert kinds == ["SIM", "SIM", "SIM"]


def test_bad_settings_do_not_start_the_simulator():
    shared_state = Recorder()
    console = Queue()
    bad = {"name": "x", "settings": {"source": "fixed_radec"}}
    assert (
        integrator._sky_sim_command(("sky_sim_start", bad), None, shared_state, console)
        is None
    )
    assert shared_state.sky_sim is None
    assert console.get()[0] == "WARNING"


def test_the_simulated_imu_advances_the_estimate_only_after_a_solve():
    from PiFinder.types.positioning import Pointing, PointingEstimate

    estimate = PointingEstimate()
    pointing = Pointing(RA=25.0, Dec=20.0, Roll=0.0)
    assert not integrator._advance_with_sim_imu(estimate, pointing)
    estimate.pointing.aligned.solve = Pointing(RA=10.0, Dec=20.0, Roll=0.0)
    assert not integrator._advance_with_sim_imu(estimate, None)
    assert integrator._advance_with_sim_imu(estimate, pointing)
    assert estimate.pointing.aligned.estimate.RA == 25.0
    assert estimate.is_imu_solve()
