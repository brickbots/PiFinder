#!/usr/bin/env python3

import pytest
from queue import Queue
import time
from unittest.mock import Mock

# Import the classes we want to test
from PiFinder.mount_client.control import (
    format_step,
    MountControlPhases,
    MountDirectionsEquatorial,
    MountControlBase,
)
from PiFinder.state import SharedStateObj

pytestmark = pytest.mark.unit


# The command loops below wait a few hundredths of a second. The limit only
# stops an endless loop; a parallel test run on a busy runner is slower.
LOOP_TIMEOUT_S = 5.0


class TestMountControl:
    """
    Test harness for MountControlBase._process_command method.

    This test harness creates a mock environment with:
    - Initialized queues for target, console, and logging
    - Mocked shared state object
    - Overridden abstract methods to track calls
    - Test cases for each command type and branch in _process_command
    """

    def setup_method(self):
        """Setup test environment before each test."""
        # Create mock queues
        self.target_queue = Queue()
        self.console_queue = Queue()

        # Create mock shared state
        self.shared_state = Mock(spec=SharedStateObj)

        self.mount_control = MountControlBase(
            self.target_queue, self.console_queue, self.shared_state
        )

        # Override abstract methods to track calls
        self.mount_control.init_mount = Mock(return_value=True)
        self.mount_control.sync_mount = Mock(return_value=True)
        self.mount_control.stop_mount = Mock(return_value=True)
        self.mount_control.move_mount_to_target = Mock(return_value=True)
        self.mount_control.adjust_mount_drift_rates = Mock(return_value=True)
        self.mount_control.move_mount_manual = Mock(return_value=True)
        # Progress messages go to a mock; console_queue keeps the warnings.
        self.mount_control.notify = Mock()

        # Make set_mount_step_size actually update the step_size like the real implementation does
        def set_step_size_side_effect(step_size):
            self.mount_control.step_size = step_size
            return True

        self.mount_control.set_mount_step_size = Mock(
            side_effect=set_step_size_side_effect
        )

        self.mount_control.disconnect_mount = Mock(return_value=True)
        # No plate solve: a goto sends no sync first.
        self.mount_control.latest_solve = Mock(return_value=None)

    def _execute_command_generator(self, command):
        """Helper to execute a command generator fully."""
        command_generator = self.mount_control._process_command(command)
        if command_generator is not None:
            try:
                while True:
                    next(command_generator)
            except StopIteration:
                pass

    def test_exit_command(self):
        """The exit command ends the loop. It sends no stop while the mount
        only tracks: run() stops a slew on the way out (shutdown)."""
        self.mount_control.state = MountControlPhases.MOUNT_TRACKING

        # Create exit command
        command = {"type": "exit"}

        # Execute the command
        system_exit_thrown = False
        try:
            self._execute_command_generator(command)
        except SystemExit:
            system_exit_thrown = True

        assert system_exit_thrown, "SystemExit was not raised on exit command"

        self.mount_control.stop_mount.assert_not_called()

        # Verify no messages were sent to console queue for successful exit
        assert self.console_queue.empty()

    def test_stop_movement_success(self):
        """Test successful 'stop_movement' command."""
        # Setup initial state
        self.mount_control.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE

        # Create stop command
        command = {"type": "stop_movement"}

        # Execute the command
        self._execute_command_generator(command)

        # Verify that stop_mount was called
        self.mount_control.stop_mount.assert_called_once()

        # Verify no warning messages were sent to console
        assert self.console_queue.empty()

    def test_stop_movement_success_with_retry(self):
        """Test 'stop_movement' command with initial failure and successful retry."""
        # Setup initial state
        self.mount_control.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE

        # Mock stop_mount to fail first time, succeed second time
        self.mount_control.stop_mount.side_effect = [False, True]

        # Create stop command
        command = {"type": "stop_movement"}

        # Execute with shorter delay for faster testing
        command_generator = self.mount_control._process_command(
            command, retry_count=2, delay=0.1
        )

        # Execute the generator, simulating time passage
        start_time = time.monotonic()
        try:
            while True:
                next(command_generator)
                # Simulate time passage to avoid infinite waiting
                if time.monotonic() - start_time > LOOP_TIMEOUT_S:
                    assert False, "Test timed out"
        except StopIteration:
            pass

        # Verify that _stop_mount was called twice (initial + 1 retry)
        assert self.mount_control.stop_mount.call_count == 2

        # Verify no warning messages since it eventually succeeded
        assert self.console_queue.empty()

    def test_stop_movement_failure_after_retry(self):
        """Test 'stop_movement' command that fails all retries."""
        # Setup initial state
        self.mount_control.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE

        # Mock _stop_mount to always fail
        self.mount_control.stop_mount.return_value = False

        # Create stop command
        command = {"type": "stop_movement"}

        # Execute with 1 retry and very short delay for faster testing
        command_generator = self.mount_control._process_command(
            command, retry_count=2, delay=0.01
        )

        # Execute the generator
        start_time = time.monotonic()
        try:
            while True:
                next(command_generator)
                # Simulate time passage
                if time.monotonic() - start_time > LOOP_TIMEOUT_S:
                    assert False, "Test timed out"
        except StopIteration:
            pass

        # Verify that stop_mount was called the retry count + 1 times
        assert self.mount_control.stop_mount.call_count == 2  # initial + 1 retry

        # Verify warning message was sent to console
        assert not self.console_queue.empty()
        warning_msg = self.console_queue.get()
        assert warning_msg[0] == "WARNING"

        # No new connect, which would unpark the mount and start tracking.
        assert self.mount_control.state == MountControlPhases.MOUNT_UNKNOWN

    def test_stop_in_the_stopped_phase_still_sends(self):
        """The phase can show STOPPED while the mount still moves."""
        self.mount_control.state = MountControlPhases.MOUNT_STOPPED
        self._execute_command_generator({"type": "stop_movement"})
        self.mount_control.stop_mount.assert_called_once()

    def test_stop_without_a_connection_warns(self):
        self.mount_control.mount_connected = Mock(return_value=False)
        self.mount_control.state = MountControlPhases.MOUNT_UNKNOWN
        self._execute_command_generator({"type": "stop_movement"})
        self.mount_control.stop_mount.assert_not_called()
        assert self.console_queue.get()[0] == "WARNING"
        assert self.mount_control.state == MountControlPhases.MOUNT_UNKNOWN

    def test_sync_success(self):
        """Test successful 'sync' command."""
        # Setup initial state
        self.mount_control.state = MountControlPhases.MOUNT_STOPPED

        # Create sync command
        command = {"type": "sync", "ra": 10.5, "dec": -20.3}

        # Execute the command
        self._execute_command_generator(command)

        # Verify that sync_mount was called with correct parameters
        self.mount_control.sync_mount.assert_called_once_with(10.5, -20.3)

        # Verify no warning messages
        assert self.console_queue.empty()

    def test_gototarget_success(self):
        """Test successful 'goto_target' command."""
        # Setup initial state
        self.mount_control.state = MountControlPhases.MOUNT_STOPPED

        # Create goto command
        command = {
            "type": "goto_target",
            "ra": 15.5,  # Right Ascension in degrees
            "dec": 45.2,  # Declination in degrees
        }

        # Execute the command
        self._execute_command_generator(command)

        # Verify that goto_target was called with correct parameters
        self.mount_control.move_mount_to_target.assert_called_once_with(15.5, 45.2)

        # Verify no warning messages
        assert self.console_queue.empty()

    def test_gototarget_failure(self):
        """Test 'goto_target' command that fails all retries."""
        # Setup initial state
        self.mount_control.state = MountControlPhases.MOUNT_STOPPED

        # Mock _goto_target to always fail
        self.mount_control.move_mount_to_target.return_value = False

        # Create goto command
        command = {"type": "goto_target", "ra": 15.5, "dec": 45.2}

        # Execute with 1 retry and short delay
        command_generator = self.mount_control._process_command(
            command, retry_count=1, delay=0.01
        )

        start_time = time.monotonic()
        try:
            while True:
                next(command_generator)
                if time.monotonic() - start_time > LOOP_TIMEOUT_S:
                    break
        except StopIteration:
            pass

        # Verify warning message was sent
        assert not self.console_queue.empty()
        warning_msg = self.console_queue.get()
        assert warning_msg[0] == "WARNING"

    @pytest.mark.parametrize(
        "initial_state",
        [
            MountControlPhases.MOUNT_STOPPED,
            MountControlPhases.MOUNT_TRACKING,
            MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE,
            MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE,
            MountControlPhases.MOUNT_DRIFT_COMPENSATION,
        ],
    )
    def test_gototarget_success_after_retry(self, initial_state):
        """Test 'goto_target' command that fails all retries."""
        # Setup initial state
        self.mount_control.state = initial_state

        # Mock _goto_target to always fail
        self.mount_control.move_mount_to_target.side_effect = [False, True]

        # Create goto command
        command = {"type": "goto_target", "ra": 15.5, "dec": 45.2}

        # Execute with 1 retry and short delay
        command_generator = self.mount_control._process_command(
            command, retry_count=3, delay=0.01
        )

        start_time = time.monotonic()
        try:
            while True:
                next(command_generator)
                if time.monotonic() - start_time > LOOP_TIMEOUT_S:
                    assert False, "Test timed out"
        except StopIteration:
            pass

        assert (
            self.mount_control.move_mount_to_target.call_count == 2
        ), "Expected two calls to move_mount_to_target"
        assert (
            self.mount_control.state == MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE
        ), "Mount state should be TARGET_ACQUISITION_MOVE after successful goto"

        # Verify warning message
        assert (
            self.console_queue.empty()
        ), "No warning should be sent if eventually successful"

    @pytest.mark.parametrize(
        "initial_state",
        [
            MountControlPhases.MOUNT_STOPPED,
            MountControlPhases.MOUNT_TRACKING,
            MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE,
            MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE,
            MountControlPhases.MOUNT_DRIFT_COMPENSATION,
        ],
    )
    def test_gototarget_failure_after_retries(self, initial_state):
        """Test 'goto_target' command that fails all retries from different initial states."""
        # Setup initial state
        self.mount_control.state = initial_state

        # Mock _goto_target to always fail
        self.mount_control.move_mount_to_target.return_value = False

        # Create goto command
        command = {"type": "goto_target", "ra": 15.5, "dec": 45.2}

        # Execute with 2 retries and short delay
        command_generator = self.mount_control._process_command(
            command, retry_count=3, delay=0.01
        )

        start_time = time.monotonic()
        try:
            while True:
                next(command_generator)
                if time.monotonic() - start_time > LOOP_TIMEOUT_S:
                    assert False, "Test timed out"
        except StopIteration:
            pass

        # Verify that move_mount_to_target was called 3 times (initial + 2 retries)
        assert self.mount_control.move_mount_to_target.call_count == 3
        # The stop is sent in every phase.
        assert self.mount_control.stop_mount.call_count == 1
        # State should remain as initial state
        assert self.mount_control.state == initial_state

        # Verify warning message was sent to console
        assert not self.console_queue.empty()
        warning_msg = self.console_queue.get()
        assert warning_msg[0] == "WARNING"

    @pytest.mark.parametrize(
        "initial_state",
        [
            MountControlPhases.MOUNT_STOPPED,
            MountControlPhases.MOUNT_TRACKING,
            MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE,
            MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE,
            MountControlPhases.MOUNT_DRIFT_COMPENSATION,
        ],
    )
    def test_gototarget_full_failure_after_retries(self, initial_state):
        """Test 'goto_target' command that fails all retries and stop also fails multiple times."""
        # Setup initial state
        self.mount_control.state = initial_state

        # Mock _goto_target to always fail as does stop_mount
        self.mount_control.move_mount_to_target.return_value = False
        self.mount_control.stop_mount.return_value = False

        # Create goto command
        command = {"type": "goto_target", "ra": 15.5, "dec": 45.2}

        # Execute with 2 retries and short delay
        command_generator = self.mount_control._process_command(
            command, retry_count=2, delay=0.01
        )

        start_time = time.monotonic()
        try:
            while True:
                next(command_generator)
                if time.monotonic() - start_time > LOOP_TIMEOUT_S:
                    assert False, "Test timed out"
        except StopIteration:
            pass

        # Verify that move_mount_to_target was called 2 times (initial + 1 retry)
        assert self.mount_control.move_mount_to_target.call_count == 2
        # The stop runs with all its retries. Then the user connects again.
        assert self.mount_control.stop_mount.call_count == 2
        assert self.mount_control.state == MountControlPhases.MOUNT_UNKNOWN

        # Verify warning message was sent to console
        assert not self.console_queue.empty()
        warning_msg = self.console_queue.get()
        assert warning_msg[0] == "WARNING"

    def test_manual_movement_command_success(self):
        """Test successful 'manual_movement' command."""
        # Setup initial state
        self.mount_control.state = MountControlPhases.MOUNT_STOPPED
        self.mount_control.step_size = 1.0  # 1 degree step size

        # Create manual movement command
        command = {
            "type": "manual_movement",
            "direction": "north",
            "step_size": 1.5,  # Override default step size
        }

        # Execute the command
        self._execute_command_generator(command)

        # Verify that _move_mount_manual was called with correct parameters
        self.mount_control.move_mount_manual.assert_called_once_with(
            MountDirectionsEquatorial.NORTH, 1.5
        )

        # Verify no warning messages
        assert self.console_queue.empty()

    def test_manual_movement_command_failure(self):
        """Test 'manual_movement' command that fails."""
        # Setup initial state
        self.mount_control.state = MountControlPhases.MOUNT_STOPPED
        self.mount_control.step_size = 2.0  # 2 degree step size

        # Mock move_mount_manual to fail
        self.mount_control.move_mount_manual.return_value = False

        # Create manual movement command (without step_size, should use default)
        command = {
            "type": "manual_movement",
            "direction": MountDirectionsEquatorial.SOUTH,
        }

        # Execute the command
        self._execute_command_generator(command)

        # Verify that move_mount_manual was called with default step_size
        self.mount_control.move_mount_manual.assert_called_once_with(
            MountDirectionsEquatorial.SOUTH, 2.0
        )

        # Verify warning message was sent
        assert not self.console_queue.empty()
        warning_msg = self.console_queue.get()
        assert warning_msg[0] == "WARNING"

    def test_reduce_step_size_command(self):
        """Test 'reduce_step_size' command."""
        # Setup initial step size
        initial_step_size = 1.0
        self.mount_control.step_size = initial_step_size

        # Create reduce step size command
        command = {"type": "reduce_step_size"}

        # Execute the command
        self._execute_command_generator(command)

        # Verify step size was halved
        expected_step_size = initial_step_size / 2
        assert self.mount_control.step_size == expected_step_size

        # Test minimum limit
        self.mount_control.step_size = 1 / 3600  # 1 arcsec
        self._execute_command_generator(command)

        # Verify it doesn't go below minimum
        assert self.mount_control.step_size == 1 / 3600

    def test_increase_step_size_command(self):
        """Test 'increase_step_size' command."""
        # Setup initial step size
        initial_step_size = 1.0
        self.mount_control.step_size = initial_step_size

        # Create increase step size command
        command = {"type": "increase_step_size"}

        # Execute the command
        self._execute_command_generator(command)

        # Verify step size was doubled
        expected_step_size = initial_step_size * 2
        assert self.mount_control.step_size == expected_step_size

        # Test maximum limit
        self.mount_control.step_size = 10.0  # Maximum
        self._execute_command_generator(command)

        # Verify it doesn't go above maximum
        assert self.mount_control.step_size == 10.0

    def test_set_step_size_command_success(self):
        """Test successful 'set_step_size' command with valid values."""
        # Test setting a valid step size
        command = {"type": "set_step_size", "step_size": 2.5}

        # Execute the command
        self._execute_command_generator(command)

        # Verify that set_mount_step_size was called with correct value
        self.mount_control.set_mount_step_size.assert_called_once_with(2.5)

        # Verify step size was updated
        assert self.mount_control.step_size == 2.5

        # Verify no warning messages
        assert self.console_queue.empty()

    def test_set_step_size_command_boundary_values(self):
        """Test 'set_step_size' command with boundary values."""
        # Test minimum valid value (1 arcsec = 1/3600 degrees)
        min_step_size = 1 / 3600
        command = {"type": "set_step_size", "step_size": min_step_size}

        self._execute_command_generator(command)
        self.mount_control.set_mount_step_size.assert_called_with(min_step_size)
        assert self.mount_control.step_size == min_step_size
        assert self.console_queue.empty()

        # Reset mock
        self.mount_control.set_mount_step_size.reset_mock()

        # Test maximum valid value (10 degrees)
        max_step_size = 10.0
        command = {"type": "set_step_size", "step_size": max_step_size}

        self._execute_command_generator(command)
        self.mount_control.set_mount_step_size.assert_called_with(max_step_size)
        assert self.mount_control.step_size == max_step_size
        assert self.console_queue.empty()

    def test_set_step_size_command_too_small(self):
        """Test 'set_step_size' command with value below minimum."""
        # Test value below minimum (less than 1 arcsec)
        command = {
            "type": "set_step_size",
            "step_size": 1 / 7200,  # 0.5 arcsec
        }

        self._execute_command_generator(command)

        # Verify that set_mount_step_size WAS called with the clamped minimum value
        self.mount_control.set_mount_step_size.assert_called_once_with(1 / 3600)

        # Verify step size was clamped to minimum
        assert self.mount_control.step_size == 1 / 3600

        # Verify warning message was sent
        assert not self.console_queue.empty()
        warning_msg = self.console_queue.get()
        assert warning_msg[0] == "WARNING"
        assert "Step size wrong" in warning_msg[1]

    def test_set_step_size_command_too_large(self):
        """Test 'set_step_size' command with value above maximum."""
        # Test value above maximum (more than 10 degrees)
        command = {"type": "set_step_size", "step_size": 15.0}

        self._execute_command_generator(command)

        # Verify that set_mount_step_size WAS called with the clamped maximum value
        self.mount_control.set_mount_step_size.assert_called_once_with(10.0)

        # Verify step size was clamped to maximum
        assert self.mount_control.step_size == 10.0

        # Verify warning message was sent
        assert not self.console_queue.empty()
        warning_msg = self.console_queue.get()
        assert warning_msg[0] == "WARNING"
        assert "Step size wrong" in warning_msg[1]

    def test_set_step_size_command_mount_failure(self):
        """Test 'set_step_size' command when mount fails to set step size."""
        # Store original step size
        original_step_size = self.mount_control.step_size

        # Mock set_mount_step_size to fail (don't update step_size)
        def failing_set_step_size(step_size):
            return False

        self.mount_control.set_mount_step_size = Mock(side_effect=failing_set_step_size)

        command = {"type": "set_step_size", "step_size": 3.0}

        self._execute_command_generator(command)

        # Verify that set_mount_step_size was called
        self.mount_control.set_mount_step_size.assert_called_once_with(3.0)

        # Verify step size was NOT updated due to failure
        assert self.mount_control.step_size == original_step_size

        # Verify warning message was sent
        assert not self.console_queue.empty()
        warning_msg = self.console_queue.get()
        assert warning_msg[0] == "WARNING"
        assert "Cannot set step size" in warning_msg[1]

    @pytest.mark.parametrize(
        "step_size,expected_valid,expected_clamped",
        [
            (1 / 3600, True, None),  # Minimum valid (1 arcsec)
            (0.001, True, None),  # Valid small value
            (1.0, True, None),  # Valid medium value
            (5.0, True, None),  # Valid large value
            (10.0, True, None),  # Maximum valid
            (1 / 7200, False, 1 / 3600),  # Too small (0.5 arcsec) - clamped to min
            (0.0, False, 1 / 3600),  # Zero - clamped to min
            (-1.0, False, 1 / 3600),  # Negative - clamped to min
            (15.0, False, 10.0),  # Too large - clamped to max
            (100.0, False, 10.0),  # Way too large - clamped to max
        ],
    )
    def test_set_step_size_command_validation(
        self, step_size, expected_valid, expected_clamped
    ):
        """Test 'set_step_size' command validation with various values."""
        command = {"type": "set_step_size", "step_size": step_size}

        self._execute_command_generator(command)

        if expected_valid:
            # Valid values should call set_mount_step_size and update step_size
            self.mount_control.set_mount_step_size.assert_called_once_with(step_size)
            assert self.mount_control.step_size == step_size
            assert self.console_queue.empty()
        else:
            # Invalid values should be clamped and set_mount_step_size called with clamped value
            self.mount_control.set_mount_step_size.assert_called_once_with(
                expected_clamped
            )
            assert self.mount_control.step_size == expected_clamped

            # Should send warning message
            assert not self.console_queue.empty()
            warning_msg = self.console_queue.get()
            assert warning_msg[0] == "WARNING"

        # Reset mock for next iteration
        self.mount_control.set_mount_step_size.reset_mock()

    def test_spiral_search_command_not_implemented(self):
        """Test 'spiral_search' command raises NotImplementedError."""
        # Create spiral search command
        command = {"type": "spiral_search"}

        # Verify that NotImplementedError is raised
        with pytest.raises(NotImplementedError):
            self._execute_command_generator(command)

    def test_unknown_command_type(self):
        """Test handling of unknown command types."""
        # Create unknown command
        command = {"type": "unknown_command"}

        # Execute the command - should do nothing without error
        self._execute_command_generator(command)

        # Verify no abstract methods were called and no messages sent
        self.mount_control.init_mount.assert_not_called()
        self.mount_control.sync_mount.assert_not_called()
        self.mount_control.stop_mount.assert_not_called()
        self.mount_control.move_mount_to_target.assert_not_called()
        self.mount_control.adjust_mount_drift_rates.assert_not_called()
        self.mount_control.move_mount_manual.assert_not_called()
        self.mount_control.set_mount_step_size.assert_not_called()
        self.mount_control.disconnect_mount.assert_not_called()

        assert self.console_queue.empty()


