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

The check never stops the boot. Each I2C device gets one atomic repeated-start
register read (``I2C_RDWR``) inside a short-lived helper subprocess, checked
sequentially (charger first, then IMU) under one shared time limit. Running
probes sequentially avoids kernel ``i2c_adapter->bus_lock`` contention and
wire interleaving, and probing the charger first ensures a hung IMU cannot
starve a healthy charger. Running each probe in an ``exec``-isolated
subprocess means a timed-out read can be killed without leaving a live daemon
thread or open ``/dev/i2c-N`` file descriptor behind when ``main()`` forks
child processes.

Standard library only: the reads use ``/dev/i2c-N`` directly, so this module
loads on a development computer without blinka or an I2C bus.
"""

import argparse
import ctypes
import errno
import fcntl
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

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

# Quick retries for a single transient bus glitch (e.g. BCM2711 clock-stretch
# NACK or BNO055 coming out of reset). Only attempts that fail quickly are
# retried, so a slow/hung device never burns extra time.
PROBE_ATTEMPTS = 3
RETRY_DELAY_S = 0.05
RETRY_FAST_LIMIT_S = 0.2

# Non-blocking reap window after SIGKILL on a timed-out probe child.
KILL_REAP_ATTEMPTS = 5
KILL_REAP_SLEEP_S = 0.01

# The default hardware I2C bus of a Raspberry Pi (board.I2C()).
DEFAULT_BUS = 1
I2C_DEV = "/dev/i2c-{}"
# Linux i2c-dev ioctl for a combined repeated-start transfer (linux/i2c-dev.h).
I2C_RDWR = 0x0707
I2C_M_RD = 0x0001
# The errors of a transfer that no device acknowledged: EREMOTEIO from the
# hardware controller, ENXIO from i2c-gpio.
NO_ACK_ERRNOS = (errno.EREMOTEIO, errno.ENXIO)
# Fast transient errors worth retrying (never ENOENT, EACCES or ETIMEDOUT).
RETRY_ERRNOS = (*NO_ACK_ERRNOS, errno.EIO)

MODEL_FILE = Path("/proc/device-tree/model")


class _I2CMsg(ctypes.Structure):
    """Matches ``struct i2c_msg`` in ``<linux/i2c.h>``."""

    _fields_ = [
        ("addr", ctypes.c_uint16),
        ("flags", ctypes.c_uint16),
        ("len", ctypes.c_uint16),
        ("buf", ctypes.POINTER(ctypes.c_uint8)),
    ]


class _I2CRdwrIoctlData(ctypes.Structure):
    """Matches ``struct i2c_rdwr_ioctl_data`` in ``<linux/i2c-dev.h>``."""

    _fields_ = [
        ("msgs", ctypes.POINTER(_I2CMsg)),
        ("nmsgs", ctypes.c_uint32),
    ]


@dataclass(frozen=True)
class Probe:
    """One register read: the device answers OK when ``accept`` is true
    for the byte that it returns. With ``strict`` False, a device that
    answers with another value is also OK, and the log has the value."""

    address: int
    register: int
    accept: Callable[[int], bool]
    strict: bool = True


# Charger is probed before IMU: a healthy charger responds in < 1 ms before
# we ever address a potentially wedged IMU (which could hold adapter->bus_lock).
PROBES: Dict[str, Probe] = {
    # The battery monitor does not check the part number, and a related
    # part of the charger family can have another one. Any answer at the
    # address starts the battery monitor.
    "charger": Probe(
        BQ25895_ADDRESS,
        BQ25895_PN_REGISTER,
        lambda v: (v >> 3) & 0b111 == BQ25895_PN,
        strict=False,
    ),
    # The IMU driver (adafruit_bno055) refuses a chip ID other than 0xA0,
    # so a different ID cannot work and is a fault.
    "imu": Probe(
        BNO055_ADDRESS, BNO055_CHIP_ID_REGISTER, lambda v: v == BNO055_CHIP_ID
    ),
}


def board_model(model_file: Path = MODEL_FILE) -> str:
    """The board name of the device tree, such as "Raspberry Pi 4 Model B
    Rev 1.5", or "" when there is none."""
    try:
        return model_file.read_bytes().rstrip(b"\x00").decode(errors="replace")
    except OSError:
        return ""


def is_compute_module(model_file: Path = MODEL_FILE) -> bool:
    """True on a Raspberry Pi Compute Module board.

    rev4 is the only PiFinder built on a Compute Module (CM4), so this marks
    rev4 without the charger, which does not answer while no battery is in.
    """
    return board_model(model_file).startswith("Raspberry Pi Compute Module")


def i2c_bus_number() -> int:
    """The bus of the PiFinder devices, as i2c_bus.get_i2c() selects it:
    the i2c-gpio adapter when the device tree has one, else bus 1."""
    gpio_bus = find_gpio_bus()
    return DEFAULT_BUS if gpio_bus is None else gpio_bus


