"""MountControlIndi against a real indiserver and the INDI telescope
simulator. indiserver starts with no driver; the mount code starts the
simulator through the FIFO, as on the device."""

import datetime
import math
import os
import shutil
import socket
import subprocess
import threading
import time
from dataclasses import replace
from pathlib import Path
from queue import Queue
from typing import Callable, Iterator, Optional
from unittest.mock import Mock

import numpy as np
import pytest

from PiFinder import calc_utils, satellites
from PiFinder.mount_client.settings import MODEL_PIFINDER
from PiFinder.mount_client import control_indi as mountcontrol_indi
from PiFinder.mount_client import indi_drivers, pointing_model, track_rates
from PiFinder.calc_utils import FastAltAz
from PiFinder.mount_client.motion_signs import axis_offset
from PiFinder.mount_client.rate_signs import RateSignStore
from PiFinder.mount_client.report import report_sections
from PiFinder.polar_alignment import get_platform_adjustments
from PiFinder.polar_alignment.polar_alignment import axis_to_altaz_error
from PiFinder.mount_client.settings import MIN_ALT_OFF, MountSettings
from PiFinder.mount_client.control_indi import (
    FAST_PERIOD_MS,
    POSITION,
    MountControlIndi,
)
from PiFinder.mount_client.control import (
    RA_ROTATION_OVERSHOOT_DEG,
    MountControlPhases,
    angular_distance,
    local_sidereal_deg,
    plan_ra_rotation,
    ra_rotation_room,
    wrap180,
)
from PiFinder.mount_client.target_follow import (
    MEET_SEARCH_MINUTES,
    FollowPoint,
    FollowStage,
    SatelliteTarget,
    find_pass,
    meet_point,
    wrap_degrees,
)
from PiFinder.sky_sim import MountSource, SkySimSettings, SkySimulator
from PiFinder.pointing_model.mount_dead_reckoning import MountDeadReckoning, Site
from PiFinder.types.coordinates import RaDecRoll
from PiFinder.types.positioning import (
    PointingAxis,
    PointingEstimate,
    PointingMatrix,
    SuccessfulSolve,
)
from PiFinder.state import Location, SharedStateObj
from PiFinder.types.mount import (
    PIER_EAST,
    PIER_WEST,
    ROTATION_DONE,
    ROTATION_REFUSED,
    ROTATION_STOPPED,
    MountStatus,
)

from tests.mount_client import onstep_fake
from tests.mount_client.lx200_fake import FakeLx200, FakeNexus
from tests.mount_client.servocat_fake import FakeServoCat, STOP_GOTO
from tests.mount_client.skywatcher_fake import FakeSkyWatcher

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(shutil.which("indiserver") is None, reason="needs INDI"),
]


# The tests goto fixed RA/Dec positions at the time of the run, so the
# altitude limit is off: a target can be below the horizon.
SIMULATOR_SETTINGS = MountSettings(
    enabled=True,
    model=indi_drivers.SIMULATOR,
    min_alt=MIN_ALT_OFF,
    setup=indi_drivers.EQUATORIAL,
)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _indi_data_dir() -> Path:
    indiserver = Path(shutil.which("indiserver") or "").resolve()
    return indiserver.parent.parent / "share" / "indi"


# The drivers that the tests start. The reset between tests stops them.
TEST_DRIVERS = (
    "indi_simulator_telescope",
    "indi_lx200_OnStep",
    "indi_skywatcherAltAzMount",
    "indi_lx200basic",
    "indi_servocat_telescope",
)


def _child_pids(pid: int) -> list[int]:
    """The processes whose parent is pid: the drivers of an indiserver."""
    children = []
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = stat.read_text().rpartition(")")[2].split()
        except OSError:
            continue
        if int(fields[1]) == pid:
            children.append(int(stat.parent.name))
    return children


def _fifo_write(fifo: Path, text: str) -> None:
    """Write to the indiserver FIFO. indiserver opens the FIFO again after
    each writer closes it, so for a moment it can have no reader."""
    deadline = time.monotonic() + 5
    while True:
        try:
            fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
            try:
                os.write(fd, text.encode())
            finally:
                os.close(fd)
            return
        except OSError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.02)