class TestMountProgressMessages(TestMountControl):
    """The progress messages that the screen shows after a success."""

    def _run(self, command):
        for _step in self.mount_control._process_command(command, 2, 0.01):
            pass

    def test_messages_after_success(self):
        self.shared_state.datetime.return_value = None
        self._run({"type": "goto_target", "ra": 10.0, "dec": 20.0})
        self.mount_control.notify.assert_called_with("Slewing")
        self._run({"type": "sync", "ra": 10.0, "dec": 20.0})
        self.mount_control.notify.assert_called_with("Mount synced")
        self.mount_control.step_size = 1.0
        self._run({"type": "reduce_step_size"})
        self.mount_control.notify.assert_called_with("Step 30.0'")
        self._run({"type": "manual_movement", "direction": "north"})
        self.mount_control.notify.assert_called_with("North 30.0'")
        self._run({"type": "stop_movement"})
        self.mount_control.notify.assert_called_with("Mount stopped")
        assert self.console_queue.empty()

    def test_no_success_message_after_failure(self):
        self.mount_control.sync_mount = Mock(return_value=False)
        self._run({"type": "sync", "ra": 10.0, "dec": 20.0})
        self.mount_control.notify.assert_not_called()
        assert self.console_queue.get_nowait()[0] == "WARNING"


