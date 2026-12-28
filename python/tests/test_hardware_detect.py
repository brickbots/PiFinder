"""
Unit tests for hardware_detect.

The I2C reads are faked: ``read_register`` is replaced by a stand-in that
returns a chosen byte, raises a chosen OSError, or blocks, so each check
result and the time limit can be exercised without real hardware.
"""

import errno
import fcntl
import os
import sys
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
    assert hardware_detect.board_model(tmp_path / "missing") == ""
    assert hardware_detect.is_compute_module(tmp_path / "missing") is False


@pytest.mark.unit
def test_read_register_uses_atomic_i2c_rdwr(monkeypatch):
    """read_register performs one combined repeated-start I2C_RDWR ioctl
    rather than separate write() and read() calls."""
    calls = []
    closed = []

    monkeypatch.setattr(os, "open", lambda path, flags: 42)
    monkeypatch.setattr(os, "close", lambda fd: closed.append(fd))

    def fake_ioctl(fd, request, arg):
        calls.append((fd, request, arg.nmsgs))
        assert arg.nmsgs == 2
        w_msg, r_msg = arg.msgs[0], arg.msgs[1]
        assert w_msg.addr == BNO055_ADDRESS
        assert w_msg.flags == 0
        assert w_msg.len == 1
        assert w_msg.buf[0] == hardware_detect.BNO055_CHIP_ID_REGISTER
        assert r_msg.addr == BNO055_ADDRESS
        assert r_msg.flags == hardware_detect.I2C_M_RD
        assert r_msg.len == 1
        r_msg.buf[0] = BNO055_CHIP_ID
        return 0

    monkeypatch.setattr(fcntl, "ioctl", fake_ioctl)

    assert (
        hardware_detect.read_register(
            1, BNO055_ADDRESS, hardware_detect.BNO055_CHIP_ID_REGISTER
        )
        == BNO055_CHIP_ID
    )
    assert calls == [(42, hardware_detect.I2C_RDWR, 2)]
    assert closed == [42]


@pytest.mark.unit
def test_charger_probed_before_imu_under_shared_bus_lock(monkeypatch):
    """On Linux every transfer shares adapter->bus_lock. Probing charger first
    guarantees a healthy charger succeeds before a wedged IMU is addressed."""
    assert list(hardware_detect.PROBES)[0] == "charger"
    bus_lock = threading.Lock()
    order = []
    stuck = threading.Event()

    def locked_bus(bus, address, register):
        with bus_lock:
            order.append(address)
            if address == BNO055_ADDRESS:
                # Hold the bus lock until released after timeout.
                stuck.wait(10)
                raise OSError(errno.ETIMEDOUT, "timed out")
            if address == BQ25895_ADDRESS:
                return GOOD_PN_REGISTER
            raise OSError(errno.EREMOTEIO, "no ACK")

    monkeypatch.setattr(hardware_detect, "read_register", locked_bus)
    try:
        checks = hardware_detect.check_devices(bus=1, timeout=0.3)
    finally:
        stuck.set()
    assert checks == {"charger": CHECK_OK, "imu": CHECK_FAULT}
    assert order == [BQ25895_ADDRESS, BNO055_ADDRESS]


@pytest.mark.unit
def test_hung_charger_still_leaves_budget_for_healthy_imu(board, monkeypatch):
    """A hung charger consumes only its share of the timeout so a healthy IMU
    is still checked and remains usable."""
    monkeypatch.setattr(hardware_detect, "CHECK_TIMEOUT_S", 0.3)
    stuck = threading.Event()
    board({BQ25895_ADDRESS: stuck, **GOOD_IMU})
    started = time.monotonic()
    try:
        caps = hardware_detect.detect_capabilities()
    finally:
        stuck.set()
    assert time.monotonic() - started < 2
    assert caps.charger_check == CHECK_FAULT
    assert caps.has_bq25895 is False
    assert caps.imu_check == CHECK_OK
    assert caps.imu_usable is True
    assert caps.degraded_parts() == ["BATT"]


