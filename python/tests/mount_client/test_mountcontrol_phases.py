#!/usr/bin/env python3

import math
import random
import pytest
from queue import Queue
import time
from unittest.mock import Mock

# Import the classes we want to test
from PiFinder.mount_client import track_rates
from PiFinder.mount_client.control_indi import _drift_grew
from PiFinder.mount_client.control import (
    DRIFT_CORRECTION_GAIN,
    DRIFT_WINDOW_MAX_S,
    MountControlBase,
    MountControlPhases,
)
from PiFinder.state import SharedStateObj

pytestmark = pytest.mark.unit


class MountControlPhasesTestable(MountControlBase):
    """Testable subclass of MountControlBase for testing _process_phase method."""

    def __init__(self, mount_queue, console_queue, shared_state):
        super().__init__(mount_queue, console_queue, shared_state)

        # Create mocks for all abstract methods but don't mock the helper methods
        self.init_mount = Mock(return_value=True)
        self.sync_mount = Mock(return_value=True)
        self.stop_mount = Mock(return_value=True)
        self.move_mount_to_target = Mock(return_value=True)
        self.is_mount_moving = Mock(return_value=False)
        self.adjust_mount_drift_rates = Mock(return_value=True)
        self.move_mount_manual = Mock(return_value=True)
        self.set_mount_step_size = Mock(return_value=True)
        self.disconnect_mount = Mock(return_value=True)
        # Progress messages go to a mock; console_queue keeps the warnings.
        self.notify = Mock()
        self.refine_solve_timeout_s = 0.05
        self.refine_settle_s = 0.0
        self.connect_retry_delay_s = 0.0

    def latest_solve(self):
        """Read the solve from the mock shared state as a plain dict."""
        solution = self.shared_state.solution()
        if solution is None:
            return None
        return (
            solution["RA_target"],
            solution["Dec_target"],
            solution.get("solve_time", time.monotonic()),
        )