@pytest.mark.parametrize(
    "command",
    [
        {"type": "manual_movement", "direction": "north"},
        {"type": "manual_movement", "offset": (1.0, 0.0), "label": "N"},
        {"type": "motion_start", "north": 1.0, "east": 0.0},
    ],
)
def test_manual_move_leaves_on_target(command):
    """A manual move takes the mount off the target: the status no longer
    says On target, and drift compensation stops."""
    mount = MountControlBase(Queue(), Queue(), Mock(spec=SharedStateObj))
    mount.notify = Mock()
    mount.move_mount_manual = Mock(return_value=True)
    mount.move_mount_offset = Mock(return_value=True)
    mount.start_motion = Mock(return_value=True)
    mount.state = MountControlPhases.MOUNT_DRIFT_COMPENSATION
    mount.drift_solve_times.append(1.0)
    for _step in mount._process_command(command, 2, 0.01):
        pass
    assert mount.state == MountControlPhases.MOUNT_TRACKING
    assert mount.status_text() in ("Tracking", "Moving")
    assert mount.drift_solve_times == []


@pytest.mark.parametrize(
    "step, text",
    [(2.0, "2.0°"), (0.5, "30.0'"), (1 / 120, '30"')],
)
def test_format_step(step, text):
    assert format_step(step) == text


