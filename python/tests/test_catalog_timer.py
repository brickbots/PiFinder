"""The timer of the planet and comet catalogs (catalog_base.TimerMixin)."""

import threading

import pytest

from PiFinder.catalog_base import TimerMixin

pytestmark = pytest.mark.unit


def test_the_timer_threads_do_not_keep_the_process_alive():
    # The main process ends after its shutdown only when no non-daemon
    # thread runs.
    ran = threading.Event()
    delays = iter([0, 60, 60])
    timer = TimerMixin()
    timer.time_delay_seconds = lambda: next(delays)
    timer.do_timed_task = ran.set
    timer.start_timer()
    try:
        assert timer.timer is not None and timer.timer.daemon
        assert ran.wait(timeout=5)
        assert timer.timer.daemon
        tasks = [t for t in threading.enumerate() if t.name.startswith("CatalogTimer")]
        assert all(t.daemon for t in tasks)
    finally:
        timer.stop()


def test_a_slow_task_does_not_run_twice_at_the_same_time():
    runs = []
    started = threading.Event()
    release = threading.Event()

    def slow_task():
        runs.append(1)
        started.set()
        release.wait(timeout=5)

    timer = TimerMixin()
    timer.do_timed_task = slow_task
    first = threading.Thread(target=timer._execute_task, daemon=True)
    first.start()
    assert started.wait(timeout=5)
    second = threading.Thread(target=timer._execute_task, daemon=True)
    second.start()
    second.join(timeout=2)
    assert not second.is_alive()
    assert len(runs) == 1

    release.set()
    first.join(timeout=5)
    timer._execute_task()
    assert len(runs) == 2


def test_the_timer_runs_again_after_a_failed_task():
    runs = []

    def failing_task():
        runs.append(1)
        raise ValueError("no planets")

    timer = TimerMixin()
    timer.do_timed_task = failing_task
    timer._execute_task()
    timer._execute_task()
    assert len(runs) == 2