def read_register(bus: int, address: int, register: int) -> int:
    """One byte from ``register`` of the device at ``address`` using a single
    atomic ``I2C_RDWR`` repeated-start transfer.

    Raises OSError: ENOENT when the bus does not exist, a NO_ACK_ERRNOS
    error when no device answers, other errors for a bus fault.
    """
    write_buf = (ctypes.c_uint8 * 1)(register & 0xFF)
    read_buf = (ctypes.c_uint8 * 1)()
    msgs = (_I2CMsg * 2)(
        _I2CMsg(addr=address, flags=0, len=1, buf=write_buf),
        _I2CMsg(addr=address, flags=I2C_M_RD, len=1, buf=read_buf),
    )
    ioctl_data = _I2CRdwrIoctlData(msgs=msgs, nmsgs=2)
    fd = os.open(I2C_DEV.format(bus), os.O_RDWR)
    try:
        fcntl.ioctl(fd, I2C_RDWR, ioctl_data)
    finally:
        os.close(fd)
    return int(read_buf[0])


_DEFAULT_READ_REGISTER = read_register


def _probe_with_warnings(
    bus: int,
    probe: Probe,
    *,
    attempts: int = PROBE_ATTEMPTS,
    retry_delay: float = RETRY_DELAY_S,
    deadline: Optional[float] = None,
) -> Tuple[str, List[str]]:
    """Run one probe with bounded fast retries, returning ``(result, warnings)``.

    Does not touch ``logging`` directly so helper subprocesses or test-double
    threads never contend on ``logging._lock``; the caller logs all warnings.
    """
    last_result = CHECK_FAULT
    last_warning: Optional[str] = None
    total_attempts = max(1, attempts)

    for attempt in range(total_attempts):
        started = time.monotonic()
        retryable = False
        last_warning = None
        try:
            value = read_register(bus, probe.address, probe.register)
        except OSError as e:
            if e.errno == errno.ENOENT:
                return CHECK_ABSENT, []
            if e.errno in NO_ACK_ERRNOS:
                last_result = CHECK_ABSENT
                retryable = True
            else:
                last_result = CHECK_FAULT
                last_warning = f"I2C check: bus fault at 0x{probe.address:02x}: {e}"
                retryable = e.errno in RETRY_ERRNOS
        else:
            if probe.accept(value):
                return CHECK_OK, []
            last_warning = (
                f"I2C check: unexpected value 0x{value:02x} "
                f"at 0x{probe.address:02x} register 0x{probe.register:02x}"
            )
            if not probe.strict:
                return CHECK_OK, [last_warning]
            last_result = CHECK_FAULT
            retryable = True

        elapsed = time.monotonic() - started
        if (
            not retryable
            or attempt + 1 >= total_attempts
            or elapsed >= RETRY_FAST_LIMIT_S
        ):
            break
        if deadline is not None and time.monotonic() + retry_delay >= deadline:
            break
        if retry_delay > 0:
            time.sleep(retry_delay)

    warnings = [last_warning] if last_warning is not None else []
    return last_result, warnings


def run_probe(
    bus: int,
    probe: Probe,
    *,
    attempts: int = PROBE_ATTEMPTS,
    retry_delay: float = RETRY_DELAY_S,
) -> str:
    """CHECK_OK, CHECK_ABSENT or CHECK_FAULT for one device."""
    result, warnings = _probe_with_warnings(
        bus, probe, attempts=attempts, retry_delay=retry_delay
    )
    for msg in warnings:
        logger.warning("%s", msg)
    return result


def _subprocess_env() -> Dict[str, str]:
    """Environment ensuring the helper subprocess imports this PiFinder tree."""
    python_root = str(Path(__file__).resolve().parent.parent)
    existing = os.environ.get("PYTHONPATH")
    pythonpath = f"{python_root}{os.pathsep}{existing}" if existing else python_root
    return {**os.environ, "PYTHONPATH": pythonpath}


def _reap_killed_proc(proc: subprocess.Popen[str]) -> None:
    """Reap a SIGKILLed helper subprocess non-blockingly.

    If the child is stuck in uninterruptible kernel sleep (D-state) inside an
    I2C driver, a blocking ``proc.wait()`` would stall the parent past the
    check time limit; polling briefly reaps interruptible children right away
    without risking a hang.
    """
    for attempt in range(KILL_REAP_ATTEMPTS):
        if proc.poll() is not None:
            return
        if attempt + 1 < KILL_REAP_ATTEMPTS:
            time.sleep(KILL_REAP_SLEEP_S)
    proc.returncode = -signal.SIGKILL