def test_failed_goto_retries_the_stop():
    """After a failed goto the stop runs with all its retries, and each
    retry waits."""
    mount = MountControlBase(Queue(), Queue(), Mock(spec=SharedStateObj))
    mount.notify = Mock()
    mount.latest_solve = Mock(return_value=None)
    mount.move_mount_to_target = Mock(return_value=False)
    mount.stop_mount = Mock(return_value=False)
    mount.state = MountControlPhases.MOUNT_TRACKING
    start = time.monotonic()
    for _step in mount._process_command(
        {"type": "goto_target", "ra": 1.0, "dec": 2.0}, 2, 0.05
    ):
        pass
    assert mount.move_mount_to_target.call_count == 2
    assert mount.stop_mount.call_count == 2
    # Two goto waits and two stop waits.
    assert time.monotonic() - start >= 0.15


class TestUrgentCommandsAndShutdown:
    def setup_method(self):
        self.mount = MountControlBase(Queue(), Queue(), Mock(spec=SharedStateObj))
        self.mount.stop_mount = Mock(return_value=True)
        self.mount.stop_motion = Mock(return_value=True)
        self.mount.close = Mock()

    def test_stop_runs_first_and_drops_the_moves_before_it(self):
        for command in (
            {"type": "goto_target", "ra": 1.0, "dec": 2.0},
            {"type": "set_step_size", "step_size": 1.0},
            {"type": "stop_movement"},
            {"type": "manual_movement", "direction": "north"},
        ):
            self.mount.mount_queue.put(command)
        assert self.mount._take_urgent() == {"type": "stop_movement"}
        assert self.mount._next_command()["type"] == "set_step_size"
        # A move after the STOP is a new press: it stays.
        assert self.mount._next_command()["type"] == "manual_movement"
        assert self.mount._take_urgent() is None

    def test_shutdown_stops_a_slew_and_a_move(self):
        self.mount.slew_active = Mock(return_value=True)
        self.mount._motion_started = time.monotonic()
        self.mount.shutdown()
        self.mount.stop_motion.assert_called_once()
        self.mount.stop_mount.assert_called_once()
        self.mount.close.assert_called_once()

    def test_shutdown_leaves_a_tracking_mount_alone(self):
        self.mount.shutdown()
        self.mount.stop_motion.assert_not_called()
        self.mount.stop_mount.assert_not_called()
        self.mount.close.assert_called_once()

    def test_run_shuts_down_on_exit(self):
        self.mount.state = MountControlPhases.MOUNT_UNKNOWN
        self.mount.slew_active = Mock(return_value=True)
        self.mount.mount_queue.put({"type": "exit"})
        self.mount.run()
        self.mount.stop_mount.assert_called_once()
        self.mount.close.assert_called_once()

    def test_run_shuts_down_on_an_error(self):
        self.mount.state = MountControlPhases.MOUNT_UNKNOWN
        self.mount.publish_status = Mock(side_effect=RuntimeError("boom"))
        with pytest.raises(RuntimeError):
            self.mount.run()
        self.mount.close.assert_called_once()


class TestStopDuringConnect:
    def test_stop_between_connect_attempts_ends_the_connect(self):
        """STOP during the wait between two connect attempts ends the
        connect: the INIT phase does not start again."""
        mount = MountControlBase(Queue(), Queue(), Mock(spec=SharedStateObj))
        mount.init_mount = Mock(return_value=False)
        mount.disconnect_mount = Mock(return_value=True)
        mount.mount_connected = Mock(return_value=False)
        mount.stop_mount = Mock(return_value=True)
        mount.close = Mock()
        mount.loop_period = Mock(return_value=0.0)
        mount.state = MountControlPhases.MOUNT_INIT_TELESCOPE

        def first_attempt_fails(**_kwargs):
            # The STOP and an exit arrive while INIT waits to retry.
            mount.mount_queue.put({"type": "stop_movement"})
            mount.mount_queue.put({"type": "exit"})
            return False

        mount.init_mount.side_effect = first_attempt_fails
        mount.run()
        mount.init_mount.assert_called_once()
        assert mount.state == MountControlPhases.MOUNT_UNKNOWN
        assert ["WARNING", "Mount not connected"] in list(mount.console_queue.queue)
