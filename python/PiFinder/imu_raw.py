"""
Raw IMU readings for the telemetry.

The BNO055 calculates the orientation itself, and PiFinder uses only that
result. The raw readings (gyroscope, and accelerometer with gravity) let a
developer test another calculation on a recorded session.

The IMU process reads them only while a recording wants them (section "Raw IMU").
It publishes the last readings as one batch. The batches overlap, so the
recorder can miss a batch without a hole in the data. ``new_readings`` drops
the readings that it has already.
"""

import struct
import time
from collections import deque
from typing import Any, Optional

# The sensor calculates 100 new values each second.
READ_PERIOD_S = 0.01
# Readings between two batches, and in each batch.
PUBLISH_EVERY = 20
BATCH_LEN = 60
# Seconds between two checks if a recording wants the readings.
CHECK_PERIOD_S = 1.0

# The values of one sensor unit: m/s² and degrees for each second.
ACCEL_UNIT = 0.01
GYRO_UNIT = 0.0625

# Accelerometer, magnetometer and gyroscope are in one block of registers. One
# read of the block gives values from the same moment.
_FIRST_REGISTER = 0x08
_BLOCK = struct.Struct("<9h")

# A reading: the time, acceleration x y z, turn rate x y z (sensor units).
Reading = tuple[float, int, int, int, int, int, int]


def read_block(sensor: Any) -> Reading:
    """One reading of a BNO055 (I2C)."""
    values = bytearray(_BLOCK.size)
    with sensor.i2c_device as i2c:
        i2c.write_then_readinto(bytes([_FIRST_REGISTER]), values)
    ax, ay, az, _mx, _my, _mz, gx, gy, gz = _BLOCK.unpack(values)
    return (time.monotonic(), ax, ay, az, gx, gy, gz)


def new_readings(batch: Optional[list], after: float) -> list:
    """The readings of the batch that are newer than ``after``."""
    return [reading for reading in batch or () if reading[0] > after]


class RawImuReader:
    """Reads the raw values in the time that the IMU loop has left."""

    def __init__(self, sensor: Any, shared_state: Any) -> None:
        self.sensor = sensor
        self.shared_state = shared_state
        self.wanted = False
        self._next_check = 0.0
        self._next_read = 0.0
        self._since_publish = 0
        self._readings: deque = deque(maxlen=BATCH_LEN)

    def wait(self, seconds: float) -> None:
        """Wait, and read the raw values during the wait when a recording
        wants them."""
        end = time.monotonic() + seconds
        self._check(time.monotonic())
        while self.wanted:
            now = time.monotonic()
            start = max(self._next_read, now)
            if start >= end:
                break
            time.sleep(start - now)
            # A late read does not make the next ones come faster.
            self._next_read = start + READ_PERIOD_S
            self._read()
        rest = end - time.monotonic()
        if rest > 0:
            time.sleep(rest)

    def _check(self, now: float) -> None:
        if self.sensor is None or self.shared_state is None or now < self._next_check:
            return
        self._next_check = now + CHECK_PERIOD_S
        self.wanted = bool(self.shared_state.imu_raw_wanted())

    def _read(self) -> None:
        try:
            self._readings.append(read_block(self.sensor))
        except (OSError, RuntimeError):
            # The IMU loop reports and repairs a bus fault.
            return
        self._since_publish += 1
        if self._since_publish >= PUBLISH_EVERY:
            self._since_publish = 0
            self.shared_state.set_imu_raw(list(self._readings))