@pytest.mark.unit
def test_subprocess_timeout_kills_child_and_leaves_no_threads():
    """Real hardware probes run in an exec-isolated subprocess: a timed-out
    probe is killed with SIGKILL and leaves no I2C check thread behind.
    Other threads of the test process (pytest-xdist) can start and stop."""
    started = time.monotonic()
    result, duration, warnings = hardware_detect._run_probe_subprocess(
        "imu",
        1,
        hardware_detect.PROBES["imu"],
        timeout=0.1,
        cmd=[sys.executable, "-c", "import time; time.sleep(10)"],
    )
    elapsed = time.monotonic() - started
    assert result is None
    assert duration is None
    assert warnings == []
    assert elapsed < 1.0
    assert not [t for t in threading.enumerate() if t.name.startswith("i2c-check")]


@pytest.mark.unit
def test_helper_that_cannot_start_is_a_fault():
    """A helper that cannot start must not stop the boot."""
    result, duration, warnings = hardware_detect._run_probe_subprocess(
        "imu",
        1,
        hardware_detect.PROBES["imu"],
        timeout=1.0,
        cmd=["/nonexistent/python-for-the-test"],
    )
    assert result == CHECK_FAULT
    assert duration is None
    assert "did not start" in warnings[0]


@pytest.mark.unit
@pytest.mark.parametrize("output", ["not json", '{"duration": 0.1}', "[1, 2]"])
def test_helper_output_that_is_not_valid_is_a_fault(output):
    result, _duration, warnings = hardware_detect._run_probe_subprocess(
        "imu",
        1,
        hardware_detect.PROBES["imu"],
        timeout=5.0,
        cmd=[sys.executable, "-c", f"print({output!r})"],
    )
    assert result == CHECK_FAULT
    assert "not valid" in warnings[0]


@pytest.mark.unit
def test_real_helper_without_an_i2c_bus(monkeypatch, tmp_path):
    """The real helper process on a computer without the bus: ABSENT."""
    monkeypatch.setattr(hardware_detect, "I2C_DEV", str(tmp_path / "i2c-{}"))
    checks = hardware_detect.check_devices(bus=1, timeout=10)
    assert checks == {"charger": CHECK_ABSENT, "imu": CHECK_ABSENT}


@pytest.mark.unit
@pytest.mark.parametrize(
    "transient",
    [OSError(errno.EREMOTEIO, "clock stretch NACK"), 0x00],
)
def test_run_probe_retries_fast_transient_glitch(monkeypatch, transient, caplog):
    """A single fast transient NACK or garbled byte does not permanently
    disable a healthy IMU."""
    responses = iter([transient, transient, BNO055_CHIP_ID])
    seen = []

    def flaky(bus, address, register):
        seen.append(address)
        item = next(responses)
        if isinstance(item, OSError):
            raise item
        return item

    monkeypatch.setattr(hardware_detect, "read_register", flaky)
    result = hardware_detect.run_probe(
        1, hardware_detect.PROBES["imu"], attempts=3, retry_delay=0.0
    )
    assert result == CHECK_OK
    assert len(seen) == 3
    assert caplog.text == ""


@pytest.mark.unit
def test_run_probe_does_not_retry_slow_bus_fault(monkeypatch):
    """A slow failure (holding the bus) is not retried."""
    monkeypatch.setattr(hardware_detect, "RETRY_FAST_LIMIT_S", 0.01)
    calls = 0

    def slow_fault(bus, address, register):
        nonlocal calls
        calls += 1
        time.sleep(0.02)
        raise OSError(errno.EIO, "bus held")

    monkeypatch.setattr(hardware_detect, "read_register", slow_fault)
    result = hardware_detect.run_probe(
        1, hardware_detect.PROBES["imu"], attempts=3, retry_delay=0.0
    )
    assert result == CHECK_FAULT
    assert calls == 1
