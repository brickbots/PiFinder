"""The raw IMU readings of the telemetry (PiFinder.imu_raw)."""

import json
import queue
import struct
import time
from unittest.mock import MagicMock, patch

import pytest

from PiFinder.clock import unix_time
from PiFinder.imu_raw import (
    BATCH_LEN,
    PUBLISH_EVERY,
    READ_PERIOD_S,
    RawImuReader,
    new_readings,
    read_block,
)
from PiFinder.telemetry import TelemetryManager, TelemetryPlayer

pytestmark = pytest.mark.unit


class Sensor:
    """The registers of a BNO055 with a counter in the acceleration."""

    def __init__(self, fault=False):
        self.i2c_device = self
        self.fault = fault
        self.reads = 0

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def write_then_readinto(self, out, values):
        if self.fault:
            raise OSError("bus")
        assert out == b"\x08"
        self.reads += 1
        values[:] = struct.pack("<9h", self.reads, -2, 981, 7, 7, 7, 16, -32, 48)


class State:
    def __init__(self, wanted=True):
        self.wanted = wanted
        self.batches = []

    def imu_raw_wanted(self):
        return self.wanted

    def set_imu_raw(self, batch):
        self.batches.append(batch)


class Clock:
    """The time module for the reader. Each sleep takes ``late`` seconds more
    than asked, as on a busy computer."""

    def __init__(self, late=0.0):
        self.late = late
        self.now = 1000.0

    def monotonic(self):
        return self.now

    time = monotonic

    def sleep(self, seconds):
        self.now += seconds + self.late


def test_one_block_has_the_acceleration_and_the_turn_rate():
    assert read_block(Sensor())[1:] == (1, -2, 981, 16, -32, 48)


@pytest.mark.parametrize("late", [0.0, 0.004])
def test_reads_during_the_wait_and_publishes_batches(late):
    sensor, state, clock = Sensor(), State(), Clock(late)
    reader = RawImuReader(sensor, state)
    start = clock.now
    with patch("PiFinder.imu_raw.time", clock):
        for _cycle in range(30):
            reader.wait(1 / 30)
    elapsed = clock.now - start
    # Only the last sleep of a wait can end after the wait.
    assert 1.0 - 1e-6 <= elapsed <= 1.0 + 30 * late + 1e-6
    # Late sleeps give fewer readings, but never more.
    assert 0.9 / (READ_PERIOD_S + late) <= sensor.reads <= elapsed / READ_PERIOD_S + 1
    assert len(state.batches) == sensor.reads // PUBLISH_EVERY
    assert len(state.batches[-1]) <= BATCH_LEN


@pytest.mark.parametrize("sensor, wanted", [(Sensor(), False), (None, True)])
def test_no_read_without_a_recording_or_a_sensor(sensor, wanted):
    state = State(wanted)
    reader = RawImuReader(sensor, state)
    start = time.monotonic()
    reader.wait(0.05)
    assert time.monotonic() - start >= 0.05
    assert sensor is None or sensor.reads == 0
    assert state.batches == []


def test_a_bus_fault_does_not_stop_the_loop():
    state = State()
    RawImuReader(Sensor(fault=True), state).wait(0.05)
    assert state.batches == []


def test_new_readings():
    batch = [(1.0, 0), (2.0, 0), (3.0, 0)]
    assert new_readings(batch, 2.0) == [(3.0, 0)]
    assert new_readings(None, 2.0) == []


@pytest.fixture
def manager(tmp_path):
    options = {"telemetry_record": True, "telemetry_sections": ["imu", "imu_raw"]}
    cfg, state = MagicMock(), MagicMock()
    cfg.get_option.side_effect = options.get
    state.datetime.return_value = None
    state.location.return_value = None
    state.current_ui_state.return_value = None
    with patch("PiFinder.telemetry.TELEMETRY_DIR", tmp_path):
        manager = TelemetryManager(cfg, state, queue.Queue())
        yield manager, options, state
        manager.stop()


def test_overlapping_batches_give_each_reading_once(manager):
    manager, _options, state = manager
    t = time.monotonic() + 1.0
    readings = [(t + n / 100, n, 0, 981, 1, 2, 3) for n in range(100)]
    for end in (20, 40, 40, 80, 100):
        state.imu_raw.return_value = readings[max(0, end - BATCH_LEN) : end]
        manager._raw_poll = 0.0
        manager.flush()
    session = manager._recorder.get_session_dir()
    manager._recorder._do_flush()
    events = [json.loads(x) for x in (session / "session.jsonl").open()]
    raw = [event for event in events if event["e"] == "imur"]
    assert [r[1] for event in raw for r in event["s"]] == list(range(100))
    times = [event["t"] + r[0] / 1000 for event in raw for r in event["s"]]
    assert times == pytest.approx([unix_time(r[0]) for r in readings], abs=2e-4)
    assert events[0]["cfg"]["imu_raw_units"] == {
        "accel_m_s2": 0.01,
        "gyro_deg_s": 0.0625,
    }
    # A replay skips the raw readings.
    manager._player = TelemetryPlayer(session)
    manager._player._base_time = 0.0
    manager._player._replay_start = 0.0
    assert manager.next_replay_message() is None
    manager._player = None


def test_the_imu_process_reads_only_for_a_recording(manager):
    manager, options, state = manager
    commands: queue.Queue = queue.Queue()

    def send(command):
        commands.put((command, None))
        manager.poll_commands(commands)

    state.set_imu_raw_wanted.assert_called_with(True)
    options["telemetry_sections"] = ["imu"]
    send("telemetry_update_sections")
    state.set_imu_raw_wanted.assert_called_with(False)
    options["telemetry_sections"] = ["imu_raw"]
    send("telemetry_update_sections")
    state.set_imu_raw_wanted.assert_called_with(True)
    send("telemetry_record_off")
    state.set_imu_raw_wanted.assert_called_with(False)
