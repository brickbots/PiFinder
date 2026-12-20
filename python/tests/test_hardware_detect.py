"""
Unit tests for hardware_detect.

The I2C reads are faked: ``read_register`` is replaced by a stand-in that
returns a chosen byte, raises a chosen OSError, or blocks, so each check
result and the time limit can be exercised without real hardware.
"""

import errno
import threading
import time

import pytest

from PiFinder import hardware_detect
from PiFinder.hardware_detect import (
    BNO055_ADDRESS,
    BNO055_CHIP_ID,
    BQ25895_ADDRESS,
    BQ25895_PN,
)
from PiFinder.types.hardware import (
    CHECK_ABSENT,
    CHECK_FAULT,
    CHECK_OK,
    HardwareCapabilities,
)

GOOD_PN_REGISTER = BQ25895_PN << 3


def fake_bus(devices):
    """A stand-in for read_register. ``devices`` maps an address to a
    byte, an OSError to raise, or a threading.Event to wait on (a device
    that holds the bus). A missing address does not acknowledge."""

    def read_register(bus, address, register):
        device = devices.get(address)
        if device is None:
            raise OSError(errno.EREMOTEIO, "no ACK")
        if isinstance(device, OSError):
            raise device
        if isinstance(device, threading.Event):
            device.wait(10)
            raise OSError(errno.ETIMEDOUT, "timed out")
        return device

    return read_register


@pytest.fixture
def board(monkeypatch):
    """Set the I2C devices and the board model for detect_capabilities."""

    def setup(devices, compute_module=False):
        monkeypatch.setattr(hardware_detect, "read_register", fake_bus(devices))
        monkeypatch.setattr(hardware_detect, "i2c_bus_number", lambda: 1)
        monkeypatch.setattr(
            hardware_detect, "is_compute_module", lambda: compute_module
        )

    return setup


GOOD_IMU = {BNO055_ADDRESS: BNO055_CHIP_ID}
GOOD_CHARGER = {BQ25895_ADDRESS: GOOD_PN_REGISTER}


@pytest.mark.unit
def test_rev4_with_battery(board):
    board({**GOOD_IMU, **GOOD_CHARGER})
    caps = hardware_detect.detect_capabilities()
    assert caps.has_bq25895 is True
    assert caps.is_rev4 is True and caps.has_buzzer is True
    assert caps.imu_check == CHECK_OK and caps.charger_check == CHECK_OK
    assert caps.degraded_parts() == []


@pytest.mark.unit
def test_rev3(board):
    board(GOOD_IMU)
    caps = hardware_detect.detect_capabilities()
    assert caps.has_bq25895 is False
    assert caps.is_rev4 is False and caps.has_buzzer is False
    assert caps.charger_check == CHECK_ABSENT
    assert caps.degraded_parts() == []


@pytest.mark.unit
def test_rev4_without_battery_is_detected_by_board_model(board):
    """CM4 with no battery: the charger does not answer, the board model
    still marks rev4 (display, buzzer); no battery monitor, no warning."""
    board(GOOD_IMU, compute_module=True)
    caps = hardware_detect.detect_capabilities()
    assert caps.is_rev4 is True and caps.has_buzzer is True
    assert caps.has_bq25895 is False
    assert caps.degraded_parts() == []


@pytest.mark.unit
def test_imu_that_holds_the_bus_does_not_stop_the_start(board, monkeypatch):
    """Issue brickbots#752: a bad IMU holds each transfer. The check ends at
    its time limit, the IMU is a fault, and the charger still counts."""
    monkeypatch.setattr(hardware_detect, "CHECK_TIMEOUT_S", 0.2)
    stuck = threading.Event()
    board({BNO055_ADDRESS: stuck, **GOOD_CHARGER})
    started = time.monotonic()
    try:
        caps = hardware_detect.detect_capabilities()
    finally:
        stuck.set()
    assert time.monotonic() - started < 2
    assert caps.imu_check == CHECK_FAULT
    assert caps.imu_usable is False
    assert caps.has_bq25895 is True
    assert caps.degraded_parts() == ["IMU"]


