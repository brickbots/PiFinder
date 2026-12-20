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