class TestMountControlPhases:
    """
    Test harness for MountControlBase._process_phase method.

    This test harness creates a mock environment with:
    - Initialized queues for mount, console, and logging
    - Mocked shared state object with solution data
    - Test cases for each mount control phase and their transitions
    - Does NOT mock _stop_mount, _move_mount_manual, _goto_target helper methods
    """

    def setup_method(self):
        """Setup test environment before each test."""
        # Create mock queues
        self.mount_queue = Queue()
        self.console_queue = Queue()

        # Create mock shared state with solution capabilities
        self.shared_state = Mock(spec=SharedStateObj)
        # Create a mock solution that supports both attribute and dictionary access
        self.mock_solution = {
            "RA_target": 15.5,  # degrees
            "Dec_target": 45.2,  # degrees
        }
        self.shared_state.solution.return_value = self.mock_solution
        self.shared_state.solve_state.return_value = True

        # Create the testable mount control instance
        self.mount_control = MountControlPhasesTestable(
            self.mount_queue, self.console_queue, self.shared_state
        )

        # Set initial target coordinates for refine tests
        self.mount_control.target_ra = 15.5
        self.mount_control.target_dec = 45.2

        # Set initial current position (what the mount reports)
        self.mount_control.current_ra = 15.5
        self.mount_control.current_dec = 45.2

    def _execute_phase_generator(
        self, retry_count=3, delay=0.01, max_iterations=50, timeout=1.0
    ):
        """Helper to execute a phase generator with protection against infinite loops."""
        phase_generator = self.mount_control._process_phase(
            retry_count=retry_count, delay=delay
        )
        if phase_generator is not None:
            iterations = 0
            start_time = time.monotonic()
            try:
                while (
                    iterations < max_iterations
                    and (time.monotonic() - start_time) < timeout
                ):
                    next(phase_generator)
                    iterations += 1
                    time.sleep(delay / 3)
                if iterations >= max_iterations:
                    # This is expected for some retry scenarios, not necessarily an error
                    assert False, "Max iterations reached in phase generator"
            except StopIteration:
                pass

    def test_mount_unknown_phase(self):
        """Test MOUNT_UNKNOWN phase does nothing."""
        self.mount_control.state = MountControlPhases.MOUNT_UNKNOWN

        # Execute the phase
        self._execute_phase_generator()

        # Verify no abstract methods were called
        self.mount_control.init_mount.assert_not_called()
        self.mount_control.sync_mount.assert_not_called()
        self.mount_control.stop_mount.assert_not_called()
        self.mount_control.move_mount_to_target.assert_not_called()
        self.mount_control.is_mount_moving.assert_not_called()
        self.mount_control.adjust_mount_drift_rates.assert_not_called()
        self.mount_control.move_mount_manual.assert_not_called()
        self.mount_control.set_mount_step_size.assert_not_called()
        self.mount_control.disconnect_mount.assert_not_called()

        # Verify state unchanged
        assert self.mount_control.state == MountControlPhases.MOUNT_UNKNOWN

        # Verify no console messages
        assert self.console_queue.empty()

    def test_mount_init_telescope_success(self):
        """Test successful MOUNT_INIT_TELESCOPE phase."""
        self.mount_control.state = MountControlPhases.MOUNT_INIT_TELESCOPE

        # Execute the phase
        self._execute_phase_generator()

        # Verify init_mount was called
        self.mount_control.init_mount.assert_called_once()

        # Verify state transition to MOUNT_TRACKING (changed in mount_client/control.py:761)
        assert self.mount_control.state == MountControlPhases.MOUNT_TRACKING

        # Verify no warning messages
        assert self.console_queue.empty()

    def test_mount_init_telescope_failure_with_retry(self):
        """Test MOUNT_INIT_TELESCOPE phase with initial failure and successful retry."""
        self.mount_control.state = MountControlPhases.MOUNT_INIT_TELESCOPE

        # Mock init_mount to fail first time, succeed second time
        self.mount_control.init_mount.side_effect = [False, True]

        # Execute the phase with sufficient time for retries
        self._execute_phase_generator(retry_count=3, delay=0.001, timeout=1.0)

        # Verify init_mount was called twice (first fails, second succeeds)
        assert self.mount_control.init_mount.call_count == 2

        # Verify state transition to MOUNT_TRACKING after successful init (changed in mount_client/control.py:761)
        assert self.mount_control.state == MountControlPhases.MOUNT_TRACKING

        # Verify no warning messages since it eventually succeeded
        assert self.console_queue.empty()

    def test_a_final_init_failure_is_not_tried_again(self):
        """init_mount sets init_final when a new attempt cannot help, for
        example after the busy port wait: the connect fails at once."""
        self.mount_control.state = MountControlPhases.MOUNT_INIT_TELESCOPE

        def fail_final(**_kwargs):
            self.mount_control.init_final = True
            return False

        self.mount_control.init_mount.side_effect = fail_final
        self._execute_phase_generator(retry_count=3, delay=0.001, timeout=1.0)
        assert self.mount_control.init_mount.call_count == 1
        assert self.mount_control.state == MountControlPhases.MOUNT_UNKNOWN

    def test_mount_init_telescope_total_failure(self):
        """Test MOUNT_INIT_TELESCOPE phase that fails all retries."""
        self.mount_control.state = MountControlPhases.MOUNT_INIT_TELESCOPE

        # Mock init_mount to always fail
        self.mount_control.init_mount.return_value = False

        # Execute the phase with 2 retries and sufficient time
        self._execute_phase_generator(retry_count=3, delay=0.001, timeout=1.0)

        # Verify init_mount was called 3 times (initial + 2 retries)
        assert self.mount_control.init_mount.call_count == 3

        # Verify state transition to MOUNT_UNKNOWN after total failure (per system reminder line 511)
        assert self.mount_control.state == MountControlPhases.MOUNT_UNKNOWN

        # Verify warning message was sent
        assert not self.console_queue.empty()
        warning_msg = self.console_queue.get()
        assert warning_msg[0] == "WARNING"

    @pytest.mark.parametrize(
        "phase", [MountControlPhases.MOUNT_STOPPED, MountControlPhases.MOUNT_TRACKING]
    )
    def test_mount_stopped_and_tracking_phases(self, phase):
        """Test MOUNT_STOPPED and MOUNT_TRACKING phases do nothing."""
        self.mount_control.state = phase

        # Execute the phase
        self._execute_phase_generator()

        # Verify no abstract methods were called
        self.mount_control.init_mount.assert_not_called()
        self.mount_control.sync_mount.assert_not_called()
        self.mount_control.stop_mount.assert_not_called()
        self.mount_control.move_mount_to_target.assert_not_called()
        self.mount_control.is_mount_moving.assert_not_called()
        self.mount_control.adjust_mount_drift_rates.assert_not_called()
        self.mount_control.move_mount_manual.assert_not_called()
        self.mount_control.set_mount_step_size.assert_not_called()
        self.mount_control.disconnect_mount.assert_not_called()

        # Verify state unchanged
        assert self.mount_control.state == phase

        # Verify no console messages
        assert self.console_queue.empty()

    def test_mount_target_acquisition_move_target_reached(self):
        """Test MOUNT_TARGET_ACQUISITION_MOVE phase when target is reached."""
        self.mount_control.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE
        self.mount_control.target_reached = True

        # Execute the phase
        self._execute_phase_generator()

        # Verify state transition to MOUNT_TARGET_ACQUISITION_REFINE
        assert (
            self.mount_control.state
            == MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE
        )

        # Verify no console messages
        assert self.console_queue.empty()

    def test_mount_target_acquisition_move_waiting(self):
        """Test MOUNT_TARGET_ACQUISITION_MOVE phase when waiting (mount still moving)."""
        self.mount_control.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE
        self.mount_control.target_reached = False
        # Mount is still moving, so we should stay in the same state
        self.mount_control.is_mount_moving.return_value = True

        # Execute the phase
        self._execute_phase_generator()

        # Verify state unchanged (still waiting)
        assert (
            self.mount_control.state == MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE
        )

        # Verify no console messages
        assert self.console_queue.empty()

    def test_mount_target_acquisition_refine_no_solve(self):
        """Test MOUNT_TARGET_ACQUISITION_REFINE phase when solve fails."""
        self.mount_control.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE

        # Mock solve_state to always return False (no solution)
        self.shared_state.solve_state.return_value = False
        # Also set solution to None to simulate no solution
        self.shared_state.solution.return_value = None

        # Execute the phase with 2 retries
        phase_generator = self.mount_control._process_phase(retry_count=2, delay=0.01)

        start_time = time.monotonic()
        try:
            while time.monotonic() - start_time < 0.5:
                next(phase_generator)
        except StopIteration:
            pass

        # Verify state transition to MOUNT_TRACKING after solve failure
        assert self.mount_control.state == MountControlPhases.MOUNT_TRACKING

        # Verify warning message was sent
        assert not self.console_queue.empty()
        warning_msg = self.console_queue.get()
        assert warning_msg[0] == "WARNING"

    def test_mount_target_acquisition_refine_target_acquired(self):
        """Test MOUNT_TARGET_ACQUISITION_REFINE phase when target is acquired within tolerance."""
        self.mount_control.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE

        # Set target and solution to be within tolerance (0.05 degrees)
        self.mount_control.target_ra = 15.5
        self.mount_control.target_dec = 45.2
        self.mock_solution["RA_target"] = 15.52  # Within 0.05 degrees
        self.mock_solution["Dec_target"] = 45.22  # Within 0.05 degrees

        # Execute the phase
        self._execute_phase_generator()

        # Verify state transition to MOUNT_DRIFT_COMPENSATION
        assert self.mount_control.state == MountControlPhases.MOUNT_DRIFT_COMPENSATION

        # Verify no warning messages
        assert self.console_queue.empty()

    def test_mount_target_acquisition_refine_sync_and_move_success(self):
        """Test MOUNT_TARGET_ACQUISITION_REFINE phase with successful sync and move."""
        self.mount_control.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE

        # Set target and solution to be outside tolerance (> 0.05 degrees)
        self.mount_control.target_ra = 15.5
        self.mount_control.target_dec = 45.2
        self.mock_solution["RA_target"] = 15.6  # Outside tolerance
        self.mock_solution["Dec_target"] = 45.3  # Outside tolerance

        # Execute the phase
        self._execute_phase_generator()

        # Verify sync_mount was called with solution coordinates
        self.mount_control.sync_mount.assert_called_with(15.6, 45.3)

        # Verify move_mount_to_target was called with target coordinates
        self.mount_control.move_mount_to_target.assert_called_with(15.5, 45.2)

        # Verify state transition to MOUNT_TARGET_ACQUISITION_MOVE
        assert (
            self.mount_control.state == MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE
        )

        # Verify no warning messages
        assert self.console_queue.empty()

    def test_the_first_solve_after_a_goto_gives_the_first_slew(self):
        """A refine round and a re-centre do not change it."""
        mc = self.mount_control
        mc.target_ra, mc.target_dec = 15.5, 45.2
        self.mock_solution["RA_target"] = 15.5
        for off, count, rounds, expected in (
            (0.3, 0, None, 0.3),
            (0.1, 1, None, 0.3),
            (0.2, 0, 1, 0.3),
            (0.4, 0, None, 0.4),
        ):
            mc.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE
            mc._refine_count, mc._refine_rounds = count, rounds
            self.mock_solution["Dec_target"] = 45.2 + off
            self._execute_phase_generator()
            assert mc._first_slew_deg == pytest.approx(expected)

    def _site_change_in_refine(self, solve_time_after_change):
        """REFINE after two rounds, with a solve on target from before a
        change of the mount's location. update_site() sends the change."""
        mc = self.mount_control
        mc.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE
        mc._refine_count = 2
        self.mock_solution["solve_time"] = time.monotonic() - 1.0

        def send_location():
            mc.mount_site_changed(1.35)
            if solve_time_after_change:
                self.mock_solution["solve_time"] = time.monotonic() + 0.001

        mc.update_site = Mock(side_effect=send_location)
        self._execute_phase_generator(timeout=0.5)

    def test_site_change_in_refine_drops_the_solves_before_it(self):
        self._site_change_in_refine(solve_time_after_change=False)
        mc = self.mount_control
        mc.sync_mount.assert_not_called()
        assert mc.state == MountControlPhases.MOUNT_TRACKING
        assert self.console_queue.get_nowait() == ["WARNING", "Solve failed!"]

    def _refine_without_solve(self, refine_count):
        mc = self.mount_control
        mc.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE
        mc._refine_count = refine_count
        mc._refine_after = time.monotonic() + 10.0
        self._execute_phase_generator(timeout=0.5)
        mc.sync_mount.assert_not_called()
        assert mc.state == MountControlPhases.MOUNT_TRACKING

    def test_no_solve_before_the_first_round_is_a_failed_solve(self):
        self._refine_without_solve(refine_count=0)
        assert self.console_queue.get_nowait() == ["WARNING", "Solve failed!"]

    def test_no_solve_after_a_round_stops_the_refine(self):
        """An earlier round synced the mount: the mount points near the
        target, and the user sees that the refine stopped."""
        self._refine_without_solve(refine_count=2)
        assert self.console_queue.get_nowait() == [
            "WARNING",
            "Refine stopped: no plate solve",
        ]
        self._assert_refine_stop("No plate solve", None)

    def _assert_refine_stop(self, text, distance):
        status = self.mount_control.mount_status()
        assert status.refine_stopped
        assert status.text == text
        assert status.distance_deg == pytest.approx(distance)

    def _stop_off_target(self):
        """The last round ends 0.2 degrees off the target. The mount reports
        that it is at the target."""
        mc = self.mount_control
        mc.target_ra, mc.target_dec = 15.5, 45.2
        mc.pointing = Mock(return_value=(15.5, 45.2))
        mc.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE
        mc._refine_count = mc.refine_rounds()
        self.mock_solution["RA_target"] = 15.5
        self.mock_solution["Dec_target"] = 45.4
        self._execute_phase_generator()
        assert mc.state == MountControlPhases.MOUNT_TRACKING

    def test_a_stop_off_target_shows_the_distance_of_the_solve(self):
        self._stop_off_target()
        assert self.console_queue.get_nowait() == [
            "WARNING",
            "Refine stopped: 12' off target",
        ]
        self._assert_refine_stop("Off target", 0.2)

    @pytest.mark.parametrize("command", ["sync", "stop_movement"])
    def test_the_next_command_ends_the_refine_stop(self, command):
        self._stop_off_target()
        for _step in self.mount_control._process_command({"type": command}):
            break
        assert not self.mount_control.mount_status().refine_stopped

    def test_a_recenter_ends_the_refine_stop(self):
        self._stop_off_target()
        self.mount_control._recenter_solve = time.monotonic()
        self.mount_control._start_recenter()
        assert self.mount_control._refine_stop is None

    @pytest.mark.parametrize("override", ["mount_parked", "tracking_off"])
    def test_a_parked_mount_shows_no_refine_stop(self, override):
        self._stop_off_target()
        setattr(self.mount_control, override, Mock(return_value=True))
        assert not self.mount_control.mount_status().refine_stopped

    def test_site_change_in_refine_syncs_again_on_target(self):
        """The solve is on target, but the sync of the earlier rounds is in
        the old frame: REFINE syncs again and the rounds start at zero."""
        self._site_change_in_refine(solve_time_after_change=True)
        mc = self.mount_control
        mc.sync_mount.assert_called_once_with(15.5, 45.2)
        mc.move_mount_to_target.assert_called_once_with(15.5, 45.2)
        assert mc._refine_count == 1
        assert not mc._sync_stale
        assert mc.state == MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE

    def test_small_site_change_does_not_restart_the_refine(self):
        mc = self.mount_control
        mc.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE
        mc._refine_count = 2
        mc.mount_site_changed(0.001)
        assert mc._refine_count == 2
        assert not mc._sync_stale

    def test_goto_sends_the_site_first(self):
        mc = self.mount_control
        mc.state = MountControlPhases.MOUNT_TRACKING
        calls = []
        mc.update_site = Mock(side_effect=lambda: calls.append("site"))
        mc.move_mount_to_target.side_effect = lambda ra, dec: (
            calls.append("goto") or True
        )
        assert mc._goto_target(15.5, 45.2)
        assert calls == ["site", "goto"]

    def test_mount_target_acquisition_refine_sync_failure(self):
        """Test MOUNT_TARGET_ACQUISITION_REFINE phase when sync fails."""
        self.mount_control.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE

        # Set target and solution to be outside tolerance
        self.mount_control.target_ra = 15.5
        self.mount_control.target_dec = 45.2
        self.mock_solution["RA_target"] = 15.6
        self.mock_solution["Dec_target"] = 15.22

        # Mock sync_mount to fail
        self.mount_control.sync_mount.return_value = False

        # Execute the phase with sufficient retries and time
        self._execute_phase_generator(retry_count=2, delay=0.001, timeout=1.0)

        # Verify sync_mount was called at least once (exact count depends on timing)
        assert self.mount_control.sync_mount.call_count >= 1

        # Verify state transition to MOUNT_STOPPED after sync failure
        assert self.mount_control.state == MountControlPhases.MOUNT_STOPPED

        # Verify warning message was sent
        assert not self.console_queue.empty()
        warning_msg = self.console_queue.get()
        assert warning_msg[0] == "WARNING"

    def test_mount_target_acquisition_refine_move_failure(self):
        """Test MOUNT_TARGET_ACQUISITION_REFINE phase when move fails after successful sync."""
        self.mount_control.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE

        # Set target and solution to be outside tolerance
        self.mount_control.target_ra = 15.5
        self.mount_control.target_dec = 45.2
        self.mock_solution["RA_target"] = 15.6
        self.mock_solution["Dec_target"] = 45.3

        # Mock move_mount_to_target to fail
        self.mount_control.move_mount_to_target.return_value = False

        # Execute the phase with sufficient time
        self._execute_phase_generator(retry_count=1, delay=0.001, timeout=1.0)

        # Verify sync_mount was called successfully
        self.mount_control.sync_mount.assert_called_once()

        # Verify move_mount_to_target was called at least once
        assert self.mount_control.move_mount_to_target.call_count >= 1

        # Verify state transition to MOUNT_TRACKING after move failure
        assert self.mount_control.state == MountControlPhases.MOUNT_TRACKING

        # Verify warning message was sent
        assert not self.console_queue.empty()
        warning_msg = self.console_queue.get()
        assert warning_msg[0] == "WARNING"

    def test_mount_drift_compensation_with_good_fit(self):
        """Test MOUNT_DRIFT_COMPENSATION phase with mocked solves that produce good R² fit."""
        self.mount_control.state = MountControlPhases.MOUNT_DRIFT_COMPENSATION

        # Create mock solution data that changes linearly over time
        # Simulating drift: RA increases by 0.001 deg/s, Dec increases by 0.0005 deg/s
        base_ra = 15.5
        base_dec = 45.2
        ra_drift_rate = 0.001  # degrees per second
        dec_drift_rate = 0.0005  # degrees per second
        base_time = 1000.0  # Arbitrary base timestamp

        # Pre-generate 13 solve samples spanning 12 seconds
        mock_solves = []
        for i in range(13):  # 0 to 12 seconds
            elapsed = i
            mock_solves.append(
                {
                    "solve_time": base_time + elapsed,
                    "RA_target": base_ra + ra_drift_rate * elapsed,
                    "Dec_target": base_dec + dec_drift_rate * elapsed,
                }
            )

        solve_index = [0]

        def mock_solution_sequential():
            """Return pre-generated solutions sequentially."""
            if solve_index[0] < len(mock_solves):
                result = mock_solves[solve_index[0]]
                solve_index[0] += 1
                return result
            # Return last solution if we run out
            return mock_solves[-1]

        self.shared_state.solution.side_effect = mock_solution_sequential

        # Execute phase generator for each solve
        phase_generator = None
        for i in range(len(mock_solves)):
            # Simulate the main loop: create new generator if needed
            if phase_generator is None:
                phase_generator = self.mount_control._process_phase(
                    retry_count=3, delay=0.01
                )

            try:
                next(phase_generator)
            except StopIteration:
                # Generator finished, will create new one on next iteration
                phase_generator = None

        # Verify that adjust_mount_drift_rates was called with detected drift
        assert (
            self.mount_control.adjust_mount_drift_rates.called
        ), "adjust_mount_drift_rates should have been called"

        # Get the drift rate adjustments that were passed (absolute slopes detected)
        call_args = self.mount_control.adjust_mount_drift_rates.call_args
        assert (
            call_args is not None
        ), "adjust_mount_drift_rates should have been called with arguments"

        ra_adjustment, dec_adjustment = call_args[0]

        # A correction is the drift times the gain.
        assert ra_adjustment == pytest.approx(
            DRIFT_CORRECTION_GAIN * ra_drift_rate, rel=0.01
        )
        assert dec_adjustment == pytest.approx(
            DRIFT_CORRECTION_GAIN * dec_drift_rate, rel=0.01
        )

    def test_drift_compensation_with_solves_between_whole_seconds(self):
        """Real solves do not fall on the edge of the window: the span of
        the kept solves is always a little shorter than the window."""
        self.mount_control.state = MountControlPhases.MOUNT_DRIFT_COMPENSATION
        solves = [
            {
                "solve_time": 1000.0 + 0.37 * i,
                "RA_target": 15.5 + 0.001 * 0.37 * i,
                "Dec_target": 45.2 - 0.0005 * 0.37 * i,
            }
            for i in range(40)
        ]
        index = [0]

        def next_solution():
            index[0] = min(index[0] + 1, len(solves))
            return solves[index[0] - 1]

        self.shared_state.solution.side_effect = next_solution
        for _solve in solves:
            for _step in self.mount_control._process_phase(retry_count=3, delay=0.01):
                pass
        assert self.mount_control.adjust_mount_drift_rates.called
        ra, dec = self.mount_control.adjust_mount_drift_rates.call_args[0]
        assert ra == pytest.approx(DRIFT_CORRECTION_GAIN * 0.001, rel=0.05)
        assert dec == pytest.approx(DRIFT_CORRECTION_GAIN * -0.0005, rel=0.05)

    def test_mount_drift_compensation_with_poor_fit(self):
        """Test MOUNT_DRIFT_COMPENSATION phase with noise and no drift."""
        rnd = random.Random(3)
        self.mount_control.state = MountControlPhases.MOUNT_DRIFT_COMPENSATION

        # Create mock solution data with random noise (poor fit)
        base_ra = 15.5
        base_dec = 45.2
        base_time = 1000.0

        # Pre-generate 13 solve samples with random noise
        mock_solves = []
        for i in range(13):
            mock_solves.append(
                {
                    "solve_time": base_time + i,
                    "RA_target": base_ra + rnd.uniform(-0.1, 0.1),
                    "Dec_target": base_dec + rnd.uniform(-0.1, 0.1),
                }
            )

        solve_index = [0]

        def mock_solution_with_noise():
            """Return solutions with significant random noise."""
            if solve_index[0] < len(mock_solves):
                result = mock_solves[solve_index[0]]
                solve_index[0] += 1
                return result
            return mock_solves[-1]

        self.shared_state.solution.side_effect = mock_solution_with_noise

        # Execute phase generator for each solve
        phase_generator = None
        for i in range(len(mock_solves)):
            if phase_generator is None:
                phase_generator = self.mount_control._process_phase(
                    retry_count=3, delay=0.01
                )

            try:
                next(phase_generator)
            except StopIteration:
                phase_generator = None

        # Verify that adjust_mount_drift_rates was NOT called (no significant drift)
        assert (
            not self.mount_control.adjust_mount_drift_rates.called
        ), "adjust_mount_drift_rates should NOT have been called for noise"

        # Verify no INFO console message (only logger messages)
        # There might be WARNING messages, but no INFO about drift rates adjusted
        while not self.console_queue.empty():
            msg = self.console_queue.get()
            assert msg[0] != "INFO" or "Drift rates adjusted" not in str(
                msg
            ), "Should not send INFO message about drift rates with poor fit"

    def _feed_drift(
        self,
        seconds: float,
        rate_hz: float,
        ra_drift_arcsec: float = 0.0,
        dec_drift_arcsec: float = 0.0,
        noise_arcsec: float = 0.0,
        ra0: float = 80.0,
        dec0: float = 10.0,
        seed: int = 1,
        on_solve=None,
    ) -> list:
        """Run the drift phase once for each solve of a simulated drift.

        The drifts and the noise are on the sky, in arcseconds (per
        second). Returns the calls to adjust_mount_drift_rates as
        (time of the solve, args, kwargs).
        """
        rnd = random.Random(seed)
        self.mount_control.state = MountControlPhases.MOUNT_DRIFT_COMPENSATION
        cos_dec = math.cos(math.radians(dec0))
        calls: list = []
        now = [0.0]

        def adjust(*args, **kwargs):
            calls.append((now[0], args, kwargs))
            return True

        self.mount_control.adjust_mount_drift_rates = Mock(side_effect=adjust)
        for i in range(int(seconds * rate_hz)):
            now[0] = i / rate_hz
            t = now[0]
            ra = ra0 + (ra_drift_arcsec * t + rnd.gauss(0.0, noise_arcsec)) / (
                3600.0 * cos_dec
            )
            dec = dec0 + (dec_drift_arcsec * t + rnd.gauss(0.0, noise_arcsec)) / 3600.0
            self.shared_state.solution.return_value = {
                "solve_time": 1000.0 + t,
                "RA_target": ra % 360.0,
                "Dec_target": dec,
            }
            for _step in self.mount_control._process_phase(retry_count=3, delay=0.01):
                pass
            if on_solve is not None:
                on_solve()
        return calls

    def test_drift_fit_unwraps_ra_zero(self):
        """Solves on both sides of RA 0 give the true small drift, not a
        drift of almost 360° per interval."""
        calls = self._feed_drift(15.0, 1.0, ra_drift_arcsec=3.6, ra0=359.996, dec0=0.0)
        assert calls
        ra, dec = calls[0][1]
        assert ra == pytest.approx(DRIFT_CORRECTION_GAIN * 0.001, rel=0.01)
        assert dec == 0.0
        assert all(
            abs(v - self.mount_control.drift_solve_ra[0]) < 1.0
            for v in self.mount_control.drift_solve_ra
        )

    def test_small_drift_is_corrected_in_a_longer_window(self):
        """0.3"/s with 2" noise at one solve per second is not significant
        in 10 s. The window grows until it is."""
        calls = self._feed_drift(
            60.0, 1.0, ra_drift_arcsec=0.3, dec_drift_arcsec=0.3, noise_arcsec=2.0
        )
        assert calls
        t, (ra, dec), kwargs = calls[0]
        assert t > 12.0
        corrected = [v for v in (ra * math.cos(math.radians(10.0)), dec) if v != 0.0]
        assert corrected
        for value in corrected:
            assert value * 3600.0 == pytest.approx(
                DRIFT_CORRECTION_GAIN * 0.3, abs=0.12
            )
        assert kwargs["ra_se"] > 0.0 or kwargs["dec_se"] > 0.0

    @pytest.mark.parametrize("seed", [1, 2, 3, 4, 5])
    def test_noise_gives_no_correction(self, seed):
        """2" noise and no drift: no correction in 5 windows."""
        calls = self._feed_drift(300.0, 4.0, noise_arcsec=2.0, seed=seed)
        assert calls == []

    def test_drift_window_stops_at_its_maximum(self):
        """With no significant drift, the window grows to the maximum and
        then a new window starts."""
        spans: list = []

        def record():
            times = self.mount_control.drift_solve_times
            spans.append(times[-1] - times[0] if times else 0.0)

        calls = self._feed_drift(150.0, 2.0, noise_arcsec=2.0, seed=7, on_solve=record)
        assert calls == []
        assert max(spans) <= DRIFT_WINDOW_MAX_S
        assert max(spans) >= DRIFT_WINDOW_MAX_S - 1.0
        # Two new windows in 150 s.
        assert sum(1 for a, b in zip(spans, spans[1:]) if b < a) == 2

    def test_drift_below_the_floor_gets_no_correction(self):
        """A drift of 0.03"/s with no noise is significant, but it is below
        the floor."""
        calls = self._feed_drift(30.0, 1.0, ra_drift_arcsec=0.03, dec_drift_arcsec=0.03)
        assert calls == []

    def test_new_window_does_not_reuse_a_solve(self):
        """After a correction the last solve stays the latest solve until a
        new one comes. The new window does not start with it."""
        self._feed_drift(10.0, 1.0, ra_drift_arcsec=36.0)
        assert self.mount_control.adjust_mount_drift_rates.called
        assert self.mount_control.drift_solve_times == []
        for _step in self.mount_control._process_phase(retry_count=3, delay=0.01):
            pass
        assert self.mount_control.drift_solve_times == []

    @pytest.mark.parametrize("rate", [track_rates.LUNAR, track_rates.SOLAR])
    def test_no_drift_compensation_at_a_lunar_or_solar_rate(self, rate):
        """The mount moves relative to the stars at these rates. A drift
        correction would bring it back to the sidereal rate."""
        self.mount_control.track_rate = rate
        calls = self._feed_drift(30.0, 1.0, ra_drift_arcsec=36.0)
        assert calls == []
        assert self.mount_control.drift_solve_times == []

    @pytest.mark.parametrize("case", ["parked", "slew"])
    def test_no_drift_solves_from_a_parked_mount_or_a_slew(self, case):
        mc = self.mount_control
        mc.mount_parked = Mock(return_value=case == "parked")
        mc.slew_active = Mock(return_value=case == "slew")
        before = time.monotonic()
        calls = self._feed_drift(30.0, 1.0, ra_drift_arcsec=36.0)
        assert calls == []
        assert mc.drift_solve_times == []
        # The window after it uses only solves from after the slew.
        assert mc._drift_used_until >= before

    def test_a_window_after_a_change_uses_only_later_solves(self):
        """After a change of the mount motion, a solve with an exposure
        from before the change is not in the new window."""
        mc = self.mount_control
        mc.state = MountControlPhases.MOUNT_DRIFT_COMPENSATION
        mc.drift_solve_times.append(5.0)
        mc._start_drift_window()
        assert mc._drift_used_until == 5.0
        before = time.monotonic()
        mc._start_drift_window(changed=True)
        assert mc._drift_used_until >= before
        for solve_time, count in ((before - 1.0, 0), (time.monotonic() + 1.0, 1)):
            self.shared_state.solution.return_value = {
                "solve_time": solve_time,
                "RA_target": 80.0,
                "Dec_target": 10.0,
            }
            for _step in mc._process_phase(retry_count=3, delay=0.01):
                pass
            assert len(mc.drift_solve_times) == count

    @pytest.mark.parametrize(
        "target, solve",
        [
            # 5° of RA at Dec 89.9° is 0.009° on the sky.
            ((15.5, 89.9), (20.5, 89.9)),
            # Both sides of RA 0.
            ((0.002, 0.0), (359.998, 0.0)),
        ],
    )
    def test_refine_measures_the_angle_on_the_sky(self, target, solve):
        mc = self.mount_control
        mc.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE
        mc.target_ra, mc.target_dec = target
        self.mock_solution["RA_target"], self.mock_solution["Dec_target"] = solve
        self._execute_phase_generator()
        assert mc.state == MountControlPhases.MOUNT_DRIFT_COMPENSATION
        mc.sync_mount.assert_not_called()
        mc.move_mount_to_target.assert_not_called()

    def test_a_small_angle_in_dec_is_off_target(self):
        mc = self.mount_control
        mc.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE
        mc.target_ra, mc.target_dec = 15.5, 89.9
        self.mock_solution["RA_target"] = 15.5
        self.mock_solution["Dec_target"] = 89.8
        self._execute_phase_generator()
        mc.sync_mount.assert_called_once()
        mc.move_mount_to_target.assert_called_once()

    def test_a_new_phase_ends_the_wait_of_the_connect_retry(self):
        mc = self.mount_control
        mc.state = MountControlPhases.MOUNT_INIT_TELESCOPE
        mc.init_mount.return_value = False
        gen = mc._process_phase(retry_count=3, delay=1.0)
        next(gen)  # The first connect fails; the phase waits for the retry.
        mc.state = MountControlPhases.MOUNT_UNKNOWN
        for _step in gen:
            pass
        mc.init_mount.assert_called_once()
        mc.disconnect_mount.assert_not_called()
        assert mc.state == MountControlPhases.MOUNT_UNKNOWN
        assert self.console_queue.empty()

    def test_run_ends_a_waiting_phase_step_when_the_phase_changes(self):
        """A phase step that waits does not run in a different phase: the
        main loop closes it and starts the step of the new phase."""
        mc = self.mount_control
        mc.loop_period = Mock(return_value=0.0)
        mc.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE
        log: list = []

        def phase(*_args, **_kwargs):
            started = mc.state
            log.append(("start", started, mc.state))
            try:
                while True:
                    yield
                    log.append(("step", started, mc.state))
            finally:
                log.append(("end", started, mc.state))

        loops = [0]

        def loop_start():
            loops[0] += 1
            if loops[0] == 4:
                mc.state = MountControlPhases.MOUNT_TRACKING
            if loops[0] == 7:
                mc.mount_queue.put({"type": "exit"})

        mc._process_phase = phase
        mc.check_connection = Mock(side_effect=loop_start)
        mc.run()
        refine = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE
        tracking = MountControlPhases.MOUNT_TRACKING
        assert ("step", refine, refine) in log
        assert ("step", refine, tracking) not in log
        assert ("end", refine, tracking) in log
        assert ("step", tracking, tracking) in log

    def test_mount_spiral_search_unimplemented(self):
        """Test MOUNT_SPIRAL_SEARCH phase that is not yet implemented."""
        self.mount_control.state = MountControlPhases.MOUNT_SPIRAL_SEARCH

        # Execute the phase
        self._execute_phase_generator()

        # Verify no abstract methods were called
        self.mount_control.init_mount.assert_not_called()
        self.mount_control.sync_mount.assert_not_called()
        self.mount_control.move_mount_to_target.assert_not_called()

        # Verify state unchanged
        assert self.mount_control.state == MountControlPhases.MOUNT_SPIRAL_SEARCH

        # Verify no console messages
        assert self.console_queue.empty()

    def test_phase_state_change_during_processing(self):
        """A state change during sync stops REFINE before any move."""
        self.mount_control.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE

        # Set up for refine phase that would normally succeed
        self.mount_control.target_ra = 15.5
        self.mount_control.target_dec = 45.2
        self.mock_solution["RA_target"] = 15.6
        self.mock_solution["Dec_target"] = 45.3

        def sync_side_effect(*args):
            self.mount_control.state = MountControlPhases.MOUNT_STOPPED
            return True

        self.mount_control.sync_mount.side_effect = sync_side_effect

        self._execute_phase_generator()

        self.mount_control.sync_mount.assert_called_once()
        self.mount_control.move_mount_to_target.assert_not_called()
        assert self.mount_control.state == MountControlPhases.MOUNT_STOPPED

    def test_stop_during_refine_sync_retry_does_not_slew(self):
        """Stopping while REFINE waits to retry a failed sync must not retry
        sync or start a goto."""
        mc = self.mount_control
        mc.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE
        mc.target_ra = 15.5
        mc.target_dec = 45.2
        self.mock_solution["RA_target"] = 15.6
        self.mock_solution["Dec_target"] = 45.3
        mc.sync_mount.return_value = False

        gen = mc._process_phase(retry_count=3, delay=1.0)
        next(gen)  # First sync attempt fails and yields inside retry wait.
        assert mc.sync_mount.call_count == 1

        mc.state = MountControlPhases.MOUNT_STOPPED
        for _step in gen:
            pass

        assert mc.sync_mount.call_count == 1
        mc.move_mount_to_target.assert_not_called()
        assert mc.state == MountControlPhases.MOUNT_STOPPED

    def test_stop_during_refine_move_retry_does_not_slew(self):
        """Stopping while REFINE waits to retry a failed move must not retry
        or re-enter MOVE."""
        mc = self.mount_control
        mc.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE
        mc.target_ra = 15.5
        mc.target_dec = 45.2
        self.mock_solution["RA_target"] = 15.6
        self.mock_solution["Dec_target"] = 45.3
        mc.move_mount_to_target.return_value = False

        gen = mc._process_phase(retry_count=3, delay=1.0)
        next(gen)  # Sync succeeds, first move attempt fails and yields.
        assert mc.move_mount_to_target.call_count == 1

        mc.state = MountControlPhases.MOUNT_STOPPED
        for _step in gen:
            pass

        assert mc.move_mount_to_target.call_count == 1
        assert mc.state == MountControlPhases.MOUNT_STOPPED

    def test_urgent_stop_in_run_closes_refine_phase(self):
        """In run(), STOP closes an active REFINE generator and stays
        stopped."""
        mc = self.mount_control
        mc.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE
        mc.target_ra = 15.5
        mc.target_dec = 45.2
        self.mock_solution["RA_target"] = 15.6
        self.mock_solution["Dec_target"] = 45.3
        mc.loop_period = Mock(return_value=0.0)

        def fail_first_sync(*_args):
            mc.mount_queue.put({"type": "stop_movement"})
            mc.mount_queue.put({"type": "exit"})
            return False

        mc.sync_mount.side_effect = fail_first_sync
        mc.stop_mount.side_effect = lambda: (mc.mount_stopped(), True)[1]

        mc.run()

        assert mc.sync_mount.call_count == 1
        mc.move_mount_to_target.assert_not_called()
        mc.stop_mount.assert_called_once()
        assert mc.state == MountControlPhases.MOUNT_STOPPED


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