@pytest.mark.unit
def test_check_devices_uses_the_time_limit(monkeypatch):
    stuck = threading.Event()
    probes = {"imu": hardware_detect.PROBES["imu"]}
    monkeypatch.setattr(
        hardware_detect, "read_register", fake_bus({BNO055_ADDRESS: stuck})
    )
    try:
        started = time.monotonic()
        checks = hardware_detect.check_devices(probes, bus=1, timeout=0.1)
        elapsed = time.monotonic() - started
    finally:
        stuck.set()
    assert checks == {"imu": CHECK_FAULT}
    assert elapsed < 1


@pytest.mark.unit
def test_absent_imu_is_a_warning(board):
    board(GOOD_CHARGER)
    caps = hardware_detect.detect_capabilities()
    assert caps.imu_check == CHECK_ABSENT
    assert caps.degraded_parts() == ["IMU"]


@pytest.mark.unit
def test_charger_bus_error_is_a_battery_warning(board):
    board({**GOOD_IMU, BQ25895_ADDRESS: OSError(errno.EIO, "bus error")})
    caps = hardware_detect.detect_capabilities()
    assert caps.charger_check == CHECK_FAULT
    assert caps.has_bq25895 is False
    assert caps.degraded_parts() == ["BATT"]


@pytest.mark.unit
def test_wrong_chip_id_is_a_fault(board):
    board({BNO055_ADDRESS: 0x00, **GOOD_CHARGER})
    caps = hardware_detect.detect_capabilities()
    assert caps.imu_check == CHECK_FAULT


@pytest.mark.unit
def test_charger_with_another_part_number_still_counts(board, caplog):
    """The battery monitor does not check the part number, so a charger
    that answers with another one still starts it. The log has the value."""
    board({**GOOD_IMU, BQ25895_ADDRESS: 0b000_000})
    caps = hardware_detect.detect_capabilities()
    assert caps.charger_check == CHECK_OK
    assert caps.has_bq25895 is True
    assert "unexpected value 0x00 at 0x6a" in caplog.text


@pytest.mark.unit
def test_charger_part_number_uses_bits_5_to_3(board):
    """The other bits of REG14 (reset, revision) do not change the result."""
    board({**GOOD_IMU, BQ25895_ADDRESS: GOOD_PN_REGISTER | 0b1000_0011})
    assert hardware_detect.detect_capabilities().charger_check == CHECK_OK


@pytest.mark.unit
@pytest.mark.parametrize(
    "error,expected",
    [
        (errno.EREMOTEIO, CHECK_ABSENT),
        (errno.ENXIO, CHECK_ABSENT),
        (errno.ENOENT, CHECK_ABSENT),
        (errno.ETIMEDOUT, CHECK_FAULT),
        (errno.EIO, CHECK_FAULT),
        (errno.EACCES, CHECK_FAULT),
    ],
)
def test_run_probe_errors(monkeypatch, error, expected):
    monkeypatch.setattr(
        hardware_detect,
        "read_register",
        fake_bus({BNO055_ADDRESS: OSError(error, "x")}),
    )
    assert hardware_detect.run_probe(1, hardware_detect.PROBES["imu"]) == expected


@pytest.mark.unit
def test_no_i2c_bus_on_a_development_computer(monkeypatch, tmp_path):
    """The real read_register on a bus that does not exist: ABSENT."""
    monkeypatch.setattr(hardware_detect, "I2C_DEV", str(tmp_path / "i2c-{}"))
    checks = hardware_detect.check_devices(bus=1, timeout=1)
    assert checks == {"imu": CHECK_ABSENT, "charger": CHECK_ABSENT}


@pytest.mark.unit
def test_fake_hardware_has_no_check_and_no_warning():
    caps = HardwareCapabilities()
    assert caps.imu_usable is True
    assert caps.degraded_parts() == []


@pytest.mark.unit
@pytest.mark.parametrize(
    "model,expected",
    [
        (b"Raspberry Pi Compute Module 4 Rev 1.0\x00", True),
        (b"Raspberry Pi Compute Module 5 Rev 1.0\x00", True),
        (b"Raspberry Pi 4 Model B Rev 1.4\x00", False),
    ],
)
def test_is_compute_module(tmp_path, model, expected):
    f = tmp_path / "model"
    f.write_bytes(model)
    assert hardware_detect.is_compute_module(f) is expected


@pytest.mark.unit
def test_is_compute_module_without_model_file(tmp_path):
    assert hardware_detect.is_compute_module(tmp_path / "missing") is False
