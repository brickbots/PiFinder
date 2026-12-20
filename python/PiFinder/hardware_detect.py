#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
Startup hardware detection for rev-dependent optional hardware.

Builds a :class:`HardwareCapabilities` record once at startup (published
into ``SharedStateObj`` via ``set_hardware()``) that downstream code uses
as the single source of truth for "is this board a rev4 with the
BQ25895 charger?" and "does the IMU answer?". The battery monitor only
spawns when the charger answers, and the IMU process only reads the
sensor when the IMU answers.

The check never stops the boot. Each I2C device gets one register read
in a thread of its own, and all reads share one time limit. A bad device
can hold the bus for each transfer (a bus scan of all addresses then
takes about 1.5 minutes), so the check reads only the addresses of the
known devices and does not wait past the limit.

Standard library only: the reads use /dev/i2c-N directly, so this module
loads on a development computer without blinka or an I2C bus.
"""

import errno
import fcntl
import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, Optional

from PiFinder.i2c_adapters import find_gpio_bus
from PiFinder.types.hardware import (
    CHECK_ABSENT,
    CHECK_FAULT,
    CHECK_OK,
    HardwareCapabilities,
)

logger = logging.getLogger("HardwareDetect")

# BQ25895 single-cell Li-ion charger, I2C address 0x6A. REG14 PN[5:3] is
# 0b111 for this part (battery_bq25895.REG14 / EXPECTED_PN).
BQ25895_ADDRESS = 0x6A
BQ25895_PN_REGISTER = 0x14
BQ25895_PN = 0b111

# BNO055 IMU at its default address (imu_pi), chip ID register 0x00.
BNO055_ADDRESS = 0x28
BNO055_CHIP_ID_REGISTER = 0x00
BNO055_CHIP_ID = 0xA0

# The time limit for all reads together. One read of a device that holds
# the bus took about 0.8 s on a unit with a bad IMU.
CHECK_TIMEOUT_S = 3.0

# The default hardware I2C bus of a Raspberry Pi (board.I2C()).
DEFAULT_BUS = 1
I2C_DEV = "/dev/i2c-{}"
# ioctl request of i2c-dev that sets the address for read() and write().
I2C_SLAVE = 0x0703
# The errors of a transfer that no device acknowledged: EREMOTEIO from the
# hardware controller, ENXIO from i2c-gpio.
NO_ACK_ERRNOS = (errno.EREMOTEIO, errno.ENXIO)

MODEL_FILE = Path("/proc/device-tree/model")


@dataclass(frozen=True)
class Probe:
    """One register read: the device answers OK when ``accept`` is true
    for the byte that it returns. With ``strict`` False, a device that
    answers with another value is also OK, and the log has the value."""

    address: int
    register: int
    accept: Callable[[int], bool]
    strict: bool = True


PROBES: Dict[str, Probe] = {
    # The IMU driver (adafruit_bno055) refuses a chip ID other than 0xA0,
    # so a different ID cannot work and is a fault.
    "imu": Probe(
        BNO055_ADDRESS, BNO055_CHIP_ID_REGISTER, lambda v: v == BNO055_CHIP_ID
    ),
    # The battery monitor does not check the part number, and a related
    # part of the charger family can have another one. Any answer at the
    # address starts the battery monitor.
    "charger": Probe(
        BQ25895_ADDRESS,
        BQ25895_PN_REGISTER,
        lambda v: (v >> 3) & 0b111 == BQ25895_PN,
        strict=False,
    ),
}


def is_compute_module(model_file: Path = MODEL_FILE) -> bool:
    """True on a Raspberry Pi Compute Module board.

    rev4 is the only PiFinder built on a Compute Module (CM4), so this marks
    rev4 without the charger, which does not answer while no battery is in.
    """
    try:
        model = model_file.read_bytes().rstrip(b"\x00").decode(errors="replace")
    except OSError:
        return False
    return model.startswith("Raspberry Pi Compute Module")


def i2c_bus_number() -> int:
    """The bus of the PiFinder devices, as i2c_bus.get_i2c() selects it:
    the i2c-gpio adapter when the device tree has one, else bus 1."""
    gpio_bus = find_gpio_bus()
    return DEFAULT_BUS if gpio_bus is None else gpio_bus


def read_register(bus: int, address: int, register: int) -> int:
    """One byte from ``register`` of the device at ``address``.

    Raises OSError: ENOENT when the bus does not exist, a NO_ACK_ERRNOS
    error when no device answers, other errors for a bus fault.
    """
    fd = os.open(I2C_DEV.format(bus), os.O_RDWR)
    try:
        fcntl.ioctl(fd, I2C_SLAVE, address)
        os.write(fd, bytes([register]))
        data = os.read(fd, 1)
    finally:
        os.close(fd)
    if len(data) != 1:
        raise OSError(errno.EIO, "short read")
    return data[0]


def run_probe(bus: int, probe: Probe) -> str:
    """CHECK_OK, CHECK_ABSENT or CHECK_FAULT for one device."""
    try:
        value = read_register(bus, probe.address, probe.register)
    except OSError as e:
        if e.errno in NO_ACK_ERRNOS or e.errno == errno.ENOENT:
            return CHECK_ABSENT
        logger.warning("I2C check: bus fault at 0x%02x: %s", probe.address, e)
        return CHECK_FAULT
    if probe.accept(value):
        return CHECK_OK
    logger.warning(
        "I2C check: unexpected value 0x%02x at 0x%02x register 0x%02x",
        value,
        probe.address,
        probe.register,
    )
    return CHECK_FAULT if probe.strict else CHECK_OK


def check_devices(
    probes: Optional[Dict[str, Probe]] = None,
    bus: Optional[int] = None,
    timeout: Optional[float] = None,
) -> Dict[str, str]:
    """The result of each probe. A probe that has no result when the time
    limit expires is CHECK_FAULT. Its thread stays behind as a daemon
    thread with its own file descriptor, so it holds no lock that other
    code needs."""
    probes = PROBES if probes is None else probes
    bus = i2c_bus_number() if bus is None else bus
    timeout = CHECK_TIMEOUT_S if timeout is None else timeout
    results: Dict[str, str] = {}
    durations: Dict[str, float] = {}

    def worker(name: str, probe: Probe) -> None:
        started = time.monotonic()
        result = run_probe(bus, probe)
        durations[name] = time.monotonic() - started
        results[name] = result

    threads = [
        threading.Thread(
            target=worker, args=(name, probe), name=f"i2c-check-{name}", daemon=True
        )
        for name, probe in probes.items()
    ]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + timeout
    for thread in threads:
        thread.join(max(0.0, deadline - time.monotonic()))

    checks = {}
    for name, probe in probes.items():
        result = results.get(name)
        if result is None:
            logger.warning(
                "I2C check: %s (0x%02x) did not answer in %.1f s",
                name,
                probe.address,
                timeout,
            )
            result = CHECK_FAULT
        checks[name] = result
        logger.info(
            "I2C check: %s (0x%02x) %s in %.2f s",
            name,
            probe.address,
            result,
            durations.get(name, timeout),
        )
    return checks


def detect_capabilities() -> HardwareCapabilities:
    """Check the board and return its :class:`HardwareCapabilities`.

    ``is_rev4`` (display and buzzer) is true when the BQ25895 charger
    answers or the board is a Compute Module. The charger does not answer
    without a battery, so the board model keeps a rev4 without a battery on
    the right display. The buzzer is a bare GPIO piezo (PWM ch0) that can't
    be probed directly, so ``has_buzzer`` follows ``is_rev4`` (see
    CONTEXT-MAP "Sound → system-wide").

    ``has_bq25895`` (battery monitor, battery icon) needs the charger to
    answer. ``imu_check`` and ``charger_check`` keep the result of each
    device for the warnings and the Status screen.
    """
    compute_module = is_compute_module()
    checks = check_devices()
    present = checks["charger"] == CHECK_OK
    rev4 = present or compute_module
    return HardwareCapabilities(
        has_bq25895=present,
        has_buzzer=rev4,
        is_rev4=rev4,
        imu_check=checks["imu"],
        charger_check=checks["charger"],
    )