@pytest.fixture(scope="module")
def indi_server(tmp_path_factory) -> Iterator[tuple[int, subprocess.Popen, Path]]:
    """One indiserver for the module, with no driver. The ``indi`` fixture
    resets it before each test."""
    base = tmp_path_factory.mktemp("indi")
    port = _free_port()
    fifo = base / "run" / "fifo"
    fifo.parent.mkdir()
    os.mkfifo(fifo)
    home = base / "home"
    home.mkdir()
    with pytest.MonkeyPatch.context() as env:
        env.setenv("INDI_FIFO", str(fifo))
        env.setenv("INDI_DATA_DIR", str(_indi_data_dir()))
        proc = subprocess.Popen(
            # A private local socket (-u): the default one allows one
            # indiserver per machine.
            [
                "indiserver",
                "-p",
                str(port),
                "-u",
                f"/tmp/indiserver-test-{port}",
                "-f",
                str(fifo),
            ],
            env={**os.environ, "HOME": str(home)},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
                break
            except OSError:
                time.sleep(0.05)
        yield port, proc, home
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


@pytest.fixture
def indi(indi_server: tuple[int, subprocess.Popen, Path]) -> Iterator[int]:
    """The port of an indiserver that runs no driver, with no driver
    config and no running-driver record: as a fresh indiserver."""
    port, proc, home = indi_server
    fifo = indi_drivers.fifo_path()
    _fifo_write(fifo, "".join(f"stop {driver}\n" for driver in TEST_DRIVERS))
    deadline = time.monotonic() + 10
    while _child_pids(proc.pid) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not _child_pids(proc.pid), "a driver did not stop"
    # The drivers save their config (the location, for example) in HOME.
    shutil.rmtree(home / ".indi", ignore_errors=True)
    (fifo.parent / indi_drivers.RUNNING_DRIVER_FILE).unlink(missing_ok=True)
    yield port


# The test clock is the system clock. The telescope simulator computes its
# sidereal time from the system clock and ignores TIME_UTC, so its pier side
# matches the hour angle that PiFinder computes only with this clock. The
# tests set the hour angles from the sidereal time of the run.
TEST_START = time.monotonic()
TEST_DT = datetime.datetime.now(datetime.timezone.utc)
# The polar alignment test moves its site in longitude, so that the local
# sidereal time at the start of the run is the one of this date at the
# given longitude. The RA of each hour angle, and with it the roll error of
# the sky simulator, then does not depend on the time of the run.
SKY_DT = datetime.datetime(2026, 11, 12, 22, 0, tzinfo=datetime.timezone.utc)


def _sky_longitude(lon: float) -> float:
    return wrap180(
        lon + local_sidereal_deg(SKY_DT, 0.0) - local_sidereal_deg(TEST_DT, 0.0)
    )


# Where the telescope is. The sky simulator computes the sky from it.
TRUE_LOCATION = Location(lat=50.85, lon=-4.35, altitude=60.0, lock=True)


def _test_now() -> datetime.datetime:
    return TEST_DT + datetime.timedelta(seconds=time.monotonic() - TEST_START)


def _shared_state(
    lat: float = TRUE_LOCATION.lat, lon: float = TRUE_LOCATION.lon
) -> Mock:
    shared_state = Mock(spec=SharedStateObj)
    shared_state.location.return_value = Location(
        lat=lat, lon=lon, altitude=60.0, lock=True
    )
    shared_state.datetime.side_effect = _test_now
    shared_state.solution.return_value = None
    return shared_state


def _wait(predicate, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def test_init_goto_sync_stop_with_simulator(indi: int) -> None:
    assert indi_drivers.find_model(indi_drivers.SIMULATOR) is not None
    mount = MountControlIndi(
        Queue(),
        Queue(),
        _shared_state(),
        None,
        SIMULATOR_SETTINGS,
        indi_port=indi,
    )
    try:
        assert mount.init_mount()
        assert mount.device == "Telescope Simulator"

        # Location (longitude 0..360 East) and time reached the driver.
        assert _wait(
            lambda: (
                mount.client.get_value(mount.device, "GEOGRAPHIC_COORD", "LONG")
                == pytest.approx(355.65, abs=1e-3)
            ),
            5,
        )
        assert mount.client.get_value(
            mount.device, "GEOGRAPHIC_COORD", "LAT"
        ) == pytest.approx(50.85, abs=1e-3)

        # Goto: Busy, then target reached.
        assert mount.move_mount_to_target(30.0, 20.0)
        assert _wait(lambda: mount.target_reached, 60)
        assert not mount.is_mount_moving()
        assert mount.current_ra == pytest.approx(30.0, abs=0.05)
        assert mount.current_dec == pytest.approx(20.0, abs=0.05)

        # Sync. The simulator confirms with a message but keeps reporting
        # its own position.
        assert mount.sync_mount(31.0, 21.0)
        assert _wait(
            lambda: any(
                "Sync is successful" in m for m in mount.client.messages(mount.device)
            ),
            5,
        )
        assert mount.client.get_value(mount.device, "ON_COORD_SET", "TRACK") is True

        # A manual step is a short goto.
        mount.target_reached = False
        dec_before = mount.current_dec
        assert mount._move_mount_manual("north", 1.0)
        assert _wait(
            lambda: (
                mount.client.get_value(mount.device, POSITION, "DEC")
                == pytest.approx(dec_before + 1.0, abs=0.1)
            ),
            30,
        )

        # Stop during a long goto.
        assert mount.move_mount_to_target(200.0, -30.0)
        assert _wait(mount.is_mount_moving, 5)
        assert mount.stop_mount()
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()


def test_unknown_model_fails_without_driver(indi: int) -> None:
    console = Queue()
    mount = MountControlIndi(
        Queue(),
        console,
        _shared_state(),
        None,
        MountSettings(enabled=True, model="No Such Mount"),
        indi_port=indi,
    )
    assert not mount.init_mount()
    assert console.get_nowait()[0] == "WARNING"


@pytest.mark.parametrize(
    "fake, kind, custom",
    [
        ({"mount_type": onstep_fake.ALTAZ}, "ALTAZ", True),
        ({"mount_type": onstep_fake.FORK}, "EQ_FORK", True),
        ({"mount_type": onstep_fake.GEM, "version": "4.24s"}, "EQ_GEM", False),
        # An old firmware has the type in its status only.
        (
            {"mount_type": onstep_fake.ALTAZ, "version": "4.24s", "gw": False},
            "ALTAZ",
            False,
        ),
    ],
)
def test_onstep_over_wifi(indi: int, fake: dict, kind: str, custom: bool) -> None:
    """The driver connects to the address that PiFinder sets. It reports the
    mount type before the end of the init, and refuses custom track rates for
    an OnStep that is not OnStepX."""
    onstep = onstep_fake.FakeOnStep(**fake)
    settings = MountSettings(
        enabled=True,
        model="LX200 OnStep",
        connection="wifi",
        address=onstep.address,
        setup=indi_drivers.ALTAZ if kind == "ALTAZ" else indi_drivers.EQUATORIAL,
    )
    mount = MountControlIndi(
        Queue(), Queue(), _shared_state(), None, settings, indi_port=indi
    )
    try:
        assert mount.init_mount()
        assert mount.mount_type() == kind
        assert mount.set_track_rates(0.001, 0.0) is custom
        assert mount._has_custom_tracking() is custom
        rates = [c for c in onstep.commands if c.startswith("SXT")]
        assert bool(rates) is custom
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()
        onstep.close()


def test_reload_switches_model_and_turns_off(indi: int) -> None:
    """reload_config applies new settings at once: off stops the driver,
    on with another model starts that driver."""
    settings = [SIMULATOR_SETTINGS]
    console: Queue = Queue()
    mount = MountControlIndi(
        Queue(),
        console,
        _shared_state(),
        None,
        settings[0],
        load_settings=lambda: settings[0],
        indi_port=indi,
    )
    running = Path(os.environ["INDI_FIFO"]).parent / indi_drivers.RUNNING_DRIVER_FILE
    try:
        assert mount.init_mount()
        assert "indi_simulator_telescope" in running.read_text()

        settings[0] = MountSettings(enabled=False, model=indi_drivers.SIMULATOR)
        mount.reload_settings()
        assert mount.state == MountControlPhases.MOUNT_UNKNOWN
        assert mount.device is None
        assert not running.exists()
        assert not mount.init_mount()

        settings[0] = SIMULATOR_SETTINGS
        mount.reload_settings()
        assert mount.state == MountControlPhases.MOUNT_INIT_TELESCOPE
        assert mount.init_mount()
        assert mount.device == "Telescope Simulator"
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()


def _simulator_mount(
    indi: int,
    rate_sign_store: Optional[RateSignStore] = None,
    shared_state=None,
) -> MountControlIndi:
    return MountControlIndi(
        Queue(),
        Queue(),
        shared_state or _shared_state(),
        None,
        SIMULATOR_SETTINGS,
        rate_sign_store=rate_sign_store,
        indi_port=indi,
    )


def test_the_mount_info_of_the_simulator_comes_from_the_cache(indi: int) -> None:
    """The details for the mount status page come from the client cache,
    with no request to the driver. The simulator has no firmware and no
    serial port, so the report has no lines for them."""
    mount = _simulator_mount(indi)
    try:
        assert mount.init_mount()
        mount.state = MountControlPhases.MOUNT_TRACKING
        mount._connected_at = time.monotonic()
        assert _wait(
            lambda: mount.client.get_value(
                mount.device or "", "TELESCOPE_TRACK_STATE", "TRACK_ON"
            )
            is True,
            5,
        )
        send = Mock(side_effect=AssertionError("no request"))
        mount.client._send = send  # type: ignore[method-assign]
        info = mount.mount_info()
        del mount.client._send
        send.assert_not_called()
        assert info.driver == "indi_simulator_telescope"
        assert info.driver_version
        assert info.tracking is True
        assert info.track_mode == "TRACK_SIDEREAL"
        assert info.firmware_name == ""
        assert info.pier_side in ("", "PIER_EAST", "PIER_WEST")
        status = MountStatus(
            "MOUNT_TRACKING", "Tracking", None, 1.0, mount.model_label, time.monotonic()
        )
        rows = [
            label
            for section in report_sections(status, info, SIMULATOR_SETTINGS)
            for label, _value in section.rows
        ]
        assert "Firmware" not in rows and "FW date" not in rows
        assert "Driver" in rows and "Mode" in rows
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()


def test_tracking_off_stays_off_after_a_goto(indi: int) -> None:
    """With the tracking setting off, the connect stops the tracking, and
    the end of a goto stops it again."""
    mount = MountControlIndi(
        Queue(),
        Queue(),
        _shared_state(),
        None,
        replace(SIMULATOR_SETTINGS, tracking=False),
        indi_port=indi,
    )

    def tracking_off() -> bool:
        return (
            mount.client.get_value(
                mount.device or "", "TELESCOPE_TRACK_STATE", "TRACK_OFF"
            )
            is True
        )

    try:
        assert mount.init_mount()
        assert _wait(tracking_off, 5)
        assert mount.move_mount_to_target(30.0, 20.0)
        mount.check_tracking()
        assert _wait(lambda: mount.target_reached, 60)
        mount.check_tracking()
        assert _wait(tracking_off, 5)
        mount.state = MountControlPhases.MOUNT_DRIFT_COMPENSATION
        assert mount.status_text() == "No tracking"
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()


def test_drift_compensation_uses_custom_tracking(indi: int) -> None:
    """INDI applies a track rate only in TRACK_CUSTOM mode; a new goto goes
    back to sidereal."""
    mount = _simulator_mount(indi)
    try:
        assert mount.init_mount()
        device = mount.device
        rate = mount.client.get_value(device, "TELESCOPE_TRACK_RATE", "TRACK_RATE_RA")
        assert mount.adjust_mount_drift_rates(0.001, 0.0)
        assert _wait(
            lambda: (
                mount.client.get_value(device, "TELESCOPE_TRACK_MODE", "TRACK_CUSTOM")
                is True
            ),
            5,
        )
        assert _wait(
            lambda: (
                mount.client.get_value(device, "TELESCOPE_TRACK_RATE", "TRACK_RATE_RA")
                == pytest.approx(rate + 3.6, abs=0.01)
            ),
            5,
        )
        assert not any(
            "must be set to Custom" in m for m in mount.client.messages(device)
        )
        assert mount.move_mount_to_target(40.0, 10.0)
        assert _wait(
            lambda: (
                mount.client.get_value(device, "TELESCOPE_TRACK_MODE", "TRACK_SIDEREAL")
                is True
            ),
            5,
        )
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()


def test_drift_correction_reverses_an_axis_rate(indi: int) -> None:
    """While tracking, the driver ignores a track rate with the opposite sign
    of the current one. A correction that reverses the Dec rate must still
    reach the driver."""
    mount = _simulator_mount(indi)
    try:
        assert mount.init_mount()
        device = mount.device
        assert _wait(
            lambda: mount.client.get_value(device, "TELESCOPE_TRACK_STATE", "TRACK_ON")
            is True,
            10,
        )
        assert mount.adjust_mount_drift_rates(0.0, 0.001)
        assert _wait(
            lambda: mount.client.get_value(
                device, "TELESCOPE_TRACK_RATE", "TRACK_RATE_DE"
            )
            == pytest.approx(-3.6, abs=0.01),
            5,
        )
        assert mount.adjust_mount_drift_rates(0.0, -0.002)
        assert _wait(
            lambda: mount.client.get_value(
                device, "TELESCOPE_TRACK_RATE", "TRACK_RATE_DE"
            )
            == pytest.approx(3.6, abs=0.01),
            5,
        )
        assert not any("Cannot reverse" in m for m in mount.client.messages(device))
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()


def test_follow_rates_reverse_the_dec_axis_and_tracking_turns_off(indi: int) -> None:
    """A follow that reverses the Dec rate must reach the driver, and a
    follow without custom rates can turn the tracking off and on."""
    mount = _simulator_mount(indi)
    try:
        assert mount.init_mount()
        device = mount.device
        assert _wait(
            lambda: mount.client.get_value(device, "TELESCOPE_TRACK_STATE", "TRACK_ON")
            is True,
            10,
        )

        def dec_rate() -> object:
            return mount.client.get_value(
                device, "TELESCOPE_TRACK_RATE", "TRACK_RATE_DE"
            )

        assert mount.set_track_rates(0.0, 0.001)
        first = 3.6 * mount.rate_signs.dec.sign
        assert _wait(lambda: dec_rate() == pytest.approx(first, abs=0.01), 5)
        assert mount.set_track_rates(0.0, -0.001)
        assert _wait(lambda: dec_rate() == pytest.approx(-first, abs=0.01), 5)
        assert not any("Cannot reverse" in m for m in mount.client.messages(device))

        assert mount.set_tracking(False)
        assert _wait(
            lambda: mount.client.get_value(device, "TELESCOPE_TRACK_STATE", "TRACK_OFF")
            is True,
            5,
        )
        assert mount.set_tracking(True)
        assert _wait(
            lambda: mount.client.get_value(device, "TELESCOPE_TRACK_STATE", "TRACK_ON")
            is True,
            5,
        )
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()


def test_drift_rates_start_from_sidereal_after_a_goto(indi: int) -> None:
    """The custom rates of a drift compensation cancel the drift at one
    target. After a goto, the first correction starts from the sidereal
    rate, not from the rates of the old target."""
    mount = _simulator_mount(indi)
    try:
        assert mount.init_mount()
        device = mount.device

        def rates() -> tuple:
            return (
                mount.client.get_value(device, "TELESCOPE_TRACK_RATE", "TRACK_RATE_RA"),
                mount.client.get_value(device, "TELESCOPE_TRACK_RATE", "TRACK_RATE_DE"),
            )

        sidereal = mountcontrol_indi.SIDEREAL_DEG_PER_S * 3600.0
        assert mount.adjust_mount_drift_rates(0.001, 0.001)
        assert _wait(
            lambda: rates() == pytest.approx((sidereal + 3.6, -3.6), abs=0.01), 5
        )
        # The mount starts at the pole. The drift rate moves it a little
        # before the first position report, more so with a fast clock.
        assert _wait(lambda: mount.current_dec == pytest.approx(90.0, abs=0.1), 10)
        assert mount.move_mount_to_target(mount.current_ra, 80.0)
        assert _wait(lambda: mount.target_reached, 60)
        assert mount.adjust_mount_drift_rates(0.0002, 0.0)
        assert _wait(
            lambda: rates() == pytest.approx((sidereal + 0.72, 0.0), abs=0.01), 5
        ), rates()
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()


def test_the_mount_takes_a_zero_point_sync(indi: int) -> None:
    mount = _simulator_mount(indi)
    try:
        assert mount.init_mount()
        assert mount.move_mount_to_target(30.0, 20.0)
        assert _wait(lambda: mount.target_reached, 60)
        assert mount.sync_zero_points(50.0, 24.0)
        time.sleep(2.0)
        assert mount.current_ra == pytest.approx(50.0, abs=0.1)
        assert mount.current_dec == pytest.approx(24.0, abs=0.1)
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()


def test_the_setup_selects_the_skywatcher_driver(indi: int) -> None:
    """The label Wave 150i names the equatorial driver of INDI."""
    fake = FakeSkyWatcher()
    settings = MountSettings(
        enabled=True,
        model="Wave 150i",
        connection="wifi",
        address=fake.address,
        min_alt=MIN_ALT_OFF,
        setup=indi_drivers.ALTAZ,
    )
    mount = MountControlIndi(
        Queue(), Queue(), _shared_state(), None, settings, indi_port=indi
    )
    try:
        assert mount.init_mount()
        driver = mount.client.get_value(
            mount.device or "", "DRIVER_INFO", "DRIVER_EXEC"
        )
        assert driver == "indi_skywatcherAltAzMount"
        assert mount.mount_type() == "ALTAZ"
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()


@pytest.fixture
def skywatcher(indi: int) -> Iterator[tuple[MountControlIndi, FakeSkyWatcher]]:
    """A SkyWatcher alt-az mount with the PiFinder point model, connected."""
    fake = FakeSkyWatcher()
    settings = MountSettings(
        enabled=True,
        model="AZ-GTi Alt-Az WiFi",
        connection="wifi",
        address=fake.address,
        min_alt=MIN_ALT_OFF,
        pointing_model=MODEL_PIFINDER,
        setup=indi_drivers.ALTAZ,
    )
    mount = MountControlIndi(
        Queue(), Queue(), _shared_state(), None, settings, indi_port=indi
    )
    try:
        assert mount.init_mount()
        assert _wait(lambda: mount.current_ra is not None, 10)
        yield mount, fake
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()
        fake.close()


def _mount_altaz(mount: MountControlIndi) -> tuple[float, float]:
    """The azimuth and the altitude that the driver reports."""
    frame = mount._mount_frame()
    assert frame is not None
    az, alt = frame.from_radec(mount.current_ra, mount.current_dec)
    return wrap180(az), alt


def _goto_altaz(mount: MountControlIndi, az: float, alt: float) -> None:
    frame = mount._mount_frame()
    assert frame is not None
    mount.target_reached = False
    assert mount.move_mount_to_target(*frame.to_radec(az, alt))
    assert _wait(lambda: mount.target_reached, 60)


def test_the_mount_status_gives_the_position_during_a_goto(skywatcher) -> None:
    """The mount dead-reckoning follows a long goto of the real driver from the
    first position to the last."""
    mount, _fake = skywatcher
    mount.state = MountControlPhases.MOUNT_TRACKING
    _goto_altaz(mount, 100.0, 30.0)
    assert _wait(lambda: not mount.slew_active(), 10)
    reckoning = MountDeadReckoning()

    def read() -> bool:
        status = mount.mount_status()
        assert status.altaz
        site = Site(_test_now(), TRUE_LOCATION.lat, TRUE_LOCATION.lon)
        return reckoning.report(status, site, time.monotonic())

    def axis() -> RaDecRoll:
        ra, dec = calc_utils.jnow_to_j2000(
            mount.current_ra, mount.current_dec, _test_now()
        )
        return RaDecRoll(ra, dec, 0.0, deg=True)

    def off_deg() -> float:
        predicted = reckoning.predict()
        assert predicted is not None
        ra, dec = predicted[1].get(deg=True)[:2]
        here = axis().get(deg=True)
        return angular_distance(ra, dec, here[0], here[1])

    assert _wait(read, 5)
    reckoning.rest(axis(), axis())
    frame = mount._mount_frame()
    assert frame is not None
    mount.target_reached = False
    assert mount.move_mount_to_target(*frame.to_radec(170.0, 60.0))
    in_use = 0
    deadline = time.monotonic() + 60
    while not mount.target_reached and time.monotonic() < deadline:
        if read() and reckoning.in_use(time.monotonic()):
            in_use += 1
        time.sleep(0.05)
    assert mount.target_reached
    assert in_use >= 3
    assert _wait(lambda: not mount.slew_active(), 10)
    _wait(read, 3)
    assert off_deg() < 0.1


def test_old_sync_points_of_the_skywatcher_driver_are_deleted(skywatcher) -> None:
    """The driver calculates its position with the sync points. Without them it
    reports the angles of its motors again, and the telescope does not move."""
    mount, fake = skywatcher
    for az, alt in ((20.0, 30.0), (60.0, 50.0), (110.0, 35.0)):
        _goto_altaz(mount, az, alt)
        frame = mount._mount_frame()
        assert mount.sync_mount(*frame.to_radec(az + 12.0, alt + 6.0))
    assert _wait(lambda: mount._alignment_points() == 3, 10)
    time.sleep(3.0)
    motors = fake.position()
    assert abs(_mount_altaz(mount)[1] - motors[1]) > 2.0

    assert mount.clear_sync_points() == 3
    assert mount._alignment_points() == 0
    assert _mount_altaz(mount) == pytest.approx(motors, abs=0.3)
    assert _wait(lambda: mount._switch_on("TELESCOPE_TRACK_STATE", "TRACK_ON"), 10)
    time.sleep(5.0)
    assert fake.position() == pytest.approx(motors, abs=0.3)
    assert mount.clear_sync_points() == 0


def test_the_first_position_of_a_skywatcher_is_from_its_motors(skywatcher) -> None:
    """The driver defines its position as 0/0 before it reads the mount. It
    then calculates the position with the location that it has."""
    mount, _fake = skywatcher
    assert _mount_altaz(mount) == pytest.approx((0.0, 0.0), abs=0.1)


def _numbers(mount: MountControlIndi, name: str) -> dict:
    return mount.client.get_property(mount.device, name).elements


def _tracks(mount: MountControlIndi) -> bool:
    return _wait(lambda: mount._switch_on("TELESCOPE_TRACK_STATE", "TRACK_ON"), 10)


def _sky(
    mount: MountControlIndi, fake: FakeSkyWatcher, turn: float, lift: float
) -> tuple[float, float]:
    """Where the telescope points, with this azimuth and altitude at power on."""
    frame = mount._mount_frame()
    assert frame is not None
    az, alt = fake.position()
    return frame.to_radec(az + turn, alt + lift)


def test_a_zero_point_sync_of_a_skywatcher_is_correct_in_the_full_sky(
    skywatcher, indi_server
) -> None:
    """The telescope has any azimuth and altitude at power on. The sync gives
    the driver the correct ones, so each goto and the track rate are correct."""
    mount, fake = skywatcher
    _port, _proc, home = indi_server
    _goto_altaz(mount, 20.0, 0.0)
    assert mount.sync_corrects_altitude()
    park_position = _numbers(mount, "TELESCOPE_PARK_POSITION")
    # The second sync corrects a later change of the zero points.
    for turn, lift, places in (
        (30.0, 40.0, ((120.0, 40.0), (60.0, 65.0))),
        (-12.0, 47.0, ((20.0, 30.0),)),
    ):
        motors = fake.position()
        true = _sky(mount, fake, turn, lift)
        assert mount.sync_zero_points(*true)
        assert (mount.current_ra, mount.current_dec) == pytest.approx(true, abs=0.2)
        assert not mount.mount_parked()
        assert _tracks(mount)
        # The motors move only for the tracking.
        assert fake.position() == pytest.approx(motors, abs=0.2)
        # The park position of the user stays, also in the file of the driver.
        assert _numbers(mount, "TELESCOPE_PARK_POSITION") == park_position
        park_file = (home / ".indi" / "ParkData.xml").read_text()
        assert park_file.count("8388608.0") == 2
        assert "false" in park_file
        for az, alt in places:
            frame = mount._mount_frame()
            assert frame is not None
            target = frame.to_radec(az, alt)
            _goto_altaz(mount, az, alt)
            # The mount takes the short way.
            assert abs(fake.position()[0] - motors[0]) < 180.0
            motors = fake.position()
            assert angular_distance(*_sky(mount, fake, turn, lift), *target) < 0.1
            time.sleep(10.0)
            assert angular_distance(*_sky(mount, fake, turn, lift), *target) < 0.1


@pytest.mark.parametrize("lift", [90.04, 90.8])
def test_the_altitude_of_a_skywatcher_can_be_90_degrees_off(skywatcher, lift) -> None:
    """The SynScan app sets the zero of the altitude 90 degrees from the one of
    the driver. The track rate is correct after the sync."""
    mount, fake = skywatcher
    _goto_altaz(mount, 20.0, -35.0)
    true = _sky(mount, fake, 40.0, lift)
    assert mount.sync_zero_points(*true)
    assert _tracks(mount)
    assert (mount.current_ra, mount.current_dec) == pytest.approx(true, abs=0.3)
    frame = mount._mount_frame()
    assert frame is not None
    target = frame.to_radec(100.0, 40.0)
    _goto_altaz(mount, 100.0, 40.0)
    assert angular_distance(*_sky(mount, fake, 40.0, lift), *target) < 1.5
    time.sleep(6.0)
    before = _sky(mount, fake, 40.0, lift)
    time.sleep(10.0)
    # The uncorrected mount drifts 0.03 degrees in this time.
    assert angular_distance(*before, *_sky(mount, fake, 40.0, lift)) < 0.01


def test_an_altitude_that_the_driver_cannot_take_is_refused(skywatcher) -> None:
    mount, fake = skywatcher
    _goto_altaz(mount, 20.0, -50.0)
    assert not mount.sync_zero_points(*_sky(mount, fake, 40.0, 95.0))
    assert not mount.mount_parked()


def _build_visit(mount, fake, az, alt) -> tuple:
    """One point of a model build. Return its solve and the driven gotos."""
    gotos = []
    send = mount.move_mount_to_target

    def record(ra, dec):
        gotos.append((ra, dec))
        return send(ra, dec)

    mount.move_mount_to_target = record
    mount.refine_solve_timeout_s = 8.0
    mount.latest_solve = lambda: (
        *_sky(mount, fake, 0.0, 0.0),
        time.monotonic() - 0.1,
    )
    mount.state = MountControlPhases.MOUNT_MODEL_BUILD
    visit = mount._build_visit(az, alt)
    while True:
        try:
            next(visit)
        except StopIteration as end:
            return end.value, gotos
        mount.note_motion()
        mount.check_slew_end()
        time.sleep(0.05)


def test_a_build_goes_the_other_way_around_a_blocked_azimuth(skywatcher) -> None:
    mount, fake = skywatcher
    _goto_altaz(mount, 60.0, 40.0)
    fake.block("1", 90.0)
    solve, gotos = _build_visit(mount, fake, 150.0, 50.0)
    frame = mount._mount_frame()
    assert frame is not None
    assert len(gotos) == 3
    assert solve is not None
    assert angular_distance(*solve, *frame.to_radec(150.0, 50.0)) < 0.5
    # It turned back: 210 degrees to the other side.
    assert fake.position()[0] == pytest.approx(-210.0, abs=0.5)


def test_a_build_does_not_wait_for_a_mount_that_stands_still(skywatcher) -> None:
    """The mount stands still away from the target and reports that it moves."""
    mount, fake = skywatcher
    _goto_altaz(mount, 60.0, 40.0)
    fake.block("1", 98.0, stuck=True)
    start = time.monotonic()
    solve, gotos = _build_visit(mount, fake, 100.0, 40.0)
    assert solve is None
    assert len(gotos) == 1
    assert time.monotonic() - start < 40.0


def test_a_skywatcher_tracks_the_sky_after_the_sync(skywatcher) -> None:
    mount, fake = skywatcher
    _goto_altaz(mount, -120.0, 10.0)
    assert mount.sync_zero_points(*_sky(mount, fake, 25.0, 40.0))
    assert _tracks(mount)
    time.sleep(6.0)
    before = _sky(mount, fake, 25.0, 40.0)
    time.sleep(20.0)
    # Without the correct altitude this is about 0.04 degrees.
    assert angular_distance(*before, *_sky(mount, fake, 25.0, 40.0)) < 0.012


def _hold(mount: MountControlIndi, north: float, rate: float) -> None:
    """Hold the arrow to the north or to the south."""
    for _step in mount._process_command(
        {"type": "motion_start", "north": north, "east": 0.0, "rate": rate}
    ):
        pass
    assert mount._motion_started is not None


@pytest.mark.parametrize("az, alt", [(215.0, 35.0), (100.0, 50.0)])
def test_a_held_arrow_of_a_skywatcher_goes_close_to_its_direction(
    skywatcher, az, alt
) -> None:
    """The driver starts each motor with its own rate."""
    mount, fake = skywatcher
    mount.state = MountControlPhases.MOUNT_TRACKING
    mount.motion_signs.alt.set(1.0)
    mount.motion_signs.az.set(1.0)
    _goto_altaz(mount, az, alt)
    assert _tracks(mount)
    slower = 0
    for north, east in ((1.0, 0.0), (0.0, 1.0), (-0.9, -0.44)):
        frame = mount._mount_frame()
        assert frame is not None
        end = mount.step_target(north, east, 0.02)
        assert end is not None
        want_alt, want_az = axis_offset(
            frame, (mount.current_ra, mount.current_dec), end
        )
        for _step in mount._process_command(
            {"type": "motion_start", "north": north, "east": east, "rate": 6 / 9}
        ):
            pass
        assert mount._axis_motion is not None
        slower += abs(mount._axis_motion.alt) != abs(mount._axis_motion.az)
        # Both motors turn after this time.
        time.sleep(1.5)
        before = fake.position()
        time.sleep(3.0)
        after = fake.position()
        for _step in mount._process_command({"type": "motion_stop"}):
            pass
        cos_alt = math.cos(math.radians(before[1]))
        moved_alt = after[1] - before[1]
        moved_az = wrap180(after[0] - before[0]) * cos_alt
        error = wrap180(
            math.degrees(
                math.atan2(moved_az, moved_alt) - math.atan2(want_az, want_alt)
            )
        )
        print(f"N {north} E {east}: {error:+.1f}° off")
        assert abs(error) < 12.0
        assert _wait(lambda: mount.mount_tracks(), 10)
        time.sleep(2.0)
    assert slower


def _check_limits(mount: MountControlIndi) -> None:
    """What the main loop does for the altitude limits in each pass."""
    mount.check_motion_direction()
    mount.check_altitude_ahead()
    mount.check_report_period()


def _report_period(mount: MountControlIndi) -> float:
    return _numbers(mount, "POLLING_PERIOD")["PERIOD_MS"]


def _reports(mount: MountControlIndi, seconds: float) -> int:
    """The number of position reports in this time."""
    before = mount._updates(POSITION)
    time.sleep(seconds)
    return mount._updates(POSITION) - before


def test_a_skywatcher_stops_at_the_altitude_limits(skywatcher) -> None:
    """The driver has no altitude limit. The mount stops in a move up, and also
    when it tracks an object that rises."""
    mount, fake = skywatcher
    mount.state = MountControlPhases.MOUNT_TRACKING

    def stop_at_the_limit(timeout: float) -> float:
        """The altitude of the mount after its stop at the limit."""

        def stopped() -> bool:
            _check_limits(mount)
            return bool(mount._pending) or (held and mount._motion_started is None)

        held = mount._motion_started is not None
        assert _wait(stopped, timeout)
        if not held:
            for _step in mount._process_command(mount._take_urgent()):
                time.sleep(0.05)
        assert _wait(lambda: mount.mount_tracks() == held, 10)
        time.sleep(3.0)
        at_rest = fake.position()
        time.sleep(5.0)
        assert fake.position() == pytest.approx(at_rest, abs=0.05)
        assert mount.mount_tracks() == held
        return at_rest[1]

    # An object in the east rises.
    _goto_altaz(mount, 90.0, 50.0)
    assert _tracks(mount)
    mount.settings = replace(mount.settings, max_alt=50)
    assert stop_at_the_limit(90) < 50.5

    # A held arrow stops before the limit. In the south, north goes up.
    mount.settings = replace(mount.settings, min_alt=20)
    for start, north, rate in (
        (35.0, 1.0, 1.0),
        (48.0, 1.0, 1.0),
        (49.0, 1.0, 0.6),
        (35.0, -1.0, 1.0),
        (21.5, -1.0, 1.0),
    ):
        _goto_altaz(mount, 180.0, start)
        assert _tracks(mount)
        _hold(mount, north, rate)
        altitude = stop_at_the_limit(60)
        print(f"from {start}, north {north}, rate {rate}: stopped at {altitude:.2f}°")
        room = 50.0 - altitude if north > 0 else altitude - 20.0
        assert 0.0 < room < 0.4
        _check_limits(mount)
        assert _wait(lambda: _report_period(mount) == 1000.0, 5)


@pytest.fixture
def near_limit(skywatcher) -> tuple[MountControlIndi, FakeSkyWatcher]:
    """A held arrow of a SkyWatcher mount near the maximum altitude: the
    driver reports the position more often."""
    mount, fake = skywatcher
    mount.state = MountControlPhases.MOUNT_TRACKING
    mount.settings = replace(mount.settings, max_alt=70)
    _goto_altaz(mount, 180.0, 40.0)
    assert _tracks(mount)
    assert _report_period(mount) == 1000.0
    assert _reports(mount, 4.0) <= 5
    _hold(mount, 1.0, 1.0)

    def reports_faster() -> bool:
        _check_limits(mount)
        return _report_period(mount) == FAST_PERIOD_MS

    assert _wait(reports_faster, 30)
    assert mount._motion_started is not None
    return mount, fake


def _second_start(mount: MountControlIndi, indi: int) -> MountControlIndi:
    """A new PiFinder at the same indiserver."""
    return MountControlIndi(
        Queue(), Queue(), _shared_state(), None, mount.settings, indi_port=indi
    )


def test_a_skywatcher_reports_at_the_normal_rate_after_the_release(near_limit) -> None:
    mount, _fake = near_limit
    end = time.monotonic() + 1.5
    while time.monotonic() < end:
        _check_limits(mount)
        time.sleep(0.05)
    assert _reports(mount, 1.0) >= 3
    for _step in mount._process_command({"type": "motion_stop"}):
        pass
    _check_limits(mount)
    assert _wait(lambda: _report_period(mount) == 1000.0, 5)
    time.sleep(1.0)
    assert _reports(mount, 4.0) <= 5


def test_a_crash_near_the_limit_does_not_leave_the_fast_reports(
    near_limit, indi
) -> None:
    """A crash closes only the connection to indiserver. The driver goes on
    with the fast period and with the move, until PiFinder starts again."""
    crashed, fake = near_limit
    crashed.client.disconnect()
    mount = _second_start(crashed, indi)
    try:
        # The driver still has the fast period.
        assert mount.client.connect()
        mount.device = crashed.device
        assert _wait(lambda: mount._has("POLLING_PERIOD"), 5)
        assert _report_period(mount) == FAST_PERIOD_MS

        assert mount.init_mount()
        assert _wait(lambda: _report_period(mount) == 1000.0, 5)
        time.sleep(2.0)
        assert _reports(mount, 4.0) <= 5
        at_rest = fake.position()
        time.sleep(2.0)
        assert fake.position() == pytest.approx(at_rest, abs=0.05)
    finally:
        mount.disconnect_mount()


def test_a_fast_period_in_the_driver_config_does_not_stay(
    near_limit, indi, indi_server
) -> None:
    """INDI can write the period to the config file of the driver. The driver
    then starts with it."""
    crashed, _fake = near_limit
    _port, _proc, home = indi_server
    assert crashed._set_switch("CONFIG_PROCESS", "CONFIG_SAVE")

    def saved() -> bool:
        files = (home / ".indi").glob("*_config.xml")
        return any("\n      251\n" in file.read_text() for file in files)

    assert _wait(saved, 5), [f.read_text() for f in (home / ".indi").iterdir()]
    crashed.client.disconnect()
    indi_drivers.stop_driver()
    mount = _second_start(crashed, indi)
    periods = []
    set_number = mount.client.set_number

    def record(device, name, values):
        if name == "POLLING_PERIOD":
            periods.append((_report_period(mount), values["PERIOD_MS"]))
        return set_number(device, name, values)

    mount.client.set_number = record
    try:
        assert mount.init_mount()
        assert _wait(lambda: _report_period(mount) == 1000.0, 5)
        # The driver started with the fast period.
        assert periods == [(FAST_PERIOD_MS, 1000.0)]
        time.sleep(2.0)
        assert _reports(mount, 4.0) <= 5
    finally:
        mount.disconnect_mount()


def test_a_refused_park_leaves_the_skywatcher_as_it_was(skywatcher) -> None:
    mount, _fake = skywatcher
    _goto_altaz(mount, 20.0, 40.0)
    before = _mount_altaz(mount)
    set_switch = mount.client.set_switch

    def no_park(device, name, element, on=True):
        return element != "PARK" and set_switch(device, name, element, on)

    mount.client.set_switch = no_park
    frame = mount._mount_frame()
    assert not mount.sync_zero_points(*frame.to_radec(50.0, 60.0))
    assert not mount.mount_parked()
    assert _tracks(mount)
    assert _mount_altaz(mount) == pytest.approx(before, abs=0.2)


def test_the_skywatcher_driver_gets_its_own_calculation_back(skywatcher) -> None:
    mount, fake = skywatcher
    before = {
        name
        for name, on in mount.client.get_property(
            mount.device, "ALIGNMENT_SUBSYSTEM_MATH_PLUGINS"
        ).elements.items()
        if on
    }
    _goto_altaz(mount, 20.0, 40.0)
    frame = mount._mount_frame()
    assert mount._use_built_in_math()
    assert mount.sync_mount(*frame.to_radec(50.0, 40.0))
    assert _wait(lambda: mount._alignment_points() == 1, 10)
    assert mount._switch_on("ALIGNMENT_SUBSYSTEM_MATH_PLUGINS", "INBUILT_MATH_PLUGIN")
    mount._restore_driver_math()
    assert mount._alignment_points() == 0
    assert mount._switch_on("ALIGNMENT_SUBSYSTEM_MATH_PLUGINS", *before)
    assert _mount_altaz(mount) == pytest.approx(fake.position(), abs=0.3)


def test_sync_reply_does_not_end_the_next_goto(indi: int) -> None:
    """The driver confirms a sync with state Ok. When that reply comes after
    the next goto was sent, the goto must still run to its end."""
    mount = _simulator_mount(indi)
    try:
        assert mount.init_mount()
        assert mount.move_mount_to_target(30.0, 20.0)
        assert _wait(lambda: mount.target_reached, 60)
        mount.target_reached = False
        assert mount.sync_mount(30.5, 20.5)
        # A slew of about 15°: it runs for some seconds.
        assert mount.move_mount_to_target(45.0, 10.0)
        time.sleep(1.0)
        assert not mount.target_reached
        assert mount.is_mount_moving()
        assert _wait(lambda: mount.target_reached, 90)
        assert mount.current_dec == pytest.approx(10.0, abs=0.1)
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()


def test_stale_running_driver_record_is_restarted(indi: int, monkeypatch) -> None:
    """A record that names the driver while indiserver does not run it must
    not stop the init."""
    # The init waits this long for the device before it restarts the driver.
    monkeypatch.setattr(mountcontrol_indi, "DEVICE_TIMEOUT_S", 2.0)
    running = Path(os.environ["INDI_FIFO"]).parent / indi_drivers.RUNNING_DRIVER_FILE
    model = indi_drivers.find_model(indi_drivers.SIMULATOR)
    assert model is not None
    running.write_text(f"{model.driver}\t{model.device_name}\n")
    mount = _simulator_mount(indi)
    try:
        assert mount.init_mount()
        assert mount.device == "Telescope Simulator"
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()


def test_status_follows_a_goto(indi: int) -> None:
    """The mount process status shows the slew with a shrinking distance."""
    shared_state = _shared_state()
    mount = MountControlIndi(
        Queue(),
        Queue(),
        shared_state,
        None,
        SIMULATOR_SETTINGS,
        indi_port=indi,
    )
    try:
        assert mount.init_mount()
        mount.state = MountControlPhases.MOUNT_TRACKING
        for _step in mount._process_command(
            {"type": "goto_target", "ra": 60.0, "dec": 10.0}
        ):
            pass
        distances = []
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and not mount.target_reached:
            status = mount.mount_status()
            assert status.model == indi_drivers.SIMULATOR
            if status.distance_deg is not None:
                distances.append(status.distance_deg)
            time.sleep(0.5)
        assert mount.target_reached
        assert len(distances) >= 2
        assert distances[-1] < distances[0]
        assert mount.mount_status().text == "Slewing"
        mount.publish_status()
        assert shared_state.set_mount_status.called
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()


POINTING_ERROR = (1.5, -0.8)
# Three hours before the meridian at each time of the day. At the meridian the
# simulator can turn the mount to its other side during a refine round. It then
# reports the old position for a moment, which looks like one more sync.
CLOSED_LOOP_TARGET = (
    (local_sidereal_deg(TEST_DT, TRUE_LOCATION.lon) + 45.0) % 360.0,
    25.0,
)


def _closed_loop_goto(
    indi: int,
    shared_state: Mock,
    mounts: list,
    each_step: Optional[Callable[[MountControlIndi], None]] = None,
    on_sync: Optional[Callable[[], None]] = None,
    settings: MountSettings = SIMULATOR_SETTINGS,
) -> tuple[MountControlIndi, SkySimulator]:
    """Run the mount process with the mount of ``settings`` and the sky simulator
    (pointing error POINTING_ERROR, telescope at TRUE_LOCATION). Goto
    CLOSED_LOOP_TARGET and wait for drift compensation. ``each_step`` runs
    in each step of the wait, ``on_sync`` after each sync of the mount. The
    mount and its thread go into ``mounts`` for _stop_closed_loop."""
    latest: list = []

    def solution():
        if not latest:
            return None
        solve = latest[-1]
        axis = PointingAxis(solve=solve.aligned, estimate=solve.aligned)
        return PointingEstimate(
            pointing=PointingMatrix(camera=axis, aligned=axis),
            last_solve_success=solve.last_solve_success,
        )

    shared_state.solution.side_effect = solution
    mount = MountControlIndi(
        Queue(),
        Queue(),
        shared_state,
        None,
        settings,
        indi_port=indi,
    )
    if on_sync is not None:
        sync = mount.sync_mount

        def sync_and_notify(ra: float, dec: float) -> bool:
            result = sync(ra, dec)
            on_sync()
            return result

        mount.sync_mount = sync_and_notify  # type: ignore[method-assign]
    sim = SkySimulator(
        SkySimSettings(
            rate_hz=2.0,
            offset_ra_deg=POINTING_ERROR[0],
            offset_dec_deg=POINTING_ERROR[1],
            noise_arcsec=5,
            seed=3,
            indi_port=indi,
        ),
        shared_state.datetime,
        location=lambda: TRUE_LOCATION,
    )
    # The simulator listens before the driver starts, as in the app, so it
    # sees the driver's startup positions too.
    sim.next_message()
    runner = threading.Thread(target=mount.run, daemon=True)
    runner.start()
    mounts.append((mount, runner))
    assert _wait(lambda: mount.state == MountControlPhases.MOUNT_TRACKING, 30)
    for _step in range(10):
        sim.next_message()
        time.sleep(0.1)
    mount.mount_queue.put(
        {
            "type": "goto_target",
            "ra": CLOSED_LOOP_TARGET[0],
            "dec": CLOSED_LOOP_TARGET[1],
        }
    )
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        if each_step is not None:
            each_step(mount)
        message = sim.next_message()
        if isinstance(message, SuccessfulSolve):
            latest.append(message)
        if mount.state == MountControlPhases.MOUNT_DRIFT_COMPENSATION:
            break
        time.sleep(0.05)
    return mount, sim


def _stop_closed_loop(mounts: list) -> None:
    for mount, runner in mounts:
        mount.mount_queue.put({"type": "exit"})
        runner.join(timeout=10)
        mount.disconnect_mount()
    indi_drivers.stop_driver()


def test_goto_that_stops_beside_its_target_is_corrected(indi, monkeypatch):
    """LX200 Basic reports Busy until the mount is within 3 arcmin of the
    target. The mount stops 3.6 arcmin beside it: the plate solve and the
    second goto still follow."""
    fake = FakeLx200(stop_error_deg=0.06)
    settings = MountSettings(
        enabled=True,
        model="LX200 Basic",
        connection="wifi",
        address=fake.address,
        setup=indi_drivers.EQUATORIAL,
        min_alt=MIN_ALT_OFF,
    )
    # The simulator blurs each frame while the driver reports Busy. A camera
    # has no blur when the mount stands still.
    position = MountSource.position

    def position_and_blur(source, elapsed, dt):
        reported = position(source, elapsed, dt)
        return reported and (*reported[:2], fake.moving())

    monkeypatch.setattr(MountSource, "position", position_and_blur)
    mounts: list = []
    started = time.monotonic()

    def limit(_mount: MountControlIndi) -> None:
        assert time.monotonic() - started < 45, "the slew did not end"

    try:
        mount, _sim = _closed_loop_goto(
            indi, _shared_state(), mounts, each_step=limit, settings=settings
        )
        assert mount.state == MountControlPhases.MOUNT_DRIFT_COMPENSATION
        assert fake.gotos >= 2
        solve = mount.latest_solve()
        assert solve is not None
        assert angular_distance(*solve[:2], *CLOSED_LOOP_TARGET) < 0.05
    finally:
        _stop_closed_loop(mounts)
        fake.close()


@pytest.mark.parametrize("on_the_nexus", [False, True])
def test_the_driver_connects_after_the_nexus_alignment(indi, on_the_nexus):
    """PiFinder does not connect a Nexus that is not aligned. Two syncs align
    it, and then the real LX200 Basic driver connects to it."""
    fake = FakeNexus()
    settings = MountSettings(
        enabled=True,
        model=indi_drivers.NEXUS,
        connection="wifi",
        address=fake.address,
        setup=indi_drivers.ALTAZ,
        min_alt=MIN_ALT_OFF,
    )
    shared_state = _shared_state()
    mount = MountControlIndi(
        Queue(), Queue(), shared_state, None, settings, indi_port=indi
    )
    # The telescope stands still at (azimuth, altitude).
    place = [10.0, 45.0]

    def altaz(ra: float, dec: float, alt_only: bool = False):
        return dec, ra

    mount.latest_solve = lambda: (*place, time.monotonic())  # type: ignore
    mount.altaz_deg = altaz  # type: ignore[method-assign]
    runner = threading.Thread(target=mount.run, daemon=True)
    runner.start()
    try:
        assert _wait(lambda: mount._last_error == "Align the Nexus", 60)
        assert _wait(lambda: mount.state == MountControlPhases.MOUNT_UNKNOWN, 10)
        assert fake.syncs == []
        if on_the_nexus:
            # The user aligns it with its own menu.
            fake.syncs.extend([(0.0, 0.0), (90.0, 0.0)])
        else:
            mount.mount_queue.put({"type": "align_nexus"})
            assert _wait(lambda: len(fake.syncs) == 1, 30)
            place[0] = 100.0
        assert _wait(lambda: mount.state == MountControlPhases.MOUNT_TRACKING, 60)
        if not on_the_nexus:
            status = mount.nexus_align_status()
            assert status is not None and (status.state, status.place) == ("done", 2)
        assert mount.mount_connected()
    finally:
        _stop_closed_loop([(mount, runner)])
        fake.close()


def _assert_on_target_in_the_true_frame(
    mount: MountControlIndi, sim: SkySimulator
) -> None:
    """The goto ended on target, the mount has the true location, and the
    syncs removed only the pointing error: no sync kept a location error."""
    target = CLOSED_LOOP_TARGET
    assert mount.state == MountControlPhases.MOUNT_DRIFT_COMPENSATION
    assert 1 <= mount._refine_count <= 3
    solve = mount.latest_solve()
    assert solve is not None
    assert abs((solve[0] - target[0] + 180) % 360 - 180) <= 0.01
    assert abs(solve[1] - target[1]) <= 0.01
    assert mount.client.get_value(
        mount.device or "", "GEOGRAPHIC_COORD", "LONG"
    ) == pytest.approx(TRUE_LOCATION.lon % 360.0, abs=1e-3)
    # The mount reports the target where the telescope points at it.
    assert mount.current_ra is not None and mount.current_dec is not None
    assert abs((mount.current_ra - target[0] + 180) % 360 - 180) <= 0.02
    assert abs(mount.current_dec - target[1]) <= 0.02
    assert sim.source.sync_jumps
    assert (sim.source.sync_ra, sim.source.sync_dec) == pytest.approx(
        POINTING_ERROR, abs=0.02
    ), sim.source.sync_jumps


def test_closed_loop_goto_refines_onto_the_target(indi: int) -> None:
    """The full loop: the mount process, the INDI simulator and the sky
    simulator with a 1.5° pointing error. A goto must end "On target" (within
    0.01°) after at most three refine rounds. The mount has the location
    before the goto, so the syncs hold only the pointing error."""
    shared_state = _shared_state()
    mounts: list = []
    try:
        mount, sim = _closed_loop_goto(indi, shared_state, mounts)
        _assert_on_target_in_the_true_frame(mount, sim)
        # The sky turns 0.004°/s between the solve and the sync. With the
        # fast clock of the INDI tests on a busy runner, that is up to 0.07°.
        # A location error (1.35° in the tests below) is much larger. The
        # simulator starts at the pole, where a sync can change only the Dec.
        for ra_jump, _dec_jump in sim.source.sync_jumps:
            assert min(abs(ra_jump), abs(ra_jump - POINTING_ERROR[0])) < 0.1
    finally:
        _stop_closed_loop(mounts)


def _servocat_settings(fake: FakeServoCat) -> MountSettings:
    return MountSettings(
        enabled=True,
        model="ServoCat",
        connection="wifi" if fake.address else "usb",
        address=fake.address,
        port=fake.port,
        setup=indi_drivers.ALTAZ,
        min_alt=MIN_ALT_OFF,
    )


@pytest.fixture(params=["usb", "wifi"])
def servocat(indi: int, request) -> Iterator[tuple[MountControlIndi, FakeServoCat]]:
    fake = FakeServoCat(tcp=request.param == "wifi")
    mount = MountControlIndi(
        Queue(),
        Queue(),
        _shared_state(),
        None,
        _servocat_settings(fake),
        indi_port=indi,
    )
    try:
        assert mount.init_mount(10.0, 10.0)
        assert _wait(lambda: mount.current_ra is not None, 10)
        yield mount, fake
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()
        fake.close()


def _servocat_sent(fake: FakeServoCat, start: bytes) -> bool:
    return _wait(lambda: any(c.startswith(start) for c in fake.commands), 5)


def test_servocat_goto_and_stop(servocat) -> None:
    """A goto goes to the ServoCat in J2000, and its position comes back in
    JNow. A bad checksum in a reply does not disturb the goto. The driver has
    no sync, so PiFinder uses its pointing offset."""
    mount, fake = servocat
    assert not mount.sync_enabled()
    assert mount.mount_type() == "ALTAZ"

    target = calc_utils.j2000_to_jnow(100.0, -5.0, _test_now())
    fake.bad_replies = 1
    assert mount.move_mount_to_target(*target)
    assert _wait(mount.is_mount_moving, 5)
    assert _wait(lambda: mount.target_reached, 30)
    # The driver also corrects the aberration of the light, about 0.006°.
    assert (fake.ra, fake.dec) == pytest.approx((100.0, -5.0), abs=0.01)
    assert (mount.current_ra, mount.current_dec) == pytest.approx(target, abs=0.01)
    assert _tracks(mount)

    assert mount.move_mount_to_target(280.0, 60.0)
    assert _wait(lambda: fake.target is not None, 5)
    assert mount.stop_mount()
    assert _servocat_sent(fake, STOP_GOTO)
    assert _wait(lambda: fake.target is None, 5)
    assert abs(fake.dec - 60.0) > 1.0


def test_servocat_arrows_park_and_tracking(servocat) -> None:
    mount, fake = servocat
    client, device = mount.client, mount.device
    assert client.set_switch(device, "TELESCOPE_SLEW_RATE", "4x")
    dec = fake.dec
    assert client.set_switch(device, "TELESCOPE_MOTION_NS", "MOTION_NORTH")
    assert _servocat_sent(fake, b"MN4")
    assert _wait(lambda: fake.dec > dec + 1.0, 5)
    assert client.set_switch_off(device, "TELESCOPE_MOTION_NS")
    assert _servocat_sent(fake, b"MN0")
    # The stop command also stops an arrow.
    assert client.set_switch(device, "TELESCOPE_MOTION_WE", "MOTION_WEST")
    assert _servocat_sent(fake, b"MW4")
    assert mount.stop_mount()
    assert _servocat_sent(fake, b"MW0")

    assert _wait(lambda: _tracks(mount), 5)
    assert mount.set_tracking(False)
    assert _servocat_sent(fake, b"RF")
    assert _wait(lambda: not _tracks(mount), 5)

    def park_state() -> str:
        return client.get_property(device, "TELESCOPE_PARK").state

    assert mount.park_mount()
    assert _servocat_sent(fake, b"P")
    assert _wait(lambda: mount.mount_parked() and park_state() == "Ok", 10)
    assert mount.unpark_mount()
    assert _servocat_sent(fake, b"p")
    assert _wait(lambda: not mount.mount_parked() and _tracks(mount), 10)


def test_servocat_gets_at_most_two_position_requests_per_second(servocat) -> None:
    mount, fake = servocat
    mount._send_report_period(FAST_PERIOD_MS)
    assert _wait(lambda: _report_period(mount) == FAST_PERIOD_MS, 5)
    fake.status_times.clear()
    assert _wait(lambda: len(fake.status_times) >= 6, 10)
    times = list(fake.status_times)
    assert min(b - a for a, b in zip(times, times[1:])) > 0.45


def test_servocat_without_its_dsc_gives_no_position(indi: int) -> None:
    """The ServoCat then sends zeros. PiFinder must not use them."""
    fake = FakeServoCat()
    mount = MountControlIndi(
        Queue(),
        Queue(),
        _shared_state(),
        None,
        _servocat_settings(fake),
        indi_port=indi,
    )
    try:
        assert mount.init_mount()
        position = (mount.current_ra, mount.current_dec)
        fake.dsc = False
        assert _wait(
            lambda: any(
                "No position from the ServoCat" in m
                for m in mount.client.messages(mount.device)
            ),
            15,
        )
        assert (mount.current_ra, mount.current_dec) == pytest.approx(
            position, abs=0.01
        )
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()
        fake.close()


@pytest.mark.parametrize("firmware", [None, "60.B"])
def test_an_old_servocat_does_not_connect(indi: int, firmware) -> None:
    fake = FakeServoCat(firmware=firmware)
    mount = MountControlIndi(
        Queue(),
        Queue(),
        _shared_state(),
        None,
        _servocat_settings(fake),
        indi_port=indi,
    )
    try:
        assert not mount.init_mount()
        assert not any(c.startswith((b"G", b"M")) for c in fake.commands)
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()
        fake.close()


def test_servocat_goto_refines_onto_the_target_without_a_sync(indi: int) -> None:
    """The alignment of the DSC has an error of 1.5°. The plate solves remove
    it with the pointing offset."""
    fake = FakeServoCat()
    mounts: list = []
    try:
        mount, sim = _closed_loop_goto(
            indi, _shared_state(), mounts, settings=_servocat_settings(fake)
        )
        assert mount.state == MountControlPhases.MOUNT_DRIFT_COMPENSATION
        solve = mount.latest_solve()
        assert solve is not None
        assert angular_distance(*solve[:2], *CLOSED_LOOP_TARGET) <= 0.05
        assert not sim.source.sync_jumps
        assert mount._pointing_offset != (0.0, 0.0)
    finally:
        _stop_closed_loop(mounts)
        fake.close()


@pytest.mark.parametrize("case", ["gps_lock_during_slew", "better_fix_after_sync"])
def test_location_change_during_the_goto_restarts_the_refine(
    indi: int, case: str
) -> None:
    """The location of the mount changes during a goto. The refine rounds
    start again in the new frame, so the goto ends on target and the mount
    keeps no sync that holds a location error."""
    shared_state = _shared_state()
    changed: list[bool] = []

    def gps_fix() -> None:
        shared_state.location.return_value = TRUE_LOCATION
        changed.append(True)

    each_step = None
    on_sync = None
    if case == "gps_lock_during_slew":
        # No GPS lock at the start: the mount has the driver's longitude 0.
        shared_state.location.return_value = Location(lock=False)

        def lock_while_slewing(mount: MountControlIndi) -> None:
            if not changed and mount.slew_active():
                gps_fix()

        each_step = lock_while_slewing
    else:
        # A first fix 1.35° west of the true one. The first sync holds that
        # error; the better fix comes before the move after that sync.
        shared_state.location.return_value = Location(
            lat=50.85, lon=-3.0, altitude=60.0, lock=True
        )

        def better_fix() -> None:
            if not changed:
                gps_fix()

        on_sync = better_fix
    mounts: list = []
    try:
        mount, sim = _closed_loop_goto(indi, shared_state, mounts, each_step, on_sync)
        assert changed
        _assert_on_target_in_the_true_frame(mount, sim)
    finally:
        _stop_closed_loop(mounts)


def test_gps_lock_during_a_slew_does_not_stop_it(indi: int) -> None:
    """The location arrives while the mount slews. PiFinder sends it after
    the slew, so the goto ends at the target."""
    shared_state = _shared_state()
    shared_state.location.return_value = Location(lock=False)
    mount = _simulator_mount(indi, shared_state=shared_state)
    runner = threading.Thread(target=mount.run, daemon=True)
    runner.start()
    try:
        assert _wait(lambda: mount.state == MountControlPhases.MOUNT_TRACKING, 30)
        mount.mount_queue.put({"type": "goto_target", "ra": 250.0, "dec": -10.0})
        assert _wait(mount.is_mount_moving, 10)
        shared_state.location.return_value = Location(
            lat=50.85, lon=-4.35, altitude=60.0, lock=True
        )
        mount.last_periodic_update = 0.0
        # The state machine clears target_reached when it goes to REFINE, so
        # wait for the mount to stand at the target.
        assert _wait(
            lambda: (
                not mount.is_mount_moving()
                and mount.current_ra is not None
                and abs(mount.current_ra - 250.0) < 0.1
            ),
            120,
        )
        warnings = []
        while not mount.console_queue.empty():
            message = mount.console_queue.get_nowait()
            if message[0] == "WARNING":
                warnings.append(message[1])
        assert "Goto interrupted" not in warnings
        assert _wait(
            lambda: (
                mount.client.get_value(mount.device, "GEOGRAPHIC_COORD", "LAT")
                == pytest.approx(50.85, abs=1e-3)
            ),
            40,
        )
    finally:
        mount.mount_queue.put({"type": "exit"})
        runner.join(timeout=10)
        mount.disconnect_mount()
        indi_drivers.stop_driver()


def test_continuous_move_north_until_stop(indi: int) -> None:
    """A held arrow: the simulator moves north until the stop."""
    mount = _simulator_mount(indi)
    try:
        assert mount.init_mount()
        # The simulator starts at the pole. A short goto leaves room to the
        # north.
        # The mount starts at the pole. The drift rate moves it a little
        # before the first position report, more so with a fast clock.
        assert _wait(lambda: mount.current_dec == pytest.approx(90.0, abs=0.1), 10)
        assert mount.move_mount_to_target(mount.current_ra, 80.0)
        assert _wait(lambda: mount.target_reached, 60)
        dec_start = mount.client.get_value(mount.device, POSITION, "DEC")
        assert mount.start_motion(1.0, 0.0)
        assert _wait(
            lambda: mount.client.get_value(mount.device, POSITION, "DEC")
            > dec_start + 0.05,
            10,
        )
        assert mount.stop_motion()
        time.sleep(1.0)
        dec_stopped = mount.client.get_value(mount.device, POSITION, "DEC")
        assert dec_stopped > dec_start + 0.05
        time.sleep(1.5)
        dec_later = mount.client.get_value(mount.device, POSITION, "DEC")
        assert dec_later == pytest.approx(dec_stopped, abs=0.01)
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()


@pytest.mark.parametrize("az_sign", [-1.0, 1.0])
def test_a_held_arrow_moves_an_altaz_mount_in_the_sky_direction(
    indi: int, az_sign: float
) -> None:
    """The simulator as an alt-az mount. A held arrow to the east goes on
    until the release. With the wrong sign for the azimuth, the mount turns
    around in the same press."""
    mount = _simulator_mount(indi)

    def offset_east(start: float) -> float:
        mount.note_motion()
        mount.check_motion_direction()
        return wrap_degrees(mount.current_ra - start)

    try:
        assert mount.init_mount()
        # The simulator starts at the pole. There its alt-az track rate has no
        # limit, and it sends no more positions.
        _goto_hour_angle(mount, 30.0, 5.0)
        # The first track rate of the simulator as an alt-az mount turns the
        # axes to the old target in one poll. A goto keeps that rate, and with
        # it the slew never ends. So the tracking is off until the goto.
        assert mount.set_tracking(False)
        assert _wait(lambda: mount._switch_on("TELESCOPE_TRACK_STATE", "TRACK_OFF"), 5)
        assert mount.client.set_switch(mount.device, "TELESCOPE_MOUNT_TYPE", "ALTAZ")
        assert _wait(lambda: mount._switch_on("TELESCOPE_MOUNT_TYPE", "ALTAZ"), 5)
        mount.settings = replace(mount.settings, setup=indi_drivers.ALTAZ)
        _goto_hour_angle(mount, 10.0, 20.0)
        # In alt-az tracking, the simulator of INDI pulls the axes back to
        # the tracked target during a held move. The move then stops after 0.7°.
        assert mount.client.set_switch(
            mount.device, "TELESCOPE_TRACK_STATE", "TRACK_OFF"
        )
        mount.motion_signs.az.sign = az_sign
        mount._last_motion = 0.0
        start = mount.current_ra
        for _step in mount._process_command(
            {"type": "motion_start", "north": 0.0, "east": 1.0}
        ):
            pass
        assert mount._motion_started is not None
        assert _wait(lambda: offset_east(start) > 0.5, 20)
        assert mount.motion_signs.az.sign == -1.0
        assert mount.stop_motion()
        time.sleep(1.5)
        stopped = mount.current_ra
        time.sleep(1.5)
        assert mount.current_ra == pytest.approx(stopped, abs=0.02)
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()


def _follow_rates(mount, ra_rate: float, dec_rate: float, seconds: float):
    """Set the rates once a second, as the target follow does, and return
    the rates measured in the last two seconds."""
    end = time.monotonic() + seconds
    while time.monotonic() < end - 2.0:
        assert mount.set_track_rates(ra_rate, dec_rate)
        time.sleep(1.0)
    start = (time.monotonic(), mount.current_ra, mount.current_dec)
    assert mount.set_track_rates(ra_rate, dec_rate)
    time.sleep(2.0)
    elapsed = time.monotonic() - start[0]
    return (
        ((mount.current_ra - start[1] + 540) % 360 - 180) / elapsed,
        (mount.current_dec - start[2]) / elapsed,
    )


def _hour_angle_ra(hour_angle: float) -> float:
    """The RA (degrees) at this hour angle for the simulator, now."""
    location = _shared_state().location()
    now = datetime.datetime.now(datetime.timezone.utc)
    lst = FastAltAz(location.lat, location.lon, now).local_siderial_time
    return (lst - hour_angle) % 360


def _dec_after_rates(mount, dec_rate: float, seconds: float) -> list[float]:
    """Set the rate once a second, as the target follow does. Returns the
    Dec after each second."""
    decs = []
    for _second in range(int(seconds)):
        assert mount.set_track_rates(0.0, dec_rate)
        time.sleep(1.0)
        decs.append(mount.current_dec)
    return decs


def _visit(mount, hour_angle: float, seconds: int) -> tuple[float, list[float]]:
    """Goto the hour angle, wait with sidereal tracking, then a Dec rate of
    0.1°/s. Returns the Dec before the rate and after each second."""
    mount.target_reached = False
    assert mount.move_mount_to_target(_hour_angle_ra(hour_angle), 10.0)
    assert _wait(lambda: mount.target_reached, 90)
    mount.restore_sidereal_tracking()
    time.sleep(3.0)
    start = mount.current_dec
    decs = _dec_after_rates(mount, 0.1, seconds)
    mount.restore_sidereal_tracking()
    return start, decs


def test_fast_dec_rate_has_one_sign_for_each_pier_side(
    indi: int, tmp_path: Path
) -> None:
    """The simulator turns the Dec direction of a custom rate with the pier
    side (west at hour angle -60°, east at +60°). After a sidereal wait, in
    which the driver sends no position, a fast Dec rate moves the right way
    within two seconds on a side without a stored sign. Two measurements
    with the request store the sign of that side. A side with a stored sign
    moves the right way from the start, also after a new connection."""
    store = RateSignStore(tmp_path / "signs.json")
    mount = _simulator_mount(indi, store)
    try:
        assert mount.init_mount()
        for hour_angle, pier in ((-60.0, "PIER_WEST"), (60.0, "PIER_EAST")):
            _start, decs = _visit(mount, hour_angle, 6)
            assert mount.pier_side() == pier
            # Wrong for at most the first second, then 0.1°/s north.
            assert decs[-1] - decs[1] == pytest.approx(0.4, abs=0.05), (pier, decs)
        stored = store.load(mount.model_key())
        # The RA rate is zero, so only the Dec sign is known.
        assert stored == {"PIER_WEST": [None, -1.0], "PIER_EAST": [None, 1.0]}
        # Back on the west side: the stored sign at once.
        start, decs = _visit(mount, -60.0, 3)
        assert decs[0] - start == pytest.approx(0.1, abs=0.04), decs
        assert decs[-1] - start == pytest.approx(0.3, abs=0.05), decs
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()

    # A new connection reads the stored signs.
    mount = _simulator_mount(indi, store)
    try:
        assert mount.init_mount()
        for hour_angle in (60.0, -60.0):
            start, decs = _visit(mount, hour_angle, 2)
            assert decs[0] - start == pytest.approx(0.1, abs=0.04), decs
            assert decs[-1] - start == pytest.approx(0.2, abs=0.05), decs
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()


def test_satellite_track_rates_move_the_mount_at_those_rates(indi: int) -> None:
    """set_track_rates gives absolute RA/Dec rates in both directions; it
    learns the sign convention of the driver from the motion."""
    mount = _simulator_mount(indi)
    try:
        assert mount.init_mount()
        assert mount.move_mount_to_target(40.0, 10.0)
        assert _wait(lambda: mount.target_reached, 60)
        ra_rate, dec_rate = _follow_rates(mount, 0.05, 0.02, 10.0)
        assert ra_rate == pytest.approx(0.05, abs=0.01)
        assert dec_rate == pytest.approx(0.02, abs=0.01)
        ra_rate, dec_rate = _follow_rates(mount, -0.05, -0.02, 8.0)
        assert ra_rate == pytest.approx(-0.05, abs=0.01)
        assert dec_rate == pytest.approx(-0.02, abs=0.01)
        mount.restore_sidereal_tracking()
        assert _wait(
            lambda: mount.client.get_value(
                mount.device, "TELESCOPE_TRACK_MODE", "TRACK_SIDEREAL"
            )
            is True,
            5,
        )
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()


def test_follow_a_moving_target_end_to_end(indi: int, monkeypatch) -> None:
    """The target follow with the simulator: aim ahead, wait, then track a
    target that moves 0.03°/s in RA and 0.01°/s in Dec."""
    t0 = time.monotonic()

    def point(_self, unix_time: float) -> FollowPoint:
        seconds = unix_time - t0
        return FollowPoint(
            ra=(60.0 + 0.03 * seconds) % 360.0,
            dec=20.0 + 0.01 * seconds,
            ra_rate=0.03,
            dec_rate=0.01,
            alt=45.0,
        )

    monkeypatch.setattr(SatelliteTarget, "point", point)
    mount = _simulator_mount(indi)
    try:
        assert mount.init_mount()
        mount.state = MountControlPhases.MOUNT_TRACKING
        mount.clock = time.monotonic
        element = satellites.parse_elements(
            (
                Path(__file__).parents[1] / "data" / "satellites" / "25544.3le"
            ).read_text()
        )[0][0]
        for _step in mount._process_command(
            {
                "type": "follow_target",
                "kind": "satellite",
                "name": "TEST",
                "line1": element.line1,
                "line2": element.line2,
            }
        ):
            pass
        assert mount.state == MountControlPhases.MOUNT_TARGET_FOLLOW
        follow = mount._follow
        tracking_since = None
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            mount._follow_step(time.monotonic())
            if follow.stage == FollowStage.TRACK and tracking_since is None:
                tracking_since = time.monotonic()
            if tracking_since and time.monotonic() - tracking_since > 20:
                break
            time.sleep(0.1)
        assert tracking_since is not None, follow.stage
        target = point(None, mount.current_time)
        error = angular_distance(
            mount.current_ra, mount.current_dec, target.ra, target.dec
        )
        assert error < 0.05
        assert mount._follow is follow and follow.aim_count <= 2
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()


def _set_simulator_longitude(
    mount: MountControlIndi, location: Location, shift: float
) -> None:
    """Move the site of the simulator in longitude, so that its sidereal
    time (from the system clock) is the sidereal time at the location for
    a follow clock that is shift seconds after the system clock."""
    now = datetime.datetime.now(datetime.timezone.utc)
    lon = (
        location.lon
        + local_sidereal_deg(now + datetime.timedelta(seconds=shift), 0.0)
        - local_sidereal_deg(now, 0.0)
    ) % 360.0
    assert mount.client.set_number(
        mount.device,
        "GEOGRAPHIC_COORD",
        {"LAT": location.lat, "LONG": lon, "ELEV": location.altitude},
    )

    def applied() -> bool:
        value = mount.client.get_value(mount.device, "GEOGRAPHIC_COORD", "LONG")
        return value is not None and abs(wrap180(value - lon)) < 0.01

    assert _wait(applied, 5)


def test_follow_waits_at_the_meet_point_then_tracks(indi: int) -> None:
    """The ISS of the fixture elements, low and rising at the press: the
    mount slews to the meet point, waits there with the sidereal tracking,
    and tracks at the meet time. The follow clock is some seconds before
    the meet time of a known pass, and the simulator site moves in
    longitude to the sidereal time of that clock."""
    element = satellites.parse_elements(
        (Path(__file__).parents[1] / "data" / "satellites" / "25544.3le").read_text()
    )[0][0]
    location = _shared_state().location()
    target = SatelliteTarget(element, location.lat, location.lon, location.altitude)
    search = datetime.datetime(2026, 11, 11, 20, 38, tzinfo=datetime.timezone.utc)
    item = find_pass(target, search.timestamp(), MEET_SEARCH_MINUTES)
    assert item is not None
    meet = meet_point(target, item)
    shift = meet.time - 50.0 - time.time()
    mount = _simulator_mount(indi)
    try:
        assert mount.init_mount()
        mount.state = MountControlPhases.MOUNT_TRACKING
        mount.clock = lambda: time.time() + shift
        assert 0.0 < target.point(mount.clock()).alt < 15.0
        # The meet point must have the same hour angle in the simulator as
        # in PiFinder, else the pier side and the Dec direction of the
        # simulator depend on the time of the run.
        _set_simulator_longitude(mount, location, shift)
        for _step in mount._process_command(
            {
                "type": "follow_target",
                "kind": "satellite",
                "name": element.name,
                "line1": element.line1,
                "line2": element.line2,
            }
        ):
            pass
        assert mount.state == MountControlPhases.MOUNT_TARGET_FOLLOW
        follow = mount._follow
        assert follow.meet is not None
        assert follow.meet.time == pytest.approx(meet.time)
        texts = set()
        at_meet = None
        tracking_since = None
        deadline = time.time() + 120
        while time.time() < deadline:
            now = mount.clock()
            stage = follow.stage
            if stage == FollowStage.WAIT:
                # Before the step: the step that starts the track moves the
                # mount at the rate of the satellite.
                at_meet = angular_distance(
                    mount.current_ra, mount.current_dec, follow.aim_ra, follow.aim_dec
                )
            mount._follow_step(now)
            texts.add(mount.status_text().split(" ")[0])
            if stage == FollowStage.WAIT and follow.stage == FollowStage.TRACK:
                tracking_since = time.time()
            if tracking_since and time.time() - tracking_since > 15:
                break
            time.sleep(0.1)
        assert tracking_since is not None, follow.stage
        assert "Meet" in texts
        # The sidereal tracking held the meet point during the wait: the
        # position at the last step of the wait.
        assert at_meet is not None and at_meet < 0.05
        assert mount._follow is follow and follow.aim_count == 1
        point = follow.point(mount._position_time(mount.clock()))
        error = angular_distance(
            mount.current_ra, mount.current_dec, point.ra, point.dec
        )
        assert error < 0.2
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()


def test_lunar_rate_uses_the_indi_track_mode(indi: int) -> None:
    mount = _simulator_mount(indi)
    try:
        assert mount.init_mount()
        assert mount.apply_track_rate(track_rates.LUNAR)
        assert _wait(
            lambda: mount.client.get_value(
                mount.device, "TELESCOPE_TRACK_MODE", "TRACK_LUNAR"
            )
            is True,
            5,
        )
        assert mount.apply_track_rate(track_rates.SIDEREAL)
        assert _wait(
            lambda: mount.client.get_value(
                mount.device, "TELESCOPE_TRACK_MODE", "TRACK_SIDEREAL"
            )
            is True,
            5,
        )
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()


def test_lunar_rate_as_custom_rates_without_the_track_mode(
    indi: int, monkeypatch
) -> None:
    """A driver without TRACK_LUNAR gets the motion of the Moon as custom
    rates: the RA of the mount grows by about half an arcsecond a second."""
    monkeypatch.setitem(track_rates.INDI_TRACK_MODES, track_rates.LUNAR, "NONE")
    mount = _simulator_mount(indi)
    try:
        assert mount.init_mount()
        assert mount.move_mount_to_target(40.0, 10.0)
        assert _wait(lambda: mount.target_reached, 60)
        assert mount.apply_track_rate(track_rates.LUNAR)
        location = mount.shared_state.location()
        moon_ra, _moon_dec = track_rates.body_rates(
            track_rates.LUNAR,
            location.lat,
            location.lon,
            location.altitude,
            mount.shared_state.datetime(),
        )
        assert _wait(
            lambda: mount.client.get_value(
                mount.device, "TELESCOPE_TRACK_RATE", "TRACK_RATE_RA"
            )
            == pytest.approx(15.041067 - moon_ra * 3600.0, abs=0.01),
            5,
        )
        time.sleep(1.5)
        start = (mount.current_time, mount.current_ra)
        time.sleep(8.0)
        ra_rate = (mount.current_ra - start[1]) / (mount.current_time - start[0])
        assert ra_rate * 3600 == pytest.approx(moon_ra * 3600, abs=0.2)
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()


def test_the_model_rates_for_the_moon_replace_the_lunar_mode(indi: int) -> None:
    """The mount goes from TRACK_LUNAR to the rates of the pointing model.
    The motion that the mount reports turns an axis with a wrong direction."""
    mount = _simulator_mount(indi)
    wanted = (2.5 / 3600.0, -1.5 / 3600.0)
    try:
        assert mount.init_mount()
        assert mount.move_mount_to_target(40.0, 10.0)
        assert _wait(lambda: mount.target_reached, 60)
        mount._set_track_rate(track_rates.LUNAR)
        mount._active_model = lambda: ("model", "frame")
        mount._learner = Mock()
        mount._learner.expected_deg.return_value = 0.1
        mount._target_rates = lambda motion: wanted
        # The right directions of the simulator. Dec turns with the pier
        # side, and the pier side depends on the time of the day.
        signs = (-1.0, -1.0 if mount.pier_side() == PIER_WEST else 1.0)
        mount.rate_signs.ra.sign = -signs[0]
        mount.rate_signs.dec.sign = -signs[1]
        end = time.monotonic() + 50.0
        while time.monotonic() < end:
            mount._track_with_model()
            mount.refresh_track_rate()
            time.sleep(0.1)
            if (mount.rate_signs.ra.sign, mount.rate_signs.dec.sign) == signs:
                # The driver gets the new rates.
                mount._track_with_model()
                time.sleep(2.0)
                break
        assert mount.rate_signs.ra.sign == signs[0]
        assert mount.rate_signs.dec.sign == signs[1]
        assert mount.client.get_value(
            mount.device, "TELESCOPE_TRACK_MODE", "TRACK_CUSTOM"
        )
        start = (mount.current_time, mount.current_ra, mount.current_dec)
        time.sleep(8.0)
        seconds = mount.current_time - start[0]
        ra_rate = (mount.current_ra - start[1]) / seconds * 3600.0
        dec_rate = (mount.current_dec - start[2]) / seconds * 3600.0
        assert ra_rate == pytest.approx(2.5, abs=0.3)
        assert dec_rate == pytest.approx(-1.5, abs=0.3)
        # The model goes off: the lunar mode of the mount comes back.
        mount._active_model = lambda: None
        mount._model_rates_due = 0.0
        mount._track_with_model()
        assert _wait(
            lambda: mount.client.get_value(
                mount.device, "TELESCOPE_TRACK_MODE", "TRACK_LUNAR"
            )
            is True,
            5,
        )
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()


def _solve_drift(solves: list, seconds: float) -> tuple[float, float]:
    """RA and Dec drift in arcseconds per second of the solves of the last
    ``seconds``, by a straight line fit."""
    end = solves[-1].last_solve_success
    recent = [s for s in solves if s.last_solve_success >= end - seconds]
    times = np.array([s.last_solve_success for s in recent])
    ra = np.unwrap(np.radians([s.aligned.RA for s in recent]))
    dec = np.array([s.aligned.Dec for s in recent])
    ra_slope = np.degrees(np.polyfit(times, ra, 1)[0]) * 3600.0
    dec_slope = np.polyfit(times, dec, 1)[0] * 3600.0
    return float(ra_slope), float(dec_slope)


# A drift case: the axis with a wrong rate sign, the RA and Dec drift
# ("/s), the seconds of drift before the compensation starts, the most seconds
# of compensation, the seconds at the end that give the residual drift, and
# the limit of the residual drift ("/s).
DRIFT_CASES = {
    "None": (None, 10.0, 20.0, 6.0, 60.0, 20.0, 0.5),
    "ra": ("ra", 10.0, 20.0, 6.0, 60.0, 20.0, 0.5),
    "dec": ("dec", 10.0, 20.0, 6.0, 60.0, 20.0, 0.5),
    "small": (None, 0.5, 0.3, 20.0, 100.0, 40.0, 0.15),
}


@pytest.mark.slow
@pytest.mark.parametrize("case", list(DRIFT_CASES))
def test_drift_compensation_removes_a_drift(indi: int, case: str) -> None:
    """The mount drifts on target. Drift compensation must stop the drift,
    also when it starts with the wrong sign of an axis for this driver,
    and also for a drift that is small against the 2" solve noise."""
    wrong_axis, ra_drift, dec_drift, measure_s, run_s, residual_s, limit = DRIFT_CASES[
        case
    ]
    latest: list = []
    shared_state = _shared_state()

    def solution():
        if not latest:
            return None
        solve = latest[-1]
        axis = PointingAxis(solve=solve.aligned, estimate=solve.aligned)
        return PointingEstimate(
            pointing=PointingMatrix(camera=axis, aligned=axis),
            last_solve_success=solve.last_solve_success,
        )

    shared_state.solution.side_effect = solution
    mount = MountControlIndi(
        Queue(),
        Queue(),
        shared_state,
        None,
        SIMULATOR_SETTINGS,
        indi_port=indi,
    )
    mount.drift_compensation_window = 4.0
    sim = SkySimulator(
        # No pointing error: the goto is on target without a refine round.
        SkySimSettings(
            rate_hz=4.0,
            offset_ra_deg=0.0,
            offset_dec_deg=0.0,
            noise_arcsec=2,
            seed=5,
            indi_port=indi,
        ),
        shared_state.datetime,
    )
    sim.next_message()
    runner = threading.Thread(target=mount.run, daemon=True)
    runner.start()

    def feed(seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            message = sim.next_message()
            if isinstance(message, SuccessfulSolve):
                latest.append(message)
            time.sleep(0.05)

    try:
        assert _wait(lambda: mount.state == MountControlPhases.MOUNT_TRACKING, 30)
        feed(1.0)
        mount.mount_queue.put({"type": "goto_target", "ra": 80.0, "dec": 25.0})
        deadline = time.monotonic() + 120
        while (
            time.monotonic() < deadline
            and mount.state != MountControlPhases.MOUNT_DRIFT_COMPENSATION
        ):
            feed(0.2)
        assert mount.state == MountControlPhases.MOUNT_DRIFT_COMPENSATION
        if wrong_axis == "ra":
            mount.rate_signs.ra.sign = -mount.rate_signs.ra.sign
        if wrong_axis == "dec":
            mount.rate_signs.dec.sign = -mount.rate_signs.dec.sign
        # No correction while the drift is measured.
        mount.drift_compensation_window = 1000.0
        # The drift: custom rates that the mount process does not know.
        assert mount._set_switch("TELESCOPE_TRACK_MODE", "TRACK_CUSTOM")
        assert mount._set_number(
            "TELESCOPE_TRACK_RATE",
            {"TRACK_RATE_RA": 15.041067 - ra_drift, "TRACK_RATE_DE": dec_drift},
        )
        feed(measure_s)
        before = _solve_drift(latest, measure_s - 2.0)
        assert abs(before[0]) > ra_drift / 2 and abs(before[1]) > dec_drift / 2, before
        mount.drift_compensation_window = 4.0
        # The compensation runs until the drift of the last residual_s is
        # below the limit, for at most run_s.
        end = time.monotonic() + run_s
        feed(residual_s)
        after = _solve_drift(latest, residual_s)
        while time.monotonic() < end and not (
            abs(after[0]) < limit and abs(after[1]) < limit
        ):
            feed(1.0)
            after = _solve_drift(latest, residual_s)
        assert mount.state == MountControlPhases.MOUNT_DRIFT_COMPENSATION
        assert abs(after[0]) < limit and abs(after[1]) < limit, (before, after)
    finally:
        mount.mount_queue.put({"type": "exit"})
        runner.join(timeout=10)
        mount.disconnect_mount()
        indi_drivers.stop_driver()


def _goto_hour_angle(mount: MountControlIndi, hour_angle: float, dec: float):
    """Slew to an hour angle, then track. Return the reported position."""
    location = mount.shared_state.location()
    lst = local_sidereal_deg(_test_now(), location.lon)
    mount.target_reached = False
    assert mount.move_mount_to_target((lst - hour_angle) % 360.0, dec)
    assert _wait(lambda: mount.target_reached, 90)
    assert _wait(lambda: not mount.is_slewing(), 10)
    mount.state = MountControlPhases.MOUNT_TRACKING
    return mount.current_ra, mount.current_dec


def _rotate(mount: MountControlIndi, angle_deg: float, rotation_id: int) -> str:
    """Send rotate_ra and do the checks of the main loop until the
    rotation ends. Return the result."""
    command = {"type": "rotate_ra", "angle_deg": angle_deg, "id": rotation_id}
    for _step in mount._process_command(command):
        pass

    def ended() -> bool:
        mount.check_motion_timeout()
        return mount._rotation is None

    assert _wait(ended, 60)
    assert mount.mount_status().rotation_id == rotation_id
    return mount.mount_status().rotation


@pytest.mark.parametrize("angle_deg", [-20.0, 20.0])
def test_ra_rotation_for_the_polar_alignment(indi: int, angle_deg) -> None:
    """rotate_ra moves only the RA axis, in the direction of the sign, by
    the angle plus an overshoot below the margin. The mount is still when
    the result is done."""
    mount = _simulator_mount(indi)
    try:
        assert mount.init_mount()
        # West of the meridian for a turn to the west, east for the east:
        # both turns go away from the meridian.
        hour_angle = 30.0 if angle_deg < 0 else -30.0
        start = _goto_hour_angle(mount, hour_angle, 40.0)
        assert _rotate(mount, angle_deg, 5) == ROTATION_DONE
        assert mount.state == MountControlPhases.MOUNT_TRACKING
        end_ra = mount.current_ra
        turned = wrap180(end_ra - start[0]) * (1.0 if angle_deg > 0 else -1.0)
        assert 20.0 <= turned < 20.0 + RA_ROTATION_OVERSHOOT_DEG
        assert mount.current_dec == pytest.approx(start[1], abs=0.05)
        time.sleep(2.0)
        assert mount.current_ra == pytest.approx(end_ra, abs=0.02)
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()


def test_ra_rotation_restores_the_slew_rate(indi: int) -> None:
    """The rotation turns at the fastest rate. At its end, done or stopped,
    the rate from before is on again."""
    mount = _simulator_mount(indi)

    def rate() -> str:
        return mount._switch_label("TELESCOPE_SLEW_RATE")[0]

    try:
        assert mount.init_mount()
        slowest, fastest = mount.available_slew_rates[0], mount.available_slew_rates[-1]
        assert slowest != fastest
        _goto_hour_angle(mount, 30.0, 40.0)
        assert mount.client.set_switch(mount.device, "TELESCOPE_SLEW_RATE", slowest)
        assert _wait(lambda: rate() == slowest, 5)

        assert _rotate(mount, -10.0, 14) == ROTATION_DONE
        assert _wait(lambda: rate() == slowest, 5)

        for _step in mount._process_command(
            {"type": "rotate_ra", "angle_deg": -10.0, "id": 15}
        ):
            pass
        assert _wait(lambda: rate() == fastest, 5)
        for _step in mount._process_command({"type": "stop_movement"}):
            pass
        assert mount.mount_status().rotation == ROTATION_STOPPED
        assert _wait(lambda: rate() == slowest, 5)
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()


@pytest.mark.parametrize("hour_angle", [100.0, -100.0, 150.0])
def test_ra_rotation_is_refused_far_from_the_meridian(indi: int, hour_angle) -> None:
    mount = _simulator_mount(indi)
    try:
        assert mount.init_mount()
        start = _goto_hour_angle(mount, hour_angle, 40.0)
        assert plan_ra_rotation(hour_angle, 40.0, 50.85, 30.0, 2, 10.0) is None
        for angle_deg in (30.0, -30.0, 10.0, -10.0):
            assert _rotate(mount, angle_deg, 6) == ROTATION_REFUSED
        assert mount.console_queue.get_nowait() == [
            "WARNING",
            "No room to turn: aim higher",
        ]
        time.sleep(1.5)
        assert mount.current_ra == pytest.approx(start[0], abs=0.02)
        assert mount.state == MountControlPhases.MOUNT_TRACKING
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()


def test_ra_rotation_is_refused_during_a_goto(indi: int) -> None:
    mount = _simulator_mount(indi)
    try:
        assert mount.init_mount()
        _goto_hour_angle(mount, 30.0, 40.0)
        assert mount.move_mount_to_target((mount.current_ra - 20.0) % 360.0, 30.0)
        assert mount.is_slewing()
        assert _rotate(mount, -20.0, 8) == ROTATION_REFUSED
        assert mount.console_queue.get_nowait() == ["WARNING", "Mount slewing: wait"]
        # The goto goes on to its target.
        assert _wait(lambda: not mount.is_slewing(), 60)
        assert _wait(lambda: abs(mount.current_dec - 30.0) < 0.05, 5)
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()


def test_ra_rotation_is_refused_for_an_altaz_mount(indi: int) -> None:
    mount = _simulator_mount(indi)
    try:
        assert mount.init_mount()
        _goto_hour_angle(mount, 30.0, 40.0)
        assert not mount.is_altaz()
        mount.start_motion = Mock(wraps=mount.start_motion)
        assert mount.client.set_switch(mount.device, "TELESCOPE_MOUNT_TYPE", "ALTAZ")
        assert _wait(lambda: mount._switch_on("TELESCOPE_MOUNT_TYPE", "ALTAZ"), 5)
        mount.settings = replace(mount.settings, setup=indi_drivers.ALTAZ)
        assert mount.mount_status().altaz
        assert _rotate(mount, -20.0, 9) == ROTATION_REFUSED
        assert mount.console_queue.get_nowait() == [
            "WARNING",
            "Alt-az mount: turn by hand",
        ]
        mount.start_motion.assert_not_called()
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()


def test_ra_rotation_with_the_counterweight_up(indi: int) -> None:
    """The simulator is a German equatorial mount that reports its pier
    side. A move across the meridian keeps PIER_WEST: the counterweight is
    up. A turn away from the meridian is refused, a turn toward it runs."""
    mount = _simulator_mount(indi)
    try:
        assert mount.init_mount()
        _goto_hour_angle(mount, -5.0, 40.0)
        assert _wait(lambda: mount.pier_side() == PIER_WEST, 5)
        assert mount.start_motion(0.0, -1.0, fastest=True)
        assert _wait(lambda: (mount._hour_angle() or -90.0) > 30.0, 60)
        assert mount.stop_motion()
        time.sleep(2.0)
        assert mount.pier_side() == PIER_WEST
        assert mount.mount_status().pier_side == PIER_WEST
        hour_angle = mount._hour_angle()
        assert hour_angle is not None
        lat = mount.shared_state.location().lat
        step = plan_ra_rotation(
            hour_angle, 40.0, lat, 30.0, 2, 5.0, pier_side=PIER_WEST
        )
        assert step is not None and step > 0.0
        # Only the pier side takes away the room to the west.
        assert ra_rotation_room(hour_angle, 40.0, lat)[1] > 20.0
        assert ra_rotation_room(hour_angle, 40.0, lat, pier_side=PIER_WEST)[1] == 0.0

        assert _rotate(mount, -10.0, 11) == ROTATION_REFUSED
        assert mount.console_queue.get_nowait() == [
            "WARNING",
            "Flip sides: press 5",
        ]
        assert _rotate(mount, 10.0, 12) == ROTATION_DONE
        end_hour_angle = mount._hour_angle()
        assert end_hour_angle is not None
        assert 0.0 < end_hour_angle < hour_angle - 9.0
        assert mount.pier_side() == PIER_WEST
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()


def test_ra_rotation_with_the_counterweight_down_reports_the_pier_side(
    indi: int,
) -> None:
    mount = _simulator_mount(indi)
    try:
        assert mount.init_mount()
        _goto_hour_angle(mount, 30.0, 40.0)
        assert _wait(lambda: mount.pier_side() == PIER_EAST, 5)
        assert _rotate(mount, -20.0, 13) == ROTATION_DONE
        assert mount.pier_side() == PIER_EAST
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()


@pytest.mark.parametrize(
    "hour_angle, lat, lon, dec, ignore_roll",
    [
        (30.0, 50.85, -4.35, 20.0, True),
        (30.0, 50.85, -4.35, 20.0, False),
        (70.0, 50.85, -4.35, 20.0, False),
        (-70.0, 50.85, -4.35, 20.0, False),
        (-30.0, 50.85, -4.35, 20.0, False),
        (-70.0, -33.9, 18.4, -30.0, False),  # southern site
    ],
)
def test_mount_polar_alignment_finds_the_polar_error(
    indi: int, hour_angle, lat, lon, dec, ignore_roll
) -> None:
    """The mount polar alignment end to end: a mount axis that is off the
    pole, three solves with two RA rotations in one planned direction
    between them, then the fit of polar_alignment."""
    shared_state = _shared_state(lat, _sky_longitude(lon))
    location = shared_state.location()
    mount = _simulator_mount(indi, shared_state=shared_state)
    sim = SkySimulator(
        SkySimSettings(
            rate_hz=2.0,
            offset_ra_deg=0.0,
            offset_dec_deg=0.0,
            noise_arcsec=3,
            seed=7,
            indi_port=indi,
            polar_error_alt_deg=0.5,
            polar_error_az_deg=-0.3,
            latitude_deg=location.lat,
            longitude_deg=location.lon,
        ),
        shared_state.datetime,
    )
    sim.next_message()

    def solve_after(start: float) -> SuccessfulSolve:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            message = sim.next_message()
            if isinstance(message, SuccessfulSolve) and (
                message.last_solve_success > start
            ):
                return message
            time.sleep(0.05)
        raise AssertionError("no solve")

    try:
        assert mount.init_mount()
        start_ra, _start_dec = _goto_hour_angle(mount, hour_angle, dec)
        # The plan of the wizard: one direction and one angle for both
        # rotations.
        step = plan_ra_rotation(hour_angle, dec, location.lat, 30.0, 2, 10.0)
        assert step is not None
        solves = []
        for point in range(3):
            if point:
                assert _rotate(mount, step, point) == ROTATION_DONE
            solve = solve_after(time.monotonic() + 1.0)
            solves.append(
                (
                    solve.camera.RA,
                    solve.camera.Dec,
                    solve.camera.Roll,
                    solve.last_solve_success,
                )
            )
        # The mount stayed on its side of the meridian.
        end_hour_angle = hour_angle - wrap180(mount.current_ra - start_ra)
        assert end_hour_angle * hour_angle > 0
        assert abs(end_hour_angle) < 85.0

        # The time of the last solve on the clock of the test.
        dt = TEST_DT + datetime.timedelta(seconds=solves[-1][3] - TEST_START)
        t = calc_utils.sf_utils.ts.from_datetime(dt)
        lst = local_sidereal_deg(dt, location.lon)
        jyear = 2000.0 + (t.tt - 2451545.0) / 365.25
        d_alt, d_az, sweep, *_rest = get_platform_adjustments(
            solves,
            location.lat,
            lst,
            ignore_roll=ignore_roll,
            observation_jyear=jyear,
        )
        # The error that the simulator has: the image of the pole of the
        # mount frame in the sky.
        axis_ra, axis_dec = sim._polar_error(0.0, 90.0, dt)
        want_alt, want_az = axis_to_altaz_error(
            np.array(
                [
                    np.cos(np.radians(axis_dec)) * np.cos(np.radians(axis_ra)),
                    np.cos(np.radians(axis_dec)) * np.sin(np.radians(axis_ra)),
                    np.sin(np.radians(axis_dec)),
                ]
            ),
            location.lat,
            lst,
        )
        assert abs(sweep) >= 2 * abs(step)
        assert abs(sweep) < 2 * (abs(step) + RA_ROTATION_OVERSHOOT_DEG)
        # The simulator gives the roll of date with a J2000 position. That
        # moves a fit with the roll by up to 0.1° in this year.
        tolerance = 0.05 if ignore_roll else 0.1
        assert d_alt == pytest.approx(want_alt, abs=tolerance)
        assert d_az == pytest.approx(want_az, abs=tolerance)
        if lat > 0:
            assert (want_alt, want_az) == (
                pytest.approx(0.5, abs=0.01),
                pytest.approx(-0.3, abs=0.01),
            )
    finally:
        mount.disconnect_mount()
        indi_drivers.stop_driver()


def test_connect_stops_a_move_that_still_runs(indi: int) -> None:
    """PiFinder ended during a held arrow: the driver still moves. The next
    connect turns the motion switches off."""
    first = _simulator_mount(indi)
    try:
        assert first.init_mount()
        assert first.start_motion(1.0, 0.0)
        assert _wait(
            lambda: first.client.get_value(
                first.device, "TELESCOPE_MOTION_NS", "MOTION_NORTH"
            )
            is True,
            5,
        )
    finally:
        # The process ends with no stop.
        first.client.disconnect()
    second = _simulator_mount(indi)
    try:
        assert second.init_mount()
        assert _wait(
            lambda: second.client.get_value(
                second.device, "TELESCOPE_MOTION_NS", "MOTION_NORTH"
            )
            is False,
            5,
        )
    finally:
        second.disconnect_mount()


def test_a_driver_restart_is_a_lost_connection(indi: int) -> None:
    """The driver goes away during a goto (a crash, an indiserver
    restart): PiFinder does not keep showing the old phase, and it
    connects again."""
    mount = _simulator_mount(indi)
    try:
        assert mount.init_mount()
        mount.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE
        assert mount.move_mount_to_target(120.0, 10.0)
        indi_drivers.stop_driver()
        assert _wait(lambda: mount._connection_lost, 10)
        mount.check_connection()
        assert mount.state == MountControlPhases.MOUNT_INIT_TELESCOPE
        assert not mount.is_mount_moving()
        assert ["WARNING", "Mount connection lost"] in list(mount.console_queue.queue)
        # The connect starts the driver again.
        assert mount.init_mount()
        assert mount.device == "Telescope Simulator"
    finally:
        mount.disconnect_mount()


def test_connect_again_after_a_clean_disconnect(indi: int) -> None:
    """After DISCONNECT the driver reports CONNECTION Ok with CONNECT off.
    A new connect must wait for CONNECT on, not take that state."""
    mount = _simulator_mount(indi)
    try:
        assert mount.init_mount()
        mount.disconnect_mount()
        assert not mount.mount_connected()
        assert mount.init_mount()
        assert mount.mount_connected()
        assert mount.client.get_value(mount.device, "CONNECTION", "CONNECT") is True
        assert mount.client.get_property(mount.device, POSITION) is not None
    finally:
        mount.disconnect_mount()


def test_a_model_build_makes_the_first_goto_close(indi: int) -> None:
    """The pointing model with the INDI simulator. The sky simulator turns
    the polar axis by about 1.8° and adds a fixed error, with its own
    formulas. After the build, a goto to another part of the sky must end
    near the target before the first refine round."""
    shared_state = _shared_state()
    latest: list = []

    def solution():
        if not latest:
            return None
        solve = latest[-1]
        axis = PointingAxis(solve=solve.aligned, estimate=solve.aligned)
        return PointingEstimate(
            pointing=PointingMatrix(camera=axis, aligned=axis),
            last_solve_success=solve.last_solve_success,
        )

    shared_state.solution.side_effect = solution
    mount = MountControlIndi(
        Queue(),
        Queue(),
        shared_state,
        None,
        replace(SIMULATOR_SETTINGS, pointing_model=MODEL_PIFINDER),
        indi_port=indi,
    )
    mount.drift_compensation_window = 1000.0
    sim = SkySimulator(
        SkySimSettings(
            rate_hz=2.0,
            offset_ra_deg=POINTING_ERROR[0],
            offset_dec_deg=POINTING_ERROR[1],
            polar_error_alt_deg=1.5,
            polar_error_az_deg=-1.2,
            latitude_deg=TRUE_LOCATION.lat,
            longitude_deg=TRUE_LOCATION.lon,
            noise_arcsec=5,
            seed=3,
            indi_port=indi,
        ),
        shared_state.datetime,
        location=lambda: TRUE_LOCATION,
    )
    sim.next_message()
    runner = threading.Thread(target=mount.run, daemon=True)
    runner.start()

    def until(done: Callable[[], bool], timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            message = sim.next_message()
            if isinstance(message, SuccessfulSolve):
                latest.append(message)
            if done():
                return True
            time.sleep(0.05)
        return False

    def horizon_radec(az: float, alt: float) -> tuple[float, float]:
        lst = local_sidereal_deg(_test_now(), TRUE_LOCATION.lon)
        return pointing_model.Frame(True, TRUE_LOCATION.lat, lst).to_radec(az, alt)

    refine_rounds = []

    try:
        assert until(lambda: mount.state == MountControlPhases.MOUNT_TRACKING, 30)
        # A start above the horizon.
        ra, dec = horizon_radec(140.0, 45.0)
        mount.mount_queue.put({"type": "goto_target", "ra": ra, "dec": dec})
        on_target = MountControlPhases.MOUNT_DRIFT_COMPENSATION
        assert until(lambda: mount.state == on_target, 180)
        mount.mount_queue.put({"type": "build_model"})
        assert until(lambda: mount.state != on_target, 10)
        assert until(lambda: mount.state == MountControlPhases.MOUNT_TRACKING, 600)
        assert mount._learner is not None, list(mount.console_queue.queue)
        assert mount._learner.points >= 6
        assert mount._learner.rms_deg() < 0.1
        for az, alt in ((100.0, 40.0), (250.0, 55.0)):
            target = horizon_radec(az, alt)
            mount.mount_queue.put(
                {"type": "goto_target", "ra": target[0], "dec": target[1]}
            )
            assert until(
                # The phase of the last goto can still show with the new target.
                lambda: mount.state == MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE
                and (mount.target_ra, mount.target_dec) == target,
                10,
            )
            assert until(
                lambda: (
                    mount.state == MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE
                    or mount._refine_count > 0
                    or mount.state == on_target
                ),
                180,
            )
            assert until(lambda: mount.state == on_target, 180)
            refine_rounds.append(mount._refine_count)
        # With the 0.05° tolerance, a good model needs no refine round.
        assert refine_rounds == [0, 0]
        # Only the model corrects the tracking: no drift window is long enough.
        until(lambda: False, 5.0)
        since = len(latest)
        until(lambda: False, 60.0)
        info = mount.mount_info().pointing_model
        assert info is not None and info.track_rate_deg_s is not None
        rate = info.track_rate_deg_s * 3600.0
        assert rate > 0.15
        ra_drift, dec_drift = _solve_drift(latest[since:], 60.0)
        assert math.hypot(ra_drift, dec_drift) < rate / 2, (ra_drift, dec_drift, rate)
        # The two gotos are points too.
        assert mount._learner.points >= 9
        assert mount.model_state() == "ready"
        assert sim.source.sync_jumps == []
    finally:
        _stop_closed_loop([(mount, runner)])