def _run_probe_subprocess(
    name: str,
    bus: int,
    probe: Probe,
    timeout: float,
    cmd: Optional[List[str]] = None,
) -> Tuple[Optional[str], Optional[float], List[str]]:
    """Run one probe in an ``exec``-isolated helper subprocess with a hard
    time limit.

    Uses ``subprocess.Popen`` (``posix_spawn``/``exec``) so there is no
    multi-threaded ``fork()`` hazard, no lingering daemon thread, and no
    inherited ``/dev/i2c-N`` file descriptor in the parent process.
    """
    if cmd is None:
        cmd = [
            sys.executable,
            "-m",
            "PiFinder.hardware_detect",
            "--probe",
            name,
            "--bus",
            str(bus),
            "--timeout",
            str(timeout),
            "--i2c-dev",
            I2C_DEV,
        ]
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            env=_subprocess_env(),
        )
    except OSError as e:
        # No process could start (no memory, no executable): a fault of the
        # check, which must not stop the boot.
        return (
            CHECK_FAULT,
            None,
            [f"I2C check: probe helper did not start for 0x{probe.address:02x}: {e}"],
        )
    try:
        stdout, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        if proc.stdout is not None:
            proc.stdout.close()
        _reap_killed_proc(proc)
        return None, None, []

    if proc.returncode != 0 or not stdout.strip():
        return (
            CHECK_FAULT,
            None,
            [f"I2C check: probe helper failed for 0x{probe.address:02x}"],
        )
    try:
        data = json.loads(stdout)
        return data["result"], data["duration"], data.get("warnings", [])
    except (ValueError, KeyError, TypeError):
        return (
            CHECK_FAULT,
            None,
            [f"I2C check: probe helper output not valid for 0x{probe.address:02x}"],
        )


def _run_probe_in_thread(
    bus: int, probe: Probe, timeout: float
) -> Tuple[Optional[str], Optional[float], List[str]]:
    """In-process fallback used when ``read_register`` is replaced by a test
    double or a custom Probe is passed directly."""
    box: Dict[str, object] = {}

    def worker() -> None:
        started = time.monotonic()
        result, warnings = _probe_with_warnings(bus, probe, deadline=started + timeout)
        box["duration"] = time.monotonic() - started
        box["warnings"] = warnings
        box["result"] = result

    thread = threading.Thread(
        target=worker, name=f"i2c-check-0x{probe.address:02x}", daemon=True
    )
    thread.start()
    thread.join(timeout)
    result = box.get("result")
    if not isinstance(result, str):
        return None, None, []
    duration = box.get("duration")
    warnings = box.get("warnings")
    return (
        result,
        duration if isinstance(duration, float) else None,
        warnings if isinstance(warnings, list) else [],
    )


def check_devices(
    probes: Optional[Dict[str, Probe]] = None,
    bus: Optional[int] = None,
    timeout: Optional[float] = None,
) -> Dict[str, str]:
    """Check each probe sequentially under one shared time limit.

    Each probe receives an equal share of the remaining time budget, so a fast
    probe leaves almost the entire budget for the next device, while a hung
    first probe still leaves budget for later probes. Real hardware probes run
    in ``exec``-isolated helper subprocesses; monkeypatched test doubles run
    in-process with the same sequential ordering and timeout budget.
    """
    probes = PROBES if probes is None else probes
    bus = i2c_bus_number() if bus is None else bus
    timeout = CHECK_TIMEOUT_S if timeout is None else timeout
    deadline = time.monotonic() + timeout
    use_subprocess = read_register is _DEFAULT_READ_REGISTER

    checks: Dict[str, str] = {}
    probe_items = list(probes.items())
    for index, (name, probe) in enumerate(probe_items):
        remaining_probes = len(probe_items) - index
        remaining = max(0.0, deadline - time.monotonic())
        probe_timeout = remaining / remaining_probes

        if use_subprocess and name in PROBES and PROBES[name] == probe:
            result, duration, warnings = _run_probe_subprocess(
                name, bus, probe, probe_timeout
            )
        else:
            result, duration, warnings = _run_probe_in_thread(bus, probe, probe_timeout)
        for msg in warnings:
            logger.warning("%s", msg)
        if result is None:
            logger.warning(
                "I2C check: %s (0x%02x) did not answer in %.1f s",
                name,
                probe.address,
                probe_timeout,
            )
            result = CHECK_FAULT
        checks[name] = result
        logger.info(
            "I2C check: %s (0x%02x) %s in %.2f s",
            name,
            probe.address,
            result,
            probe_timeout if duration is None else duration,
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


def _cli_main(argv: Optional[List[str]] = None) -> int:
    """Entry point for the short-lived probe helper subprocess."""
    global I2C_DEV
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--probe", required=True)
    parser.add_argument("--bus", type=int, required=True)
    parser.add_argument("--timeout", type=float, required=True)
    parser.add_argument("--i2c-dev", default=I2C_DEV)
    args = parser.parse_args(argv)
    I2C_DEV = args.i2c_dev
    probe = PROBES[args.probe]
    started = time.monotonic()
    result, warnings = _probe_with_warnings(
        args.bus, probe, deadline=started + args.timeout
    )
    duration = time.monotonic() - started
    sys.stdout.write(
        json.dumps({"result": result, "duration": duration, "warnings": warnings})
    )
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli_main())