def test_drift_grew_needs_a_growth_above_the_noise():
    """An axis direction turns only for a growth well above the noise."""
    d = 1.0 / 3600.0
    se = 0.25 / 3600.0
    # A wrong direction with the gain: the drift grows by 1 + gain.
    assert _drift_grew(d, se, (1 + DRIFT_CORRECTION_GAIN) * d, 1.7 * se)
    # A growth inside the noise.
    assert not _drift_grew(d, se, 1.3 * d, se)
    # The other direction, or an axis with no significant drift.
    assert not _drift_grew(d, se, -2.0 * d, se)
    assert not _drift_grew(d, se, 0.0, 0.0)
    assert not _drift_grew(0.0, 0.0, 2.0 * d, se)
    # Exact values (no standard error): any growth counts.
    assert _drift_grew(d, 0.0, 1.01 * d, 0.0)


def _turns(new_factor: float, trials: int = 2000) -> int:
    """How often the axis direction turns, for a drift of 1"/s measured
    at 4 standard errors, then a new drift of new_factor times it. A
    measured drift below 4 standard errors is sent as 0.0."""
    rnd = random.Random(11)
    d = 1.0 / 3600.0
    se = d / 4.0
    turns = 0
    for _ in range(trials):
        last = d + rnd.gauss(0.0, se)
        new = new_factor * d + rnd.gauss(0.0, se)
        if abs(new) < 4.0 * se:
            new = 0.0
        turns += _drift_grew(last, se, new, se)
    return turns


def test_drift_grew_with_noise_does_not_turn_a_correct_axis():
    """The correct direction leaves 1 - gain of the drift. Noise on the
    two measured drifts turns the axis almost never. The wrong direction
    turns it in most cases."""
    assert _turns(1 - DRIFT_CORRECTION_GAIN) <= 10
    assert _turns(1 + DRIFT_CORRECTION_GAIN) >= 1500
