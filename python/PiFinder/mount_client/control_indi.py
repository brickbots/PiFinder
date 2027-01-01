# (C) 2025 Jens Scheidtmann
#
# This file is part of PiFinder.
#
# PiFinder is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
"""Mount control over INDI.

PiFinder starts the driver of the selected mount model in the local
indiserver (indi_drivers), connects with the pure-Python IndiClient, and
drives the mount with the standard INDI telescope properties.
"""

import datetime
import logging
import math
import os
import re
import time
from contextlib import contextmanager
from dataclasses import dataclass, replace
from multiprocessing import Queue
from pathlib import Path
from typing import (
    Any,
    Callable,
    Generator,
    Iterable,
    Iterator,
    List,
    Optional,
    Set,
    TYPE_CHECKING,
    Tuple,
)

from PiFinder import config, utils
from PiFinder.mount_client.settings import MODEL_MOUNT, MODEL_PIFINDER
from PiFinder.i18n import N_
from PiFinder.location_log import log_position

from PiFinder.mount_client import indi_drivers
from PiFinder.mount_client import learning_model
from PiFinder.mount_client import motion_signs
from PiFinder.mount_client import mount_model
from PiFinder.mount_client import nexus
from PiFinder.mount_client import pointing_model

from PiFinder.mount_client import service as mount_service
from PiFinder.mount_client import track_rates
from PiFinder.mount_client.target_follow import SIDEREAL_DEG_PER_DAY, wrap_degrees
from PiFinder.mount_client.indi_client import (
    TELESCOPE_INTERFACE,
    IndiClient,
    IndiProperty,
)
from PiFinder.mount_client.known_port import (
    FILE_NAME as KNOWN_PORT_FILE_NAME,
    KnownPort,
    KnownPortStore,
    identify,
)
from PiFinder.mount_client.motion_signs import (
    MotionSigns,
    axis_directions,
    axis_offset,
)
from PiFinder.mount_client.parked_sync import POSITION, ParkedSync
from PiFinder.mount_client.port_search import PortSearch
from PiFinder.mount_client.rate_signs import (
    FILE_NAME as RATE_SIGNS_FILE_NAME,
    RateSigns,
    RateSignStore,
)
from PiFinder.mount_client.settings import (
    AUTO_PORT,
    MAX_ALT_OFF,
    MIN_ALT_OFF,
    MountSettings,
    max_wait_min,
)
from PiFinder.mount_client.control import (
    GOTO_SYNC_MAX_AGE_S,
    REST_DEG,
    MountControlBase,
    angular_distance,
    MountControlPhases,
    MountDirections,
    MountDirectionsAltAz,
    MountDirectionsEquatorial,
    step_rate,
)
from PiFinder.multiproclogging import MultiprocLogging
from PiFinder.state import SharedStateObj
from PiFinder.types.mount import (
    BUILD_DONE,
    BUILD_FAILED,
    BUILD_RUNNING,
    BUILD_STOPPED,
    MODEL_UNSUPPORTED,
    PIER_EAST,
    PIER_WEST,
    MountInfo,
    MountModelInfo,
    NexusAlign,
    WAIT_LOWER,
    WAIT_PUSH,
    WAIT_SOLVE,
    WAIT_STILL,
)

if TYPE_CHECKING:

    def _(a) -> Any:
        return a


logger = logging.getLogger("MountControl.Indi")

# Time for the driver to define its device after "start" in the FIFO.
DEVICE_TIMEOUT_S = 10.0
# Time for the driver to open the port and talk to the mount.
CONNECT_TIMEOUT_S = 20.0
# Time for the USB serial port of the mount to appear and open for
# PiFinder, for a USB adapter that is ready after PiFinder starts.
PORT_WAIT_S = 15.0
# The connect waits in slices of this length, and checks for a STOP, an
# exit or a settings change after each slice.
WAIT_SLICE_S = 0.25
# The main loop period while mount control is off.
IDLE_LOOP_S = 0.5
# After a goto, a position update with state Ok ends the slew only after the
# driver reported Busy, or after this time: the driver's reply to an earlier
# sync can come after the goto was sent.
SLEW_START_GRACE_S = 3.0
# A slew that ends further than this from its own target was interrupted
# (a hand controller, a limit, or a driver that stops on a new location).
GOTO_END_TOLERANCE_DEG = 1.0
# Some drivers (LX200 Basic) report Busy until the mount is very near to the
# target. A mount that stands still for this time, within
# GOTO_END_TOLERANCE_DEG of its target, ended its slew. A smaller movement than
# STILL_DEG is an encoder step, or the sky for a mount that does not track.
STILL_END_S = 6.0
STILL_DEG = 0.05
# In a model build, a mount that stands still for this time and reports Busy
# ended its slew, also far from the target. The sky moves STILL_DEG in 12
# seconds, so this time is shorter.
BUILD_STILL_END_S = 10.0
# A slew with no end report counts as ended after this time.
SLEW_TIMEOUT_S = 300.0
# A direction part above this (about 22.5° off the axis) moves that axis.
MOTION_AXIS_THRESHOLD = 0.38
# A continuous move of an alt-az mount shows its direction after this
# distance, plus twice the rate of the sky for a mount that does not track.
MOTION_CLEAR_DEG = 0.02
MOTION_DRIFT_DEG_S = 2 * 15.04 / 3600
# This driver reads the slew rate at the start of each axis, so the two axes of
# a held arrow can have different rates. Other drivers can use the last rate for
# both axes.
AXIS_RATE_DRIVERS = ("indi_skywatcherAltAzMount",)
# The lowest rate of the slower axis, as a part of the rate of the other axis.
AXIS_PART_MIN = 0.1
# An axis can still turn from an earlier move for this time.
MOTION_SETTLE_S = 2.0
# The time (ms) between two position reports of a driver. The driver keeps it
# when PiFinder ends, and possibly writes it to its config file.
REPORT_PERIOD = "POLLING_PERIOD"
PERIOD_MS = "PERIOD_MS"
# The INDI default.
DEFAULT_PERIOD_MS = 1000.0
# The period near an altitude limit. No driver has this value as its own, so
# a new start of PiFinder knows that it stayed from an earlier run.
FAST_PERIOD_MS = 251.0
# A period that the driver did not take is sent again after this time.
PERIOD_RETRY_S = 2.0
# The firmware property of the OnStep and LX200 drivers.
FIRMWARE_INFO = "Firmware Info"
# The number of sync points in the INDI alignment subsystem of a driver.
POINTSET_SIZE = "ALIGNMENT_POINTSET_SIZE"
# The switches that delete these points: the action, then the commit.
POINTSET_ACTION = "ALIGNMENT_POINTSET_ACTION"
POINTSET_COMMIT = "ALIGNMENT_POINTSET_COMMIT"
# The calculation that the driver makes with these points, and the switch that
# starts it again.
ALIGNMENT_MATH = "ALIGNMENT_SUBSYSTEM_MATH_PLUGINS"
ALIGNMENT_MATH_START = "ALIGNMENT_SUBSYSTEM_MATH_PLUGIN_INITIALISE"
# With one point, this calculation turns the sky by one angle.
MATH_BUILT_IN = "INBUILT_MATH_PLUGIN"
# The calculation that INDI selects at the start of a driver. It moves RA and
# Dec by the error of the nearest point. That is correct near the point only.
MATH_NEAREST = "Nearest Math Plugin"
# Time for the driver to do one of these commands, and for its next position.
POINTSET_WAIT_S = 3.0
# Time for the driver to define CONNECTION_MODE after DRIVER_INFO.
CONNECTION_MODE_WAIT_S = 3.0
# Time for the driver to define DEVICE_PORT and DEVICE_BAUD_RATE. A new
# driver defines them a moment after CONNECTION_MODE, and a driver defines
# them again when it changes to its serial connection.
PORT_PROPERTY_WAIT_S = 3.0
# After an Alert, the connect waits this long for an Ok: the Alert can be
# the late reply of the driver to an earlier command.
CONNECT_ALERT_GRACE_S = 2.0
# The INDI serial connection sends this message when another process has
# the port open in exclusive mode.
PORT_BUSY_TEXT = "is already used by another driver or process"
# A connect to a busy port is sent again PORT_BUSY_RETRY_S apart, until
# PORT_BUSY_WAIT_S after the first attempt. Then the connect fails with no
# more attempts. A tester's port was busy for 11 to 20 s after the driver
# started, for a reason that is not known yet.
PORT_BUSY_WAIT_S = 120.0
# The driver needs about 3 s for a busy reply (three opens, 1 s apart),
# so a CONNECT goes to the driver about every 8 s.
PORT_BUSY_RETRY_S = 5.0
# Time for the mount to report the position of a zero point sync. The drivers
# read the position each second.
ZERO_SYNC_WAIT_S = 3.0
# The mount reports the position of a zero point sync at this distance, and a
# smaller error of the altitude needs no correction.
SYNC_NEAR_DEG = 0.1
# Time for the first position of the mount after the connection. The driver has
# read the mount type then.
FIRST_POSITION_WAIT_S = 10.0
# Time for the driver to define GEOGRAPHIC_COORD after the connection. The
# telescope simulator defines it a moment after EQUATORIAL_EOD_COORD.
LOCATION_PROPERTY_WAIT_S = 5.0
# Time for the driver to define TIME_UTC after GEOGRAPHIC_COORD.
TIME_PROPERTY_WAIT_S = 1.0
# PiFinder sends the time again when its clock differs by more than this
# (seconds) from the time that the mount got, for example after a GPS fix.
TIME_RESYNC_S = 2.0
# The sidereal rate in degrees per second of time.
SIDEREAL_DEG_PER_S = SIDEREAL_DEG_PER_DAY / 86400.0
# The label of a slew rate that is a multiple of the sidereal rate: "800x".
SIDEREAL_LABEL_RE = re.compile(r"(\d+(?:\.\d+)?)x$")
# A build of the model inside the mount: the time to go home, the time until
# the driver shows a new number of points, and the fewest measured points.
HOME_TIMEOUT_S = 180.0
MODEL_REPLY_TIMEOUT_S = 15.0
MOUNT_MODEL_MIN_POINTS = 3
# The sidereal rate of TELESCOPE_TRACK_RATE, in arcseconds per second. With
# TRACK_RATE_RA at this value the RA of the mount does not change.
SIDEREAL_RATE_ARCSEC_S = SIDEREAL_DEG_PER_DAY * 3600.0 / 86400.0
# The sign check of the custom track rates needs this much motion. The
# follow sets the rates once a second, and the last position report can be
# some tenths of a second old: the check must fit in less than a second.
RATE_CHECK_MIN_S = 0.5
# Time for the driver to answer a track rate of zero, before the rate with
# the opposite sign goes out.
RATE_ZERO_WAIT_S = 0.5
# A manual step east or west divides by cos(Dec), at least this value.
MANUAL_STEP_MIN_COS_DEC = 1e-3
RATE_CHECK_MIN_DEG_S = 0.002
# A position report older than this is the start of a sign check at the
# time of the check, not at the time of the report.
RATE_SAMPLE_MAX_AGE_S = 1.0


@dataclass
class AxisMotion:
    """A running continuous move of an alt-az mount."""

    # The request of start_motion.
    north: float
    east: float
    rate: Optional[float]
    # The speeds of the axes, with the direction, as parts of the slew rate:
    # -1 to 1.
    alt: float
    az: float
    # The time.monotonic() from which a position report shows this move only.
    settled: float
    # The position and the time at the start of the measurement.
    start: Optional[tuple[tuple[float, float], float]] = None


def _sidereal_multiple(label: str) -> Optional[float]:
    """The speed of a slew rate label such as "800x", or None."""
    match = SIDEREAL_LABEL_RE.match(label)
    return float(match.group(1)) if match else None


def _axis_motion_sign(moved_deg: float, clear_deg: float) -> int:
    """1 or -1 for the direction of a motion of at least clear_deg, else 0."""
    if abs(moved_deg) < clear_deg:
        return 0
    return 1 if moved_deg > 0 else -1


def _direction(speed: float) -> int:
    """-1, 0 or 1 for the direction of a speed."""
    return (speed > 0) - (speed < 0)


def _motion_sign(moved_deg_s: float, requested_deg_s: float) -> int:
    """+1 when the axis moved clearly in the direction of the request, -1
    when it moved clearly in the opposite direction, else 0."""
    if (
        abs(requested_deg_s) < RATE_CHECK_MIN_DEG_S
        or abs(moved_deg_s) < abs(requested_deg_s) / 2.0
    ):
        return 0
    return 1 if (moved_deg_s > 0) == (requested_deg_s > 0) else -1


# A drift grew when it is larger than the last one by this many standard
# errors of the difference. A wrong axis direction makes the drift grow by
# the correction gain (0.7), and each drift is at least 4 standard errors
# (DRIFT_SIGNIFICANCE_SE), so this limit must stay below about 1.4.
DRIFT_GREW_SE = 1.0


@dataclass(frozen=True)
class AltitudeLimitProperty:
    """The minimum altitude number of a driver, for the limit override.

    ``low`` and ``high`` are the range that the driver accepts. ``enable``
    is a switch (property, element) that turns the limit on. ``upper`` is
    the maximum altitude element of the same property, and the value that
    it gets when its own value is not above the new minimum.
    """

    name: str
    element: str
    low: float
    high: float
    enable: Optional[Tuple[str, str]] = None
    upper: Optional[Tuple[str, float]] = None


# The drivers with a simple minimum altitude, from the INDI sources.
ALTITUDE_LIMIT_PROPERTIES = (
    # OnStep (lx200_OnStep.cpp).
    AltitudeLimitProperty("Slew elevation Limit", "minAlt", -30.0, 30.0),
    # LX200 classic (lx200classic.cpp). The driver does not read the limits
    # from the mount, and MAX_ALT starts at 0.
    AltitudeLimitProperty(
        "TELESCOPE_ELEVATION_SLEW_LIMIT",
        "MIN_ALT",
        -90.0,
        90.0,
        upper=("MAX_ALT", 90.0),
    ),
    # ZWO AM5 (lx200am5.cpp).
    AltitudeLimitProperty(
        "ALTITUDE_LOWER_LIMIT",
        "LOWER_LIMIT",
        0.0,
        30.0,
        enable=("ALTITUDE_LIMIT_CONTROL", "ENABLE"),
    ),
    # Pegasus NYX-101 (lx200_pegasus_nyx101.cpp).
    AltitudeLimitProperty("ELEVATION_LIMIT", "ELEVATION_HORIZON", -30.0, 0.0),
)


def new_messages(before: list[str], after: list[str]) -> list[str]:
    """The messages in after that came after the messages in before. The
    client keeps only the last messages, so the start of before can be
    gone from after."""
    for start in range(len(before) + 1):
        overlap = before[start:]
        if after[: len(overlap)] == overlap:
            return after[len(overlap) :]
    return after


# Processes that can open a mount port. port_users names them in the log.
PORT_USER_NAMES = ("indi", "gpsd")


def port_users(port: str, proc: Path = Path("/proc")) -> str:
    """The processes that use the serial port, for the log: each process
    with the port open, and each INDI or gpsd process. PiFinder sees the
    open files only of processes of its own user, so a process of another
    user shows only by its name."""
    port = os.path.realpath(port)
    holders = []
    others = []
    for pid_dir in sorted(proc.glob("[0-9]*"), key=lambda p: int(p.name)):
        try:
            cmdline = (pid_dir / "cmdline").read_bytes()
        except OSError:
            continue
        command = cmdline.replace(b"\0", b" ").decode(errors="replace").strip()
        try:
            holds = any(os.readlink(fd) == port for fd in (pid_dir / "fd").iterdir())
        except OSError:
            holds = False
        name = os.path.basename(command.split(" ", 1)[0]) if command else ""
        if holds:
            holders.append(f"{pid_dir.name} {command}")
        elif name.startswith(PORT_USER_NAMES):
            others.append(f"{pid_dir.name} {command}")
    return "Port open in: %s. INDI and gpsd processes: %s." % (
        "; ".join(holders) or "no process that PiFinder can see",
        "; ".join(others) or "none",
    )


# The highest altitude of a goto, for the drivers that read it from the
# mount: (property, element). OnStep (lx200_OnStep.cpp) reads it with :Go#
# at the connect.
UPPER_ALTITUDE_PROPERTIES = (("Slew elevation Limit", "maxAlt"),)

# A part of the driver message of a refused goto, in lower case, and the
# warning for it. The texts come from slewError in lx200_OnStep.cpp and
# lx200telescope.cpp.
GOTO_REFUSALS = (
    ("above overhead", N_("Target too high")),
    ("below the horizon", N_("Target too low")),
    ("below horizon", N_("Target too low")),
    ("minimum elevation", N_("Target too low")),
    ("outside limits", N_("Outside mount limits")),
    ("parked", N_("Mount parked")),
)


def goto_refusal(messages: list[str]) -> Optional[str]:
    """The warning (not translated) for the newest driver message that
    gives the reason of a refused goto, or None."""
    for message in reversed(messages):
        text = message.lower()
        for part, warning in GOTO_REFUSALS:
            if part in text:
                return warning
    return None


class InitInterrupted(Exception):
    """A STOP, an exit or a settings change waits: the connect ends."""


def _drift_grew(last: float, last_se: float, new: float, new_se: float) -> bool:
    """The drift after a correction has the same direction and is larger:
    the correction went the wrong way.

    A value of 0.0 is an axis with no significant drift, and it never
    shows a growth. The growth must be larger than the noise of the two
    values (their standard errors)."""
    if last == 0.0 or new == 0.0 or (last > 0) != (new > 0):
        return False
    return abs(new) - abs(last) > DRIFT_GREW_SE * math.hypot(last_se, new_se)


class MountControlIndi(MountControlBase):
    """MountControlBase on INDI.

    The settings (mount_settings.MountSettings) give the mount model label
    from the INDI driver XML, and the connection: "usb" with a serial port
    and speed, or "wifi" with "host:port". An empty host or port keeps the
    driver's own value (the AZ-GTi driver defaults to 192.168.4.1 port
    11880, for example). A reload_config command reads them again with
    load_settings.
    """

    def __init__(
        self,
        mount_queue: Queue,
        console_queue: Queue,
        shared_state: SharedStateObj,
        log_queue: Optional[Queue],
        settings: MountSettings,
        load_settings: Optional[Callable[[], MountSettings]] = None,
        load_max_wait: Optional[Callable[[], float]] = None,
        rate_sign_store: Optional[RateSignStore] = None,
        motion_sign_store: Optional[RateSignStore] = None,
        known_port_store: Optional[KnownPortStore] = None,
        model_store: Optional[learning_model.ModelStore] = None,
        indi_host: str = "localhost",
        indi_port: int = 7624,
        target_tolerance_deg: float = 0.01,
    ):
        super().__init__(mount_queue, console_queue, shared_state)
        self.settings = settings
        if model_store is not None:
            self.model_store = model_store
        self._load_settings = load_settings or settings_from_config
        # Reads the track rate setting (track_rates.OPTION).
        self._load_track_rate: Callable[[], str] = track_rate_from_config
        self._load_max_wait = load_max_wait or max_wait_from_config
        self.max_wait_min = self._load_max_wait()
        self.log_queue = log_queue
        self.indi_host = indi_host
        self.indi_port = indi_port
        if not settings.enabled:
            self.state = MountControlPhases.MOUNT_UNKNOWN

        self.client = self._new_client()
        self.device: Optional[str] = None
        self.port_wait_s = PORT_WAIT_S
        self.port_busy_wait_s = PORT_BUSY_WAIT_S

        self.current_time: float = 0.0  # Timestamp of last position update

        self._target_ra: Optional[float] = None
        self._target_dec: Optional[float] = None
        self._target_tolerance_deg = target_tolerance_deg
        # True from a goto until the slew ends (see SLEW_START_GRACE_S).
        self._slewing = False
        self._slew_busy_seen = False
        self._slew_start = 0.0
        self._slew_target: Optional[Tuple[float, float]] = None
        # The position and the time of the last movement in this slew.
        self._slew_moved: Tuple[Optional[Tuple[float, float]], float] = (None, 0.0)
        # The slew ended by standing still, and the driver still reports Busy.
        # A sync does not end this state in the driver, only a new goto does.
        self._stale_busy = False
        # The driver aborts its old slew before this goto, and reports Idle.
        self._abort_before_slew = False
        # The position in a report that ends either that old slew or this goto.
        # A Busy after it shows that it was the old slew.
        self._possible_end: Optional[Tuple[float, float]] = None
        # The warning of a goto that ended without its target, from the
        # reader thread. The mount loop ends that goto (check_slew_end).
        self._slew_failed: Optional[str] = None
        # The slew that failed ended away from its target.
        self._slew_interrupted = False
        # The time.monotonic() at which the mount stores its new model.
        self._model_store_at: Optional[float] = None
        # MountModelInfo.stored.
        self._model_stored: Optional[bool] = None
        # True while the mount waits for points of a model (mount_model.py).
        self._alignment_open = False
        # The sync points that the driver did not delete.
        self._kept_points = 0
        # The calculation of the driver before sync_zero_points changed it.
        self._driver_math = MATH_NEAREST
        # The driver messages before the last goto.
        self._slew_messages_before: list[str] = []
        # The track mode is Custom after a drift compensation.
        self._custom_tracking = False
        # The driver refused the track mode Custom on this connection.
        self._custom_refused = False
        # True when the driver got custom rates from PiFinder in this custom
        # tracking (see adjust_mount_drift_rates).
        self._custom_rates_set = False
        # TELESCOPE_TRACK_RATE: its update count at the last send of rates
        # (see _set_track_rate_values).
        self._rate_updates_at_send: Optional[int] = None
        # The signs of the custom track rates of this driver, for each pier
        # side (set_track_rates, adjust_mount_drift_rates).
        self.rate_signs = RateSigns(rate_sign_store)
        # The signs of the motion switches of an alt-az mount, and its
        # running continuous move (start_motion, check_motion_direction).
        self.motion_signs = MotionSigns(motion_sign_store)
        self._axis_motion: Optional[AxisMotion] = None
        # The report period of the driver without the fast one, and the last
        # period that PiFinder sent with its time.monotonic().
        self._normal_period_ms = DEFAULT_PERIOD_MS
        self._period_sent = (0.0, 0.0)
        # The USB device of the mount from the last good connect.
        self.known_ports = known_port_store or KnownPortStore()
        self.port_search = PortSearch()
        # More ports that can be the mount, when the first does not connect.
        self._other_ports: list[str] = []
        # The connect uses the known port, without a search.
        self._used_known_port = False
        self._rate_sample: Optional[tuple] = None
        # The lunar or solar rate as custom rates, for a driver without
        # TRACK_LUNAR or TRACK_SOLAR (see refresh_track_rate), or None.
        self._body_custom_rate: Optional[str] = None
        self._body_rate_time = 0.0
        # The last alignment of a Nexus DSC, and the places of its syncs.
        self._nexus_align: Optional[NexusAlign] = None
        self._nexus_places: list[nexus.Place] = []
        # True after the Nexus said that it is not aligned, and the
        # time.monotonic() of the last question.
        self._nexus_unaligned = False
        self._nexus_asked = 0.0

        # The last drift adjustment and its standard error per axis
        # (ra, ra_se, dec, dec_se), to check the axis directions.
        self._last_drift: Optional[Tuple[float, float, float, float]] = None
        # Set by the reader thread when the connection to indiserver or the
        # telescope device goes away (see check_connection).
        self._connection_lost = False
        # Set on automatic reconnect after a lost connection so init_mount
        # does not start tracking without a user command.
        self._auto_reconnect = False

        # The TELESCOPE_SLEW_RATE elements of the driver, slowest first, and
        # their labels.
        self.available_slew_rates: List[str] = []
        self.slew_rate_labels: dict[str, str] = {}
        # The TELESCOPE_SLEW_RATE element that was on before
        # start_motion(fastest=True), until restore_slew_rate. Empty when no
        # element was on.
        self._slew_rate_before: Optional[str] = None

        # Location is synced at init and again when it changes.
        self.last_periodic_update: float = 0.0
        self.periodic_update_interval: float = 30.0  # seconds
        self._last_synced_location: Optional[Tuple[float, float, float]] = None
        # The UTC time sent to the mount and the time.monotonic() of the
        # send.
        self._last_synced_time: Optional[Tuple[datetime.datetime, float]] = None

    @property
    def model_label(self) -> str:
        return self.settings.model

    @property
    def port(self) -> str:
        return self.settings.port

    @property
    def baud(self) -> int:
        return self.settings.baud

    @property
    def connection(self) -> str:
        return self.settings.connection

    @property
    def address(self) -> str:
        if self._is_nexus():
            return self.settings.address or indi_drivers.NEXUS_ADDRESS
        return self.settings.address

    def status_text(self) -> str:
        if not self.settings.enabled:
            return _("Off")
        return super().status_text()

    def status_model(self) -> str:
        return self.settings.model

    def _new_client(self) -> IndiClient:
        client = IndiClient(self.indi_host, self.indi_port)
        client.add_listener(self._on_property)
        return client

    def loop_period(self) -> float:
        return super().loop_period() if self.settings.enabled else IDLE_LOOP_S

    def apply_service(self) -> None:
        """Start or stop indiserver and set the gpsd rule for the mount
        port (mount_service). A GPS that was a mount port goes to gpsd."""
        self.port_search.give_back(
            mount_service.apply(
                self.settings.enabled,
                self.settings.usb_port,
                known=self._known_port(),
            )
        )

    def _known_port(self) -> Optional[KnownPort]:
        """The USB device of an earlier connect, for the port "auto"."""
        if self.settings.usb_port != AUTO_PORT:
            return None
        return self.known_ports.load(self.settings.model)

    def _remember_port(self) -> None:
        """Store the USB device of this connect, for the port "auto"."""
        port = self.client.get_value(self.device or "", "DEVICE_PORT", "PORT")
        if self.settings.usb_port != AUTO_PORT or not port:
            return
        known = identify(str(port))
        if known is None:
            return
        known = self.known_ports.save(self.settings.model, known)
        logger.info("Mount device: %s", known.link)
        mount_service.set_mount_port(known)

    def reload_settings(self) -> None:
        """Apply changed settings at once: stop a move, disconnect, change
        the driver if the model changed, and connect again if mount control
        is on. The longest wait at a meet point changes without a new
        connection. A change of only LIVE_FIELDS (the altitude limits, keep
        centred, tracking, sync, pointing model) keeps the connection."""
        self.max_wait_min = self._load_max_wait()
        new = self._load_settings()
        if new == self.settings:
            return
        if new.only_live_fields_differ(self.settings):
            logger.info(
                "Mount altitude limits: %s to %s, override %s, keep centred %s, "
                "tracking %s, sync %s, pointing model %s",
                new.min_alt,
                new.max_alt,
                new.limit_override,
                new.recenter,
                new.tracking,
                new.sync,
                new.pointing_model,
            )
            old, self.settings = self.settings, new
            limit_changed = (new.min_alt, new.limit_override) != (
                old.min_alt,
                old.limit_override,
            )
            if limit_changed and self.mount_connected():
                self.write_altitude_limit()
            if new.tracking != old.tracking:
                self.tracking_setting_changed()
            if new.pointing_model != old.pointing_model:
                if old.pointing_model == MODEL_PIFINDER:
                    self._restore_driver_math()
                self.pointing_model_setting_changed()
            elif new.sync != old.sync:
                self.sync_setting_changed()
            return
        old = self.settings
        logger.info("Mount settings changed: %s", new)
        # PiFinder does not control the mount after the disconnect, so a
        # move or a slew stops now.
        if self._motion_started is not None:
            self._stop_motion()
        if self.slew_active():
            self.stop_mount()
        self._reset_tracking_rate()
        if self.device is not None or self.client.is_connected():
            self.disconnect_mount()
        self.device = None
        self._slewing = False
        self._stale_busy = False
        self._auto_reconnect = False
        self._last_error = ""
        if not new.enabled or (new.model, new.setup) != (old.model, old.setup):
            indi_drivers.stop_driver()
            self.rate_signs.reset()
            self._normal_period_ms = DEFAULT_PERIOD_MS
        self.settings = new
        if (new.enabled, new.usb_port) != (old.enabled, old.usb_port):
            self.apply_service()
        self.client = self._new_client()
        self._last_synced_location = None
        if new.enabled:
            self.state = MountControlPhases.MOUNT_INIT_TELESCOPE
            self.notify(_("Mount settings applied"))
        else:
            self.state = MountControlPhases.MOUNT_UNKNOWN
            self.notify(_("Mount control off"))

    #
    # INDI events (reader thread of the client)
    #

    def _on_property(
        self,
        event: str,
        device: str,
        name: Optional[str],
        prop: Optional[IndiProperty],
    ) -> None:
        if event == "disconnected" or (
            event == "del" and name is None and device == self.device
        ):
            logger.warning("Lost the connection: %s %s", event, device)
            self._connection_lost = True
            return
        if device != self.device or name != POSITION or prop is None:
            return
        if event not in ("def", "set"):
            return
        position = self._position_in(prop)
        if position is not None:
            self._mount_current_position(*position, prop.state)

    @staticmethod
    def _position_in(prop: Optional[IndiProperty]) -> Optional[tuple[float, float]]:
        """The RA and Dec (JNow degrees) of the position property. None for
        0/0: the driver did not read the mount yet."""
        if prop is None:
            return None
        ra_hours = prop.elements.get("RA")
        dec_deg = prop.elements.get("DEC")
        if not isinstance(ra_hours, float) or not isinstance(dec_deg, float):
            return None
        if ra_hours == 0.0 and dec_deg == 0.0:
            return None
        return ra_hours * 15.0, dec_deg

    def _mount_current_position(
        self, ra_deg: float, dec_deg: float, state: str = "Ok"
    ) -> None:
        self.current_ra = ra_deg
        self.current_dec = dec_deg
        self.current_time = time.monotonic()
        self.mount_current_position(ra_deg, dec_deg)
        if not self._slewing or self._slew_failed is not None:
            return
        if state == "Busy":
            self._slew_busy_seen = True
            self._possible_end = None
            moved_from = self._slew_moved[0]
            if (
                moved_from is None
                or angular_distance(ra_deg, dec_deg, *moved_from) > STILL_DEG
            ):
                self._slew_moved = ((ra_deg, dec_deg), self.current_time)
            return
        if (
            state != "Alert"
            and (not self._slew_busy_seen or self._abort_before_slew)
            and time.monotonic() - self._slew_start < SLEW_START_GRACE_S
        ):
            # Not this goto's end yet, for example the reply to a sync, or
            # the abort of an old slew that the driver did not end. An
            # Alert is the driver's refusal of the goto: it ends at once.
            if self._abort_before_slew:
                self._possible_end = (ra_deg, dec_deg)
            return
        if state == "Alert":
            # The driver gives the reason only as a message. ERROR, so that
            # the default log keeps it.
            messages = new_messages(
                self._slew_messages_before, self.client.messages(self.device or "")
            )
            logger.error("Goto failed: the mount reports Alert")
            for message in messages:
                logger.error("Driver message: %s", message)
            reason = goto_refusal(messages)
            self._slew_failed = _(reason) if reason else _("Goto failed!")
            return
        self._end_slew(ra_deg, dec_deg)

    def _end_slew(self, ra_deg: float, dec_deg: float) -> None:
        """The slew ended at this position: at its target, or interrupted."""
        if self._slew_target is not None:
            off = angular_distance(ra_deg, dec_deg, *self._slew_target)
            if off > GOTO_END_TOLERANCE_DEG:
                logger.warning("Slew ended %.2f° from its target: interrupted", off)
                self._slew_failed = _("Goto interrupted")
                self._slew_interrupted = True
                return
        self._slewing = False
        logger.info(
            "Target reached: RA=%.4f°, Dec=%.4f° (target RA=%s, Dec=%s)",
            ra_deg,
            dec_deg,
            self._target_ra,
            self._target_dec,
        )
        self.mount_target_reached()

    #
    # Helpers
    #

    def _find_telescope(self, preferred: str) -> Optional[str]:
        """The device with the telescope interface, the preferred name first."""
        devices = self.client.devices()
        if preferred in devices:
            interface = self.client.device_interface(preferred)
            if interface is not None and interface & TELESCOPE_INTERFACE:
                return preferred
        for device in devices:
            interface = self.client.device_interface(device)
            if interface is not None and interface & TELESCOPE_INTERFACE:
                return device
        return None

    def _wait(self, predicate: Callable[[], bool], timeout: float) -> bool:
        """client.wait_for in short slices. Raise InitInterrupted when a
        STOP, an exit or a settings change waits."""
        end = time.monotonic() + timeout
        while True:
            left = max(0.0, end - time.monotonic())
            if self.client.wait_for(predicate, min(left, WAIT_SLICE_S)):
                return True
            if self.interrupt_requested():
                raise InitInterrupted
            if left <= WAIT_SLICE_S:
                return False

    def _wait_property(self, name: str, timeout: float) -> Optional[IndiProperty]:
        device = self.device or ""
        if not self._wait(
            lambda: self.client.get_property(device, name) is not None, timeout
        ):
            return None
        return self.client.get_property(device, name)

    def _is_driver_connected(self) -> bool:
        prop = self.client.get_property(self.device or "", "CONNECTION")
        return (
            prop is not None
            and prop.state == "Ok"
            and prop.elements.get("CONNECT") is True
        )

    def _connect_driver(self) -> bool:
        """Configure the link and connect. With the USB port "auto", try
        each possible port. The mount can have another device than the known
        one."""
        if not self._configure_connection():
            return False
        while not self._connect_port():
            if self._used_known_port:
                self._used_known_port = False
                port = str(
                    self.client.get_value(self.device or "", "DEVICE_PORT", "PORT")
                )
                self._other_ports = [
                    other
                    for other in self.port_search.find(self._check_interrupt)
                    if os.path.realpath(other) != os.path.realpath(port)
                ]
            if not self._other_ports:
                self.warn(_("Mount not found"))
                return False
            self.init_final = False
            port = self._other_ports.pop(0)
            logger.info("Try the next mount port: %s", port)
            mount_service.release_from_gpsd(os.path.realpath(port))
            self.client.set_text(self.device or "", "DEVICE_PORT", {"PORT": port})
        return True

    def _connect_port(self) -> bool:
        """Send CONNECT and wait for this attempt's reply.

        Before this attempt, CONNECTION can be Alert (previous failed connect)
        or Ok with CONNECT=Off (previous clean disconnect). The wait ends at
        Ok+CONNECT=On, or at an Alert that the driver sent after the CONNECT
        of this attempt. A driver that opens the port without a Busy state
        sends its reply only at the end. When the driver says that another
        process has the port, the CONNECT is sent again for up to
        port_busy_wait_s.
        """
        start = time.monotonic()
        busy_end = start + self.port_busy_wait_s
        busy_since: Optional[float] = None
        port = self.client.get_value(self.device or "", "DEVICE_PORT", "PORT")
        messages_at_start = self.client.messages(self.device or "")
        while True:
            messages_before = self.client.messages(self.device or "")
            if self._send_connect():
                if busy_since is not None:
                    # ERROR, so that the default log keeps the time that
                    # the port was busy.
                    logger.error(
                        "Mount port %s was busy, connected after %.0f s",
                        port,
                        time.monotonic() - start,
                    )
                return True
            message = self._last_driver_message()
            new_message = self.client.messages(self.device or "") != messages_before
            busy = new_message and PORT_BUSY_TEXT in message
            if not busy:
                break
            if time.monotonic() >= busy_end:
                logger.error(
                    "Mount port %s still busy after %.0f s. %s",
                    port,
                    time.monotonic() - start,
                    port_users(str(port)),
                )
                self.init_final = True
                break
            if busy_since is None:
                busy_since = time.monotonic()
                logger.error(
                    "Mount port %s is busy, connect again for up to %.0f s. %s",
                    port,
                    self.port_busy_wait_s,
                    port_users(str(port)),
                )
            self._pause(PORT_BUSY_RETRY_S)
        logger.error("Mount did not connect on %s: %s", self.where(), message)
        for line in new_messages(
            messages_at_start, self.client.messages(self.device or "")
        ):
            logger.error("Driver message: %s", line)
        return False

    def _send_connect(self) -> bool:
        """Send CONNECT and wait for the reply of the driver. True when the
        driver is connected."""
        before = self.client.get_property(self.device or "", "CONNECTION")
        updates_before = before.updates if before is not None else 0
        if not self._set_switch("CONNECTION", "CONNECT"):
            return False

        def finished() -> bool:
            prop = self.client.get_property(self.device or "", "CONNECTION")
            if prop is None:
                return False
            if prop.state == "Ok" and prop.elements.get("CONNECT") is True:
                return True
            return prop.state == "Alert" and prop.updates != updates_before

        if self._wait(finished, CONNECT_TIMEOUT_S) and not self._is_driver_connected():
            self._wait(self._is_driver_connected, CONNECT_ALERT_GRACE_S)
        return self._is_driver_connected()

    def _pause(self, seconds: float) -> None:
        """Wait in slices. Raise InitInterrupted when a STOP, an exit or a
        settings change waits."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            time.sleep(min(WAIT_SLICE_S, max(0.0, end - time.monotonic())))
            if self.interrupt_requested():
                raise InitInterrupted

    def _last_driver_message(self) -> str:
        """The last message of the driver, for the log: the driver gives
        the reason of a failed connect only as a message."""
        messages = self.client.messages(self.device or "")
        return messages[-1] if messages else "no message from the driver"

    def _has(self, name: str) -> bool:
        return self.device is not None and (
            self.client.get_property(self.device, name) is not None
        )

    def _switch_on(self, name: str, element: str) -> bool:
        return self.client.get_value(self.device or "", name, element) is True

    def _set_switch(self, name: str, element: str) -> bool:
        return self.device is not None and self.client.set_switch(
            self.device, name, element
        )

    def _set_number(self, name: str, values: dict[str, float]) -> bool:
        return self.device is not None and self.client.set_number(
            self.device, name, values
        )

    def _configure_connection(self) -> bool:
        """Set the connection of the driver before CONNECT: the serial port
        and speed for USB, or the network address for WiFi. A driver
        without these properties keeps its own settings. The port "auto"
        becomes the USB serial device of the mount (_wait_for_port), at
        each connect."""
        assert self.device is not None
        self._other_ports = []
        self._used_known_port = False
        # The driver defines its connection properties a moment after
        # DRIVER_INFO. Drivers without a connection plugin have none.
        self._wait_property("CONNECTION_MODE", CONNECTION_MODE_WAIT_S)
        if self.connection == "wifi":
            return self._configure_network()
        serial = (
            self.client.get_value(self.device, "CONNECTION_MODE", "CONNECTION_SERIAL")
            is not None
        )
        if serial:
            self._set_switch("CONNECTION_MODE", "CONNECTION_SERIAL")
        # The simulator has a port property but no real port: with "auto"
        # it keeps its own value.
        simulated = self.settings.usb_port is None
        if serial or not simulated:
            # Without the wait, a new driver can get the CONNECT before its
            # port settings, and it then connects with the port and speed
            # that it saved.
            self._wait_property("DEVICE_PORT", PORT_PROPERTY_WAIT_S)
            self._wait_property("DEVICE_BAUD_RATE", PORT_PROPERTY_WAIT_S)
        if self._has("DEVICE_PORT") and not (simulated and self.port == AUTO_PORT):
            port = self._wait_for_port()
            if port is None:
                logger.error("No USB serial device for the port %s", self.port)
                self.warn(_("Mount not found"))
                return False
            logger.info("Mount port: %s", port)
            self.client.set_text(self.device, "DEVICE_PORT", {"PORT": port})
            # PiFinder searches the ports. The search of the driver also
            # sends commands to a GPS.
            if self._has("DEVICE_AUTO_SEARCH"):
                self._set_switch("DEVICE_AUTO_SEARCH", "INDI_DISABLED")
        baud = str(self.baud)
        if self.client.get_value(self.device, "DEVICE_BAUD_RATE", baud) is not None:
            self._set_switch("DEVICE_BAUD_RATE", baud)
        return True

    #
    # Nexus DSC (nexus.py)
    #

    def _is_nexus(self) -> bool:
        return self.settings.model == indi_drivers.NEXUS

    def _nexus_link(self) -> nexus.NexusLink:
        host, port = split_address(self.address)
        default_host, default_port = split_address(indi_drivers.NEXUS_ADDRESS)
        return nexus.NexusLink(host or default_host, int(port or default_port))

    def _nexus_ready(self) -> bool:
        """False for a Nexus that is not aligned: the driver does not connect
        before the alignment. A goto would go to a wrong place, and the first
        automatic sync would be one of the two syncs of the alignment."""
        if not self._is_nexus():
            return True
        if self.connection != "wifi":
            self._last_error = _("Nexus needs WiFi")
            self.init_final = True
            return False
        try:
            with self._nexus_link() as link:
                aligned = link.aligned()
        except OSError as e:
            logger.error("No connection to the Nexus at %s: %s", self.address, e)
            self._last_error = _("Mount not found")
            return False
        self._nexus_unaligned = aligned is False
        if self._nexus_unaligned:
            self._last_error = _("Align the Nexus")
            self.init_final = True
            return False
        return True

    def _connect_aligned_nexus(self) -> None:
        """Connect when the user aligned the Nexus with its own menu."""
        now = time.monotonic()
        if (
            not self._nexus_unaligned
            or self.state != MountControlPhases.MOUNT_UNKNOWN
            or not self._is_nexus()
            or not self.settings.enabled
            or now - self._nexus_asked < nexus.ASK_PERIOD_S
        ):
            return
        try:
            with self._nexus_link() as link:
                aligned = link.aligned()
        except OSError as e:
            # The user can restart the Nexus to align it again.
            logger.debug("No answer from the Nexus: %s", e)
            aligned = False
        self._nexus_asked = time.monotonic()
        if aligned:
            logger.info("The Nexus is aligned now")
            self._nexus_unaligned = False
            self.state = MountControlPhases.MOUNT_INIT_TELESCOPE

    def start_nexus_align(self) -> None:
        """Disconnect the driver and start the alignment. The telescope moves
        only by hand."""
        location = self.site.location()
        if not self.settings.enabled:
            self.warn(_("Mount control off"))
        elif not self._is_nexus():
            super().start_nexus_align()
        elif self.connection != "wifi":
            self.warn(_("Nexus needs WiFi"))
        elif self.slew_active():
            self.warn(_("Mount slewing: wait"))
        elif location is None or not location.lock:
            self.warn(_("No location"))
        elif self.site.datetime() is None:
            self.warn(_("No time"))
        else:
            logger.info("Nexus alignment starts")
            self.disconnect_mount()
            self.device = None
            self._auto_reconnect = False
            self._last_error = ""
            self._nexus_places = []
            self._nexus_align = NexusAlign(BUILD_RUNNING, 1)
            self.state = MountControlPhases.MOUNT_NEXUS_ALIGN

    def nexus_align_status(self) -> Optional[NexusAlign]:
        align = self._nexus_align
        if (
            align is not None
            and align.state == BUILD_RUNNING
            and self.state != MountControlPhases.MOUNT_NEXUS_ALIGN
        ):
            # A command ended it.
            self._nexus_align = align = replace(align, state=BUILD_STOPPED)
        return align

    def nexus_align(self) -> Iterator[None]:
        """Sync the Nexus to a plate solve at each place, until it is aligned.
        Then connect the driver."""
        try:
            reason, confirmed = yield from self._align_nexus()
        except OSError as e:
            logger.error("No connection to the Nexus at %s: %s", self.address, e)
            reason, confirmed = _("Mount not found"), False
        places = len(self._nexus_places)
        self._nexus_align = NexusAlign(
            BUILD_FAILED if reason else BUILD_DONE,
            places,
            confirmed=confirmed,
            reason=reason,
        )
        self.events.add("nexus_align", places=places, reason=reason or None)
        if reason:
            self.warn(reason)
            self.state = MountControlPhases.MOUNT_UNKNOWN
        else:
            logger.info("Nexus aligned after %d syncs", places)
            self.state = MountControlPhases.MOUNT_INIT_TELESCOPE

    def _align_nexus(self) -> Generator[None, None, tuple[str, bool]]:
        """Returns why the alignment failed, or "", and if the Nexus told that
        it is aligned."""
        # The driver can need a moment to close its connection.
        yield from self._yield_for(nexus.SETTLE_S)
        with self._nexus_link() as link:
            aligned = link.aligned()
        if aligned:
            return "", True
        # After a stop or a failure, the user can align on the Nexus itself.
        self._nexus_unaligned = aligned is False
        places = self._nexus_places
        while True:
            place = yield from self._next_nexus_place()
            with self._nexus_link() as link:
                if not link.sync(place.ra, place.dec):
                    return _("Nexus refused sync"), False
            places.append(place)
            logger.info("Nexus sync %d", len(places))
            yield from self._yield_for(nexus.SETTLE_S)
            with self._nexus_link() as link:
                aligned = link.aligned()
            if aligned or (aligned is None and len(places) >= nexus.NORMAL_PLACES):
                return "", bool(aligned)
            if len(places) >= nexus.MAX_PLACES:
                return _("Check Align Method"), False

    def _next_nexus_place(self) -> Generator[None, None, nexus.Place]:
        """Wait until the telescope stands still at a good place: two plate
        solves in a row at the same position. The status tells what the
        alignment waits for."""
        places = self._nexus_places
        started = time.monotonic()
        last: Optional[tuple[float, float, float]] = None
        wait, azimuth = WAIT_SOLVE, 0.0
        while True:
            self._nexus_align = NexusAlign(
                BUILD_RUNNING, len(places) + 1, wait, round(azimuth)
            )
            yield
            solve = self.latest_solve()
            if solve is None or solve[2] <= started or solve == last:
                seen = started if last is None else last[2]
                if time.monotonic() - seen > GOTO_SYNC_MAX_AGE_S:
                    wait = WAIT_SOLVE
                continue
            ra, dec, _solve_time = solve
            still = last is not None and angular_distance(ra, dec, *last[:2]) < REST_DEG
            last = solve
            altaz = self.altaz_deg(ra, dec)
            if altaz is None or altaz[1] is None:
                continue
            place = nexus.Place(ra, dec, altaz[0], altaz[1])
            azimuth = nexus.azimuth_from(places, place)
            if place.alt > nexus.MAX_ALTITUDE_DEG:
                wait = WAIT_LOWER
            elif not nexus.far_enough(places, place):
                wait = WAIT_PUSH
            elif not still:
                wait = WAIT_STILL
            else:
                return place

    @staticmethod
    def _yield_for(seconds: float) -> Iterator[None]:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            yield

    def _wait_for_port(self) -> Optional[str]:
        """The serial port of this connect. Wait up to port_wait_s until the
        port exists and PiFinder can open it. At the end of the wait, return
        the port also when it cannot open: the driver then reports why.

        A port that the user selected is the only port. For "auto", the
        mount device of an earlier connect comes first. If it does not
        appear in this time, search the other devices, for example for a
        new USB adapter. None when the search finds no port."""
        known = self._known_port()
        end = time.monotonic() + self.port_wait_s
        waiting = False
        while True:
            last = time.monotonic() >= end
            port = known.find() if known is not None else None
            self._used_known_port = port is not None
            if self.port != AUTO_PORT:
                port = self.port
            elif port is None and (known is None or last):
                port = self._search_port()
            if port is not None and (last or os.access(port, os.R_OK | os.W_OK)):
                return port
            if last:
                return None
            if not waiting:
                logger.info("Waiting for the mount port %s", self.port)
                waiting = True
            time.sleep(WAIT_SLICE_S)
            self._check_interrupt()

    def _check_interrupt(self) -> None:
        if self.interrupt_requested():
            raise InitInterrupted

    def _search_port(self) -> Optional[str]:
        """The best port of the search (port_search.py), and gpsd closes it.
        _other_ports gets the other ports."""
        ports = self.port_search.find(self._check_interrupt)
        self._other_ports = ports[1:]
        if not ports:
            return None
        mount_service.release_from_gpsd(os.path.realpath(ports[0]))
        return ports[0]

    def _configure_network(self) -> bool:
        assert self.device is not None
        if (
            self.client.get_value(self.device, "CONNECTION_MODE", "CONNECTION_TCP")
            is None
        ):
            logger.error("Driver of %s has no network connection", self.device)
            self.warn(_("No WiFi in driver"))
            return False
        self._set_switch("CONNECTION_MODE", "CONNECTION_TCP")
        host, port = split_address(self.address)
        values = {}
        if host:
            values["ADDRESS"] = host
        if port:
            values["PORT"] = port
        if values:
            # The TCP connection defines DEVICE_ADDRESS when it is the mode.
            if self._wait_property("DEVICE_ADDRESS", 5.0) is None:
                logger.error("Driver of %s has no DEVICE_ADDRESS", self.device)
                return False
            self.client.set_text(self.device, "DEVICE_ADDRESS", values)
        return True

    #
    # MountControlBase
    #

    def init_mount(
        self,
        solve_ra_deg: Optional[float] = None,
        solve_dec_deg: Optional[float] = None,
    ) -> bool:
        """Start the driver, connect the mount, sync location and time,
        apply the tracking setting (apply_tracking), and sync to the solve
        if one is given. A parked mount stays parked, with no tracking and
        no sync: only the unpark command unparks. A STOP, an exit or a
        settings change ends it early (init_interrupted)."""
        try:
            ok = self._init_mount(solve_ra_deg, solve_dec_deg)
        except InitInterrupted:
            self.init_interrupted = True
            ok = False
        if not ok and not self._switch_on("CONNECTION", "CONNECT"):
            self.device = None
        if ok or self.init_interrupted:
            self._auto_reconnect = False
        return ok

    def _init_mount(
        self, solve_ra_deg: Optional[float], solve_dec_deg: Optional[float]
    ) -> bool:
        if not self.settings.enabled:
            return False
        model = indi_drivers.find_model(self.model_label)
        if model is None:
            logger.error("Unknown mount model %r", self.model_label)
            self.warn(_("Select a mount"))
            return False
        if self.settings.setup not in indi_drivers.SETUPS:
            logger.error("The setup of the mount is not set")
            # TRANSLATORS: two lines, at most 18 characters each (128 px).
            # "Mount setup" is the menu item with this setting.
            self._last_error = _("Select\nMount setup")
            self.init_final = True
            return False
        model = indi_drivers.model_for_setup(model, self.settings.setup)
        if model is None:
            logger.error("No driver for the setup %s", self.settings.setup)
            self._last_error = _("No driver for\nthis setup")
            self.init_final = True
            return False
        if not indi_drivers.start_driver(model):
            self.warn(_("No INDI server"))
            return False
        if not self.client.is_connected() and not self.client.connect():
            logger.error(
                "Cannot connect to indiserver at %s:%s",
                self.client.host,
                self.client.port,
            )
            self._last_error = _("No INDI server")
            return False

        found: list[str] = []

        def telescope_found() -> bool:
            device = self._find_telescope(model.device_name)
            if device is not None:
                found.append(device)
            return device is not None

        self._wait(telescope_found, DEVICE_TIMEOUT_S)
        if not found:
            # The running-driver record can be stale, for example when
            # indiserver gave up on a crashing driver. Start it again.
            logger.warning("No telescope device, starting %s again", model.driver)
            indi_drivers.stop_driver()
            if indi_drivers.start_driver(model):
                self._wait(telescope_found, DEVICE_TIMEOUT_S)
        if not found:
            logger.error("No telescope device from driver %s", model.driver)
            self._last_error = _("Driver failed")
            return False
        self.device = found[0]
        self._connection_lost = False
        logger.info("Telescope device: %s, %s", self.device, self.settings.setup)
        self.rate_signs.load(self.model_key())
        self.motion_signs.load(self.model_key())

        connects = not self._switch_on("CONNECTION", "CONNECT")
        if connects and not (self._nexus_ready() and self._connect_driver()):
            return False
        if self._wait_property(POSITION, 5.0) is None:
            logger.error("Mount has no %s", POSITION)
            self._last_error = _("Mount not ready")
            return False
        logger.info("Telescope %s connected", self.device)
        self._remember_port()
        # A continuous move can still run, for example when PiFinder ended
        # during a held arrow. Check now and again after the remaining
        # properties arrive.
        self._stop_active_motion_switches()
        self.check_report_period()

        # The driver defines the location and time properties a moment
        # after the connection. Without a wait, the first send fails and the
        # first goto and sync use the driver's own location.
        if self._wait_property("GEOGRAPHIC_COORD", LOCATION_PROPERTY_WAIT_S) is None:
            logger.warning("Mount has no GEOGRAPHIC_COORD")
        self._wait_property("TIME_UTC", TIME_PROPERTY_WAIT_S)
        # The driver reads the details of the mount, such as a fork or a German
        # mount, before the first position.
        if connects and not self._wait(
            lambda: self._updates(POSITION) > 0, FIRST_POSITION_WAIT_S
        ):
            logger.warning("The driver sent no position after the connection")
        self._stop_active_motion_switches()
        # A new connection: the driver can have any location and time.
        self._last_synced_location = None
        self._last_synced_time = None
        self._kept_points = 0
        self._custom_refused = False
        # Some drivers stop a slew when the location changes. The periodic
        # task sends it when the mount stands still.
        if not self.slew_active():
            before = self._updates("GEOGRAPHIC_COORD")
            sent = self.sync_mount_location_and_time()
            if connects:
                if sent:
                    self._wait_update("GEOGRAPHIC_COORD", before)
                before = self._updates(POSITION)
                if not self._wait_update(POSITION, before):
                    logger.warning("The driver sent no position after the connection")

        self._model_stored = None
        slew_rates = self.client.get_property(self.device, "TELESCOPE_SLEW_RATE")
        self.available_slew_rates = list(slew_rates.elements) if slew_rates else []
        self.slew_rate_labels = dict(slew_rates.element_labels) if slew_rates else {}
        self.write_altitude_limit()

        # The INDI alignment subsystem stays on: drivers such as the AZ-GTi
        # driver and the newer telescope simulator do a sync through it. Only
        # the PiFinder model deletes its points (clear_sync_points).

        if self.mount_parked():
            logger.info("Mount is parked: it stays parked")
            return True
        if not self._auto_reconnect:
            self.apply_tracking()

        if (
            solve_ra_deg is not None
            and solve_dec_deg is not None
            and self.sync_enabled()
        ):
            if not self.sync_mount(solve_ra_deg, solve_dec_deg):
                logger.warning("Failed to sync mount to the solve during init")
        return True

    def tracking_enabled(self) -> bool:
        return self.settings.tracking

    def sync_enabled(self) -> bool:
        # A sync changes the zero points of the mount: a point model works
        # without syncs.
        # The mount takes a sync during an open alignment as a point, and does
        # not correct its position.
        return (
            self._syncs_wanted()
            and self._driver_can_sync()
            and not self._alignment_open
        )

    def _driver_can_sync(self) -> bool:
        """False for a driver without a sync, for example ServoCat. Only a
        connected driver shows this: before the connection it is True."""
        prop = self.client.get_property(self.device or "", "ON_COORD_SET")
        return prop is None or "SYNC" in prop.elements

    def _syncs_wanted(self) -> bool:
        return self.settings.sync and self.settings.sync_used

    def _check_alignment(self) -> None:
        """Note if the mount has an open alignment. PiFinder then uses its
        pointing offset in place of syncs."""
        adapter = mount_model.find_adapter(self.client, self.device)
        is_open = adapter is not None and adapter.is_open()
        if is_open == self._alignment_open:
            return
        self._alignment_open = is_open
        logger.info("Mount alignment %s", "open: no syncs" if is_open else "closed")
        if self._syncs_wanted():
            self.sync_setting_changed()

    def pointing_model_enabled(self) -> bool:
        return self.settings.pointing_model == MODEL_PIFINDER

    def sync_zero_points(self, ra_deg: float, dec_deg: float) -> bool:
        if self._alignment_open or self.device is None:
            return False
        if self._alignment_points() is None:
            return self._sync_and_wait(ra_deg, dec_deg)
        with self._tracking_paused():
            frame = self._mount_frame()
            place = frame.from_radec(ra_deg, dec_deg) if frame is not None else None
            if self._alignment_points() and not self._delete_points():
                return False
            if place is not None and not self._correct_altitude(place[1]):
                return False
            if not self._use_built_in_math():
                return False
            if place is not None:
                # The mount stood still, and the sky moved.
                ra_deg, dec_deg = self._to_radec(*place)
            return self._sync_and_wait(ra_deg, dec_deg)

    def _sync_and_wait(self, ra_deg: float, dec_deg: float) -> bool:
        """Sync the mount and wait until it reports the position."""

        def reported() -> Optional[tuple[float, float]]:
            return self._position_in(
                self.client.get_property(self.device or "", POSITION)
            )

        def taken() -> bool:
            now = reported()
            return now is not None and angular_distance(*now, ra_deg, dec_deg) < near

        before = reported()
        if before is None:
            return False
        near = max(angular_distance(*before, ra_deg, dec_deg) / 2.0, SYNC_NEAR_DEG)
        if not self.sync_mount(ra_deg, dec_deg):
            return False
        if self.client.wait_for(taken, ZERO_SYNC_WAIT_S):
            return True
        # sync_mount sets the position of the sync before the mount reports it.
        self.current_ra, self.current_dec = reported() or before
        return False

    @contextmanager
    def _tracking_paused(self) -> Iterator[None]:
        """Stop the tracking while the calculation of the driver changes. The
        driver tracks the sky position that it reported at the start of the
        tracking. With another calculation, the mount moves to that position."""

        def tracks() -> bool:
            return self._switch_on("TELESCOPE_TRACK_STATE", "TRACK_ON")

        if not tracks():
            yield
            return
        self.set_tracking(False)
        self.client.wait_for(lambda: not tracks(), POINTSET_WAIT_S)
        try:
            yield
        finally:
            self._wait_update(POSITION, self._updates(POSITION))
            self.set_tracking(True)
            self.client.wait_for(tracks, POINTSET_WAIT_S)

    def _correct_altitude(self, alt_deg: float) -> bool:
        """Set the altitude in a driver that makes alignment points. The driver
        has no points at this time, and the mount stands still. False when the
        driver did not take the altitude."""
        frame = self._mount_frame()
        if self.device is None or frame is None or self.current_ra is None:
            return True
        assert self.current_dec is not None
        by_deg = alt_deg - frame.from_radec(self.current_ra, self.current_dec)[1]
        parked_sync = ParkedSync(self.client, self.device)
        if abs(by_deg) < SYNC_NEAR_DEG or not parked_sync.available():
            return True
        done = parked_sync.raise_altitude(by_deg, self._to_radec)
        self._wait_update(POSITION, self._updates(POSITION))
        return done

    def _to_radec(self, az: float, alt: float) -> tuple[float, float]:
        """The RA and Dec of a place in the frame of the mount axes now."""
        frame = self._mount_frame()
        assert frame is not None
        return frame.to_radec(az, alt)

    def sync_corrects_altitude(self) -> bool:
        # The built-in calculation makes a sync point into a matrix. A point
        # with another azimuth turns the sky. A point with another altitude
        # also bends it. ParkedSync corrects the altitude without a point.
        return self._alignment_points() is None or (
            self.device is not None and ParkedSync(self.client, self.device).available()
        )

    def clear_sync_points(self) -> int:
        points = self._alignment_points() or 0
        # One point with the built-in calculation is from sync_zero_points.
        own = 1 if self._switch_on(ALIGNMENT_MATH, MATH_BUILT_IN) else 0
        if points <= max(own, self._kept_points) or self.slew_active():
            return 0
        if self._delete_points():
            return points
        logger.warning("The driver did not delete its %d sync points", points)
        self._kept_points = points
        return 0

    def _updates(self, name: str) -> int:
        """How many times the driver sent this property."""
        prop = self.client.get_property(self.device or "", name)
        return prop.updates if prop is not None else 0

    def _wait_update(self, name: str, before: int) -> bool:
        return self.client.wait_for(
            lambda: self._updates(name) != before, POINTSET_WAIT_S
        )

    def _start_math(self) -> bool:
        """The driver calculates with its present points. It does this by
        itself after a sync only."""
        before = self._updates(ALIGNMENT_MATH_START)
        return self._set_switch(
            ALIGNMENT_MATH_START, ALIGNMENT_MATH_START
        ) and self._wait_update(ALIGNMENT_MATH_START, before)

    def _delete_points(self) -> bool:
        """Delete all sync points in the driver, and wait for a position
        without them."""
        with self._tracking_paused():
            deleted = (
                self._set_switch(POINTSET_ACTION, "CLEAR")
                and self._set_switch(POINTSET_COMMIT, POINTSET_COMMIT)
                and self.client.wait_for(
                    lambda: self._alignment_points() == 0, POINTSET_WAIT_S
                )
                and self._start_math()
            )
            # The state of the switch at the start of the driver.
            self._set_switch(POINTSET_ACTION, "APPEND")
            if deleted:
                self._wait_update(POSITION, self._updates(POSITION))
                position = self._position_in(
                    self.client.get_property(self.device or "", POSITION)
                )
                if position is not None:
                    self.current_ra, self.current_dec = position
        return deleted

    def _use_built_in_math(self) -> bool:
        """Select the built-in calculation in the driver, before the sync of
        sync_zero_points. The driver has no points at this time, so its
        position does not change."""
        prop = self.client.get_property(self.device or "", ALIGNMENT_MATH)
        if prop is None:
            return False
        if self._switch_on(ALIGNMENT_MATH, MATH_BUILT_IN):
            return True
        self._driver_math = next(
            (name for name, on in prop.elements.items() if on), MATH_NEAREST
        )
        logger.info("Alignment calculation of the driver: %s", MATH_BUILT_IN)
        return self._select_math(MATH_BUILT_IN)

    def _select_math(self, element: str) -> bool:
        return (
            self._set_switch(ALIGNMENT_MATH, element)
            and self.client.wait_for(
                lambda: self._switch_on(ALIGNMENT_MATH, element), POINTSET_WAIT_S
            )
            and self._start_math()
        )

    def _restore_driver_math(self) -> None:
        """Undo sync_zero_points: delete its point and select the calculation
        of the driver again. The driver then calculates from the syncs of the
        solves."""
        if not self._switch_on(ALIGNMENT_MATH, MATH_BUILT_IN):
            return
        if self.slew_active():
            self.stop_mount()
        if self._alignment_points() == 1:
            self._delete_points()
        logger.info("Alignment calculation of the driver: %s", self._driver_math)
        self._select_math(self._driver_math)

    def model_build_fault(self) -> str:
        if self.settings.pointing_model != MODEL_MOUNT:
            return super().model_build_fault()
        if mount_model.find_adapter(self.client, self.device) is None:
            return _("Mount has no model")
        return ""

    def model_key(self) -> str:
        """The mount and its setup. The errors and the directions of the axes
        differ for each setup."""
        return f"{self.settings.model} {self.settings.setup}"

    def _build_model(self) -> Generator[None, None, None]:
        if self.settings.pointing_model != MODEL_MOUNT:
            yield from super()._build_model()
            return
        ready = yield from self._build_mount_model()
        self.state = MountControlPhases.MOUNT_TRACKING
        self._build_result = BUILD_DONE if ready else BUILD_FAILED
        if ready:
            self.notify(_("Model built"))
        else:
            self.warn(_("Model failed"))

    def _wait_step(
        self, done: Callable[[], bool], timeout: float
    ) -> Generator[None, None, bool]:
        """Wait in the mount loop until done() is True."""
        deadline = time.monotonic() + timeout
        while not done():
            if time.monotonic() > deadline:
                return False
            yield
        return True

    def _build_mount_model(self) -> Generator[None, None, bool]:
        """Build the model inside the mount (mount_model.py): sync the mount,
        go home, start the model, and sync one time at each place. Return True
        when the mount has all its points.

        These syncs are the only ones: with a point model, PiFinder does not
        sync the mount before a goto or in a refine round."""
        adapter = mount_model.find_adapter(self.client, self.device)
        first = yield from self._wait_build_solve()
        frame = self._mount_frame()
        self._model_store_at = None
        self._model_stored = None
        if adapter is None or first is None or frame is None:
            return self._build_fault(_("No solve"))
        # The mount goes to its true home only when its zero points are right.
        if not self.sync_mount(*first):
            return self._build_fault(_("Cannot sync mount!"))
        # Back to a zero offset: each goto gives the position of the sky.
        self._pointing_offset = (0.0, 0.0)
        self.notify(_("Going home"))
        self._last_motion = time.monotonic()
        if not adapter.go_home() or not (
            yield from self._wait_step(adapter.at_home, HOME_TIMEOUT_S)
        ):
            return self._build_fault(_("Mount not at home"))
        low, high = self._build_altitudes()
        german = self.mount_type() == "EQ_GEM"
        horizon = pointing_model.Frame(True, frame.lat, frame.lst)
        total = min(pointing_model.PLAN_POINTS, adapter.max_points())
        places = pointing_model.Places(
            horizon.from_radec(*first),
            frame,
            low,
            high,
            german,
            enough=total,
            start_counts=False,
            most=total,
        )
        if total < MOUNT_MODEL_MIN_POINTS or not adapter.start(total):
            logger.warning("OnStep model: %d points", total)
            return self._build_fault(_("Mount did not start"))
        if not (
            yield from self._wait_step(
                lambda: adapter.accepted(total) == 0, MODEL_REPLY_TIMEOUT_S
            )
        ):
            return self._build_fault(_("Mount did not start"))
        measured = 0
        last_place = None
        while (place := places.next()) is not None:
            solve = yield from self._build_place(places, place)
            if solve is None:
                continue
            if not (yield from self._add_mount_point(adapter, solve, measured, total)):
                return self._build_fault(_("Mount refused point"))
            measured += 1
            last_place = solve
        logger.info("OnStep model: %d points measured of %d", measured, total)
        if measured < MOUNT_MODEL_MIN_POINTS or last_place is None:
            # The alignment stays open: with its last points, the mount would
            # calculate a wrong model. See _check_alignment.
            return self._build_fault(_("Too few solves"))
        # The mount waits for the number of points of the start. More syncs
        # at the last place with a solve take the place of missing points.
        filled = measured
        if filled < total:
            yield from self._build_visit(*horizon.from_radec(*last_place))
        while filled < total:
            self._refine_after = time.monotonic()
            solve = yield from self._wait_build_solve()
            if solve is None:
                return self._build_fault(_("No solve"))
            if not (yield from self._add_mount_point(adapter, solve, filled, total)):
                return self._build_fault(_("Mount refused point"))
            filled += 1
        self._model_store_at = time.monotonic() + adapter.store_delay_s
        self._model_stored = False
        return True

    def _build_fault(self, reason: str) -> bool:
        """Keep the reason of a failed build for the status. Return False."""
        logger.warning("OnStep model: %s", reason)
        self._build_reason = reason
        return False

    def _mount_model_info(self) -> Optional[MountModelInfo]:
        if self.settings.pointing_model != MODEL_MOUNT:
            return None
        adapter = mount_model.find_adapter(self.client, self.device)
        if adapter is None:
            return MountModelInfo(MODEL_UNSUPPORTED)
        return replace(adapter.info(), stored=self._model_stored)

    def _add_mount_point(
        self,
        adapter: mount_model.OnStepModel,
        solve: Tuple[float, float],
        points: int,
        total: int,
    ) -> Generator[None, None, bool]:
        """Give the mount one point with a sync, and wait until it has it. No
        second sync: it could count as one more point."""
        if not self.sync_mount(*solve):
            return False
        accepted = yield from self._wait_step(
            lambda: adapter.accepted(total) == points + 1, MODEL_REPLY_TIMEOUT_S
        )
        if not accepted:
            logger.warning("OnStep model: the mount refused point %d", points + 1)
        return accepted

    def _store_mount_model(self) -> None:
        """Write a new model to the memory of the mount, some time after the
        build (OnStepModel.store_delay_s)."""
        if self._model_store_at is None or time.monotonic() < self._model_store_at:
            return
        self._model_store_at = None
        adapter = mount_model.find_adapter(self.client, self.device)
        if adapter is not None and adapter.store():
            self._model_stored = True
            logger.info("OnStep model: written to the memory of the mount")

    def can_set_tracking(self) -> bool:
        return self._has("TELESCOPE_TRACK_STATE")

    def send_tracking_setting(self) -> bool:
        """Turn tracking on or off as the tracking setting says. The custom
        rates of drift compensation and of a lunar or solar track rate end.
        A driver without TELESCOPE_TRACK_STATE keeps its own tracking.
        Return True if TELESCOPE_TRACK_STATE was sent."""
        self.restore_sidereal_tracking()
        self._custom_tracking = False
        self._last_drift = None
        return self.set_tracking(self.settings.tracking)

    def altitude_limit(self) -> Optional[float]:
        if not self.settings.enabled or self.settings.min_alt == MIN_ALT_OFF:
            return None
        return float(self.settings.min_alt)

    def max_altitude(self) -> Optional[float]:
        if not self.settings.enabled or self.settings.max_alt == MAX_ALT_OFF:
            return None
        return float(self.settings.max_alt)

    def mount_max_altitude(self) -> Optional[float]:
        if self.device is None:
            return None
        for name, element in UPPER_ALTITUDE_PROPERTIES:
            value = self.client.get_value(self.device, name, element)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return float(value)
        return None

    def write_altitude_limit(self) -> bool:
        """Write the altitude limit to the minimum altitude of the driver
        (ALTITUDE_LIMIT_PROPERTIES), when the override is on. The value is
        clamped to the range of the driver. A driver without such a
        property gets nothing. Return True if the limit was sent.

        PiFinder does not keep the old value of the mount: an override that
        goes off leaves the last value in the mount."""
        limit = self.altitude_limit()
        if self.device is None or not self.settings.limit_override or limit is None:
            return False
        for spec in ALTITUDE_LIMIT_PROPERTIES:
            prop = self.client.get_property(self.device, spec.name)
            if prop is None or spec.element not in prop.elements:
                continue
            value = max(spec.low, min(spec.high, limit))
            values = {spec.element: value}
            if spec.upper is not None:
                upper, fallback = spec.upper
                current = prop.elements.get(upper)
                if not isinstance(current, float) or current <= value:
                    values[upper] = fallback
            if spec.enable is not None and not self._switch_on(*spec.enable):
                self._set_switch(*spec.enable)
            ok = self._set_number(spec.name, values)
            logger.info("Mount altitude limit %s: %s (%s)", spec.name, values, ok)
            return ok
        logger.info("Driver of %s has no altitude limit to set", self.device)
        return False

    def can_park(self) -> bool:
        return self._has("TELESCOPE_PARK")

    def park_mount(self) -> bool:
        """Send the mount to its park position with TELESCOPE_PARK."""
        self._reset_tracking_rate()
        if not self._set_switch("TELESCOPE_PARK", "PARK"):
            logger.error("Failed to send park")
            return False
        self._slewing = False
        self._stale_busy = False
        return True

    def unpark_mount(self) -> bool:
        """Unpark the mount and apply the tracking setting
        (apply_tracking)."""
        if not self._set_switch("TELESCOPE_PARK", "UNPARK"):
            logger.error("Failed to send unpark")
            return False
        self.apply_tracking()
        return True

    def mount_parked(self) -> bool:
        """The PARK switch of the driver. It also shows a park from a hand
        controller."""
        return self.device is not None and self._switch_on("TELESCOPE_PARK", "PARK")

    def _stop_active_motion_switches(self) -> None:
        if self.device is None:
            return
        for name in ("TELESCOPE_MOTION_NS", "TELESCOPE_MOTION_WE"):
            prop = self.client.get_property(self.device, name)
            if prop is not None and any(v is True for v in prop.elements.values()):
                logger.warning("%s was on, stopping it", name)
                self.client.set_switch_off(self.device, name)

    def sync_mount(
        self, current_position_ra_deg: float, current_position_dec_deg: float
    ) -> bool:
        """Sync the mount to the position (JNow degrees). A sync never
        starts the tracking. With the tracking setting off, the tracking
        stops again: some drivers start it at a sync."""
        mount_ra, mount_dec = self.current_ra, self.current_dec
        sent = self._send_sync(current_position_ra_deg, current_position_dec_deg)
        self.events.add(
            "sync",
            ra=current_position_ra_deg,
            dec=current_position_dec_deg,
            mount_ra=mount_ra,
            mount_dec=mount_dec,
            sent=sent,
        )
        return sent

    def _send_sync(
        self, current_position_ra_deg: float, current_position_dec_deg: float
    ) -> bool:
        if self.device is None:
            logger.error("Telescope device not available for sync")
            return False
        if not self._set_switch("ON_COORD_SET", "SYNC"):
            return False
        ok = self._set_number(
            POSITION,
            {"RA": current_position_ra_deg / 15.0, "DEC": current_position_dec_deg},
        )
        # Back to goto-and-track for the next coordinate send.
        self._set_switch("ON_COORD_SET", "TRACK")
        if not ok:
            return False
        if not self.settings.tracking:
            self.set_tracking(False)
        self.mount_synced()
        logger.info(
            "Mount synced to RA=%.4f°, Dec=%.4f°",
            current_position_ra_deg,
            current_position_dec_deg,
        )
        self.current_ra = current_position_ra_deg
        self.current_dec = current_position_dec_deg
        return True

    def stop_mount(self) -> bool:
        if not self._set_switch("TELESCOPE_ABORT_MOTION", "ABORT"):
            logger.error("Failed to send abort motion")
            return False
        self._slewing = False
        logger.info("Mount stop command sent")
        self._reset_tracking_rate()
        self.mount_stopped()
        return True

    def _reset_tracking_rate(self) -> None:
        """Back to the sidereal rate after drift compensation: the custom
        rates belong to one target. The driver replies later, so the mode
        can still show TRACK_CUSTOM after the send: it then no longer
        counts as a body rate (reported_track_rate)."""
        if self._custom_tracking and self.device is not None:
            self._set_switch("TELESCOPE_TRACK_MODE", "TRACK_SIDEREAL")
            self._body_custom_rate = None
        self._custom_tracking = False
        self._last_drift = None

    def mount_connected(self) -> bool:
        return (
            self.device is not None
            and self.client.is_connected()
            and self._switch_on("CONNECTION", "CONNECT")
        )

    def _driver_disconnected(self) -> bool:
        """True when the driver reports that it has no connection to the
        mount (CONNECTION.CONNECT is off), for example after a pulled cable
        or a mount without power. indiserver and the device stay."""
        return (
            self.device is not None
            and self.client.is_connected()
            and self.client.get_value(self.device, "CONNECTION", "CONNECT") is False
        )

    def check_connection(self) -> None:
        """After a lost connection (indiserver or the driver restarted, or
        the driver lost the mount), connect again without starting
        tracking. The status does not show the old phase."""
        if not self._connection_lost and not self._driver_disconnected():
            return
        self._connection_lost = False
        if self.state in (
            MountControlPhases.MOUNT_UNKNOWN,
            MountControlPhases.MOUNT_INIT_TELESCOPE,
        ):
            return
        logger.warning("Connection to the mount lost, connecting again")
        self.events.add("disconnect")
        self.warn(_("Mount connection lost"))
        self.device = None
        self._slewing = False
        self._stale_busy = False
        self._motion_started = None
        self._custom_tracking = False
        self._last_drift = None
        self.client.disconnect()
        self._connection_lost = False
        self._auto_reconnect = True
        self.state = MountControlPhases.MOUNT_INIT_TELESCOPE

    def _check_silent_end(self) -> None:
        if not self._slewing or self._slew_failed is not None:
            return
        possible_end = self._possible_end
        if possible_end is not None:
            if time.monotonic() - self._slew_start >= SLEW_START_GRACE_S:
                self._possible_end = None
                self._end_slew(*possible_end)
            return
        position, moved_at = self._slew_moved
        if (
            position is None
            or self._slew_target is None
            or time.monotonic() - moved_at < STILL_END_S
        ):
            return
        off = angular_distance(*position, *self._slew_target)
        if off > GOTO_END_TOLERANCE_DEG and (
            self.state != MountControlPhases.MOUNT_MODEL_BUILD
            or time.monotonic() - moved_at < BUILD_STILL_END_S
        ):
            return
        logger.warning(
            "The mount stands still %.2f° from its target and reports Busy: "
            "the slew ended",
            off,
        )
        self._stale_busy = True
        self._end_slew(*position)

    def check_slew_end(self) -> None:
        """End a goto that failed. The reader thread only stores the
        failure, and the goto stays active until this runs: the phase
        changes in the thread of the mount loop only.

        Also end a goto whose mount stands still near its target while the
        driver reports Busy. This check needs the clock: a driver sends no
        report while the position does not change."""
        self._check_silent_end()
        warning, self._slew_failed = self._slew_failed, None
        if warning is None or not self._slewing:
            return
        self._slewing = False
        if self.state == MountControlPhases.MOUNT_MODEL_BUILD:
            # The build goes on with its next point.
            logger.warning("Pointing model: goto failed: %s", warning)
            self.events.add("fault", text=warning)
            self._build_goto_failed = True
            self._build_goto_interrupted = self._slew_interrupted
            return
        self.warn(warning)
        self.mount_stopped()

    def on_manual_init(self) -> None:
        self._auto_reconnect = False

    def check_report_period(self) -> None:
        """The fast period never stays after the move. The period that the
        driver reports counts: a fast one that stayed, for example because a
        send failed or PiFinder crashed, is set back in the next pass or at
        the next connection."""
        period = self.client.get_value(self.device or "", REPORT_PERIOD, PERIOD_MS)
        if not isinstance(period, float):
            return
        if period != FAST_PERIOD_MS:
            self._normal_period_ms = period
        fast = self._near_limit and self._normal_period_ms > FAST_PERIOD_MS
        wanted = FAST_PERIOD_MS if fast else self._normal_period_ms
        if period != wanted:
            self._send_report_period(wanted)

    def _send_report_period(self, wanted: float) -> None:
        sent, sent_at = self._period_sent
        now = time.monotonic()
        if sent == wanted and now - sent_at < PERIOD_RETRY_S:
            return
        logger.info("Report period of the mount: %.0f ms", wanted)
        self._period_sent = (wanted, now)
        self._set_number(REPORT_PERIOD, {PERIOD_MS: wanted})

    def _end_fast_reports(self) -> None:
        """Set the normal report period before the connection ends. The driver
        possibly did not report the fast one yet."""
        self._near_limit = False
        self.check_report_period()
        if self._period_sent[0] == FAST_PERIOD_MS:
            self._send_report_period(self._normal_period_ms)

    def close(self) -> None:
        self._end_fast_reports()
        self._reset_tracking_rate()
        self.client.disconnect()

    def _goto(self, ra_deg: float, dec_deg: float) -> bool:
        if not self._set_switch("ON_COORD_SET", "TRACK"):
            return False
        # The reader thread uses these values as soon as _slewing is True.
        self._slew_busy_seen = False
        self._slew_moved = (None, 0.0)
        self._abort_before_slew = self._stale_busy
        self._possible_end = None
        self._stale_busy = False
        self._slew_start = time.monotonic()
        self._slew_target = (ra_deg % 360.0, dec_deg)
        self._slew_failed = None
        self._slew_interrupted = False
        self._slew_messages_before = self.client.messages(self.device or "")
        self._slewing = True
        if not self._set_number(POSITION, {"RA": ra_deg / 15.0, "DEC": dec_deg}):
            self._slewing = False
            return False
        return True

    def move_mount_to_target(self, target_ra_deg: float, target_dec_deg: float) -> bool:
        """Goto the target (JNow degrees) and track."""
        self._reset_tracking_rate()
        if not self._goto(target_ra_deg, target_dec_deg):
            logger.error("Failed to send goto")
            return False
        logger.info("Goto RA=%.4f°, Dec=%.4f°", target_ra_deg, target_dec_deg)
        self._target_ra = target_ra_deg
        self._target_dec = target_dec_deg
        return True

    def is_mount_moving(self) -> bool:
        """A goto or a step that has not ended, or the driver reports
        Busy. Position updates alone do not count: a driver can report
        small changes at each poll while it tracks."""
        return self.slew_active()

    def slew_target(self) -> Optional[tuple[float, float]]:
        return self._slew_target if self.is_slewing() else None

    def is_slewing(self) -> bool:
        return self._slewing and time.monotonic() - self._slew_start < SLEW_TIMEOUT_S

    def is_altaz(self) -> bool:
        return self.settings.setup == indi_drivers.ALTAZ

    def pier_side(self) -> str:
        """The element that is on in TELESCOPE_PIER_SIDE, or empty for a
        driver without the property or without a side."""
        if self.device is None:
            return ""
        side, _label = self._switch_label("TELESCOPE_PIER_SIDE")
        return side if side in (PIER_EAST, PIER_WEST) else ""

    def adjust_mount_drift_rates(
        self,
        drift_rate_adjustment_ra: float,
        drift_rate_adjustment_dec: float,
        ra_se: float = 0.0,
        dec_se: float = 0.0,
    ) -> bool:
        """Cancel a drift of the pointing (degrees/second) with custom rates.

        INDI applies TELESCOPE_TRACK_RATE only in the TRACK_CUSTOM track
        mode. A mount without that mode keeps sidereal tracking, and drift
        compensation does nothing.

        The direction of the rate axes differs between drivers. With
        TRACK_RATE_RA above sidereal the RA axis turns faster and the RA of
        the pointing decreases. In the INDI telescope simulator a positive
        TRACK_RATE_DE makes the Dec decrease, and other drivers can do the
        opposite. If a drift has the same direction as the last one and is
        larger by more than the noise (see _drift_grew), the last correction
        went the wrong way: the axis turns its direction before this
        correction.

        An axis rate that changes its sign goes through zero (see below).
        """
        if self.device is None:
            return False
        if not self._has_custom_tracking():
            logger.info("Mount has no custom tracking, no drift compensation")
            return True
        rates = self.client.get_property(self.device, "TELESCOPE_TRACK_RATE")
        if rates is None:
            logger.warning("Mount has no TELESCOPE_TRACK_RATE, no drift control")
            return False
        ra_rate = rates.elements.get("TRACK_RATE_RA")
        dec_rate = rates.elements.get("TRACK_RATE_DE")
        if not isinstance(ra_rate, float) or not isinstance(dec_rate, float):
            return False
        # The measured drift replaces the minute updates of a body rate.
        self._body_custom_rate = None
        # The signs of the current pier side. The last correction on the
        # other side tells nothing about this side.
        if self.rate_signs.set_pier(self.pier_side() or None):
            self._last_drift = None
            self._rate_sample = None
        self._check_drift_directions(
            drift_rate_adjustment_ra, ra_se, drift_rate_adjustment_dec, dec_se
        )
        return self._add_target_rates(
            -drift_rate_adjustment_ra, -drift_rate_adjustment_dec, ra_rate, dec_rate
        )

    def has_target_rates(self) -> bool:
        return self._custom_tracking and self._custom_rates_set

    def change_target_rates(
        self, ra_rate_deg_s: float, dec_rate_deg_s: float, error_deg_s: float
    ) -> bool:
        """See MountControlBase. The first rates for a target also give the
        drift that the mount has without them. A larger drift after them shows
        that an axis has the wrong direction (_check_drift_directions)."""
        if self.device is None or not self._has_custom_tracking():
            return False
        rates = self.client.get_property(self.device, "TELESCOPE_TRACK_RATE")
        if rates is None:
            return False
        ra_rate = rates.elements.get("TRACK_RATE_RA")
        dec_rate = rates.elements.get("TRACK_RATE_DE")
        if not isinstance(ra_rate, float) or not isinstance(dec_rate, float):
            return False
        self._body_custom_rate = None
        first = not self.has_target_rates()
        if self.rate_signs.set_pier(self.pier_side() or None) or first:
            self._last_drift = None
            self._rate_sample = None
        if not self._add_target_rates(ra_rate_deg_s, dec_rate_deg_s, ra_rate, dec_rate):
            return False
        if first:
            cos_dec = max(0.01, math.cos(math.radians(self.current_dec or 0.0)))
            self._last_drift = (
                -ra_rate_deg_s,
                error_deg_s / cos_dec,
                -dec_rate_deg_s,
                error_deg_s,
            )
        return True

    def _add_target_rates(
        self, ra_deg_s: float, dec_deg_s: float, ra_rate: float, dec_rate: float
    ) -> bool:
        """Add a motion (degrees/second) to the custom rates ``ra_rate`` and
        ``dec_rate`` that the driver has now (arcseconds per second)."""
        if not self._custom_tracking or not self._custom_rates_set:
            # The first correction after a goto, a new connection or a reload
            # starts from the sidereal rate. The custom rates that the driver
            # keeps cancel the drift at an earlier target, or come from its
            # saved config. With TRACK_LUNAR or TRACK_SOLAR, the drift is on
            # top of that rate.
            base = None
            if self.track_rate != track_rates.SIDEREAL:
                base = self._body_rate_values(self.track_rate)
            if base is None:
                base = self._rate_values(0.0, 0.0)
            ra_rate, dec_rate = base["TRACK_RATE_RA"], base["TRACK_RATE_DE"]
        if not self._enter_custom_tracking():
            return False
        signs = self.rate_signs
        new_ra = ra_rate + signs.ra.sign * ra_deg_s * 3600.0
        new_dec = dec_rate + signs.dec.sign * dec_deg_s * 3600.0
        return self._set_track_rate_values(new_ra, new_dec) is not None

    def _check_drift_directions(
        self, ra_drift: float, ra_se: float, dec_drift: float, dec_se: float
    ) -> None:
        """Turn the direction of an axis whose last correction made the
        drift larger, and store this drift for the next check.

        The drift is stored before the rates go to the mount: a second
        call with the same drift, after a send that failed, turns no
        direction again. An axis with no significant drift (0.0) gets no
        correction now and keeps the drift of its last correction.
        """
        last_ra, last_ra_se, last_dec, last_dec_se = self._last_drift or (
            0.0,
            0.0,
            0.0,
            0.0,
        )
        signs = self.rate_signs
        if _drift_grew(last_ra, last_ra_se, ra_drift, ra_se):
            signs.turn(signs.ra)
            logger.info("RA track rate direction of this driver: %+.0f", signs.ra.sign)
        if _drift_grew(last_dec, last_dec_se, dec_drift, dec_se):
            signs.turn(signs.dec)
            logger.info(
                "Dec track rate direction of this driver: %+.0f", signs.dec.sign
            )
        if ra_drift != 0.0:
            last_ra, last_ra_se = ra_drift, ra_se
        if dec_drift != 0.0:
            last_dec, last_dec_se = dec_drift, dec_se
        self._last_drift = (last_ra, last_ra_se, last_dec, last_dec_se)

    def _has_custom_tracking(self) -> bool:
        """The driver has the TRACK_CUSTOM track mode, and did not refuse it."""
        return (
            self.device is not None
            and not self._custom_refused
            and self.client.get_value(
                self.device, "TELESCOPE_TRACK_MODE", "TRACK_CUSTOM"
            )
            is not None
        )

    def _enter_custom_tracking(self) -> bool:
        """Switch to the TRACK_CUSTOM track mode, if it is not on. A new
        custom tracking has no sign check sample yet, and the custom rates
        of the driver are not from PiFinder yet. A driver can have the mode for
        some of its mounts only: it then answers with the Alert state."""
        if self._custom_tracking:
            return True
        name = "TELESCOPE_TRACK_MODE"
        before = self._updates(name)
        if not self._set_switch(name, "TRACK_CUSTOM"):
            return False
        answered = self._wait_update(name, before)
        mode = self.client.get_property(self.device or "", name)
        if answered and mode is not None and mode.state == "Alert":
            logger.info("The driver refused the track mode Custom")
            self._custom_refused = True
            return False
        self._custom_tracking = True
        self._custom_rates_set = False
        self._rate_updates_at_send = None
        self._rate_sample = None
        return True

    def _rate_values(self, ra_deg_s: float, dec_deg_s: float) -> dict[str, float]:
        """TELESCOPE_TRACK_RATE values that make RA and Dec change at these
        rates (degrees per second), with the signs of this driver."""
        return {
            "TRACK_RATE_RA": SIDEREAL_RATE_ARCSEC_S
            + self.rate_signs.ra.sign * ra_deg_s * 3600.0,
            "TRACK_RATE_DE": self.rate_signs.dec.sign * dec_deg_s * 3600.0,
        }

    def _set_track_rate_values(self, ra: float, dec: float) -> Optional[Set[str]]:
        """Set TELESCOPE_TRACK_RATE (arcseconds per second). Returns the
        names of the axes whose sign changed (an empty set for none), or
        None when the driver refuses the rates.

        While tracking, an INDI driver ignores a rate that has the opposite
        sign of its current rate ("Cannot reverse tracking"), and it sends
        no reply. A rate of zero is always accepted, so an axis whose sign
        changes goes through zero first.
        """
        if self.device is None:
            return None
        device = self.device
        rates = self.client.get_property(device, "TELESCOPE_TRACK_RATE")
        if rates is not None and self._rates_refused(rates, ra, dec):
            return None
        current = rates.elements if rates is not None else {}
        now_ra = current.get("TRACK_RATE_RA")
        now_dec = current.get("TRACK_RATE_DE")
        reverse_ra = isinstance(now_ra, float) and now_ra * ra < 0
        reverse_dec = isinstance(now_dec, float) and now_dec * dec < 0
        if reverse_ra or reverse_dec:
            if not self._set_number(
                "TELESCOPE_TRACK_RATE",
                {
                    "TRACK_RATE_RA": 0.0 if reverse_ra else ra,
                    "TRACK_RATE_DE": 0.0 if reverse_dec else dec,
                },
            ):
                return None
            if rates is not None:
                # The driver must have the zero rate before the rate with
                # the opposite sign.
                updates = rates.updates
                self.client.wait_for(
                    lambda: self._rate_updates(device) != updates, RATE_ZERO_WAIT_S
                )
        # The count before the send: the reply can come at once.
        updates_at_send = self._rate_updates(device)
        if not self._set_number(
            "TELESCOPE_TRACK_RATE", {"TRACK_RATE_RA": ra, "TRACK_RATE_DE": dec}
        ):
            return None
        self._rate_updates_at_send = updates_at_send
        self._custom_rates_set = True
        reversed_axes = set()
        if reverse_ra:
            reversed_axes.add("TRACK_RATE_RA")
        if reverse_dec:
            reversed_axes.add("TRACK_RATE_DE")
        return reversed_axes

    def _rate_updates(self, device: str) -> Optional[int]:
        """The update count of TELESCOPE_TRACK_RATE, or None without it."""
        rates = self.client.get_property(device, "TELESCOPE_TRACK_RATE")
        return None if rates is None else rates.updates

    def _rates_refused(self, rates: IndiProperty, ra: float, dec: float) -> bool:
        """True when the driver cannot take these track rates: the property
        is read-only, a rate is outside the limits of the driver, or the
        driver answered the last rates with the Alert state. That answer
        comes after the send, so the call after it sees it. An Alert that
        was there before the last send says nothing about it."""
        if rates.perm == "ro":
            logger.info("TELESCOPE_TRACK_RATE is read-only")
            return True
        for element, value in (("TRACK_RATE_RA", ra), ("TRACK_RATE_DE", dec)):
            low, high, _step = rates.number_limits.get(element, (0.0, 0.0, 0.0))
            # A driver without limits gives min and max as the same value.
            if high > low and not low <= value <= high:
                logger.info(
                    'Track rate %s %.1f"/s is outside the limits %.1f to %.1f',
                    element,
                    value,
                    low,
                    high,
                )
                return True
        if (
            rates.state == "Alert"
            and self._rate_updates_at_send is not None
            and rates.updates != self._rate_updates_at_send
        ):
            logger.info("The driver refused the last track rates (Alert)")
            self._rate_updates_at_send = rates.updates
            return True
        return False

    def set_tracking(self, on: bool) -> bool:
        if self.device is None or not self._has("TELESCOPE_TRACK_STATE"):
            return False
        return self._set_switch(
            "TELESCOPE_TRACK_STATE", "TRACK_ON" if on else "TRACK_OFF"
        )

    def mount_tracks(self) -> bool:
        return (
            self.client.get_value(
                self.device or "", "TELESCOPE_TRACK_STATE", "TRACK_ON"
            )
            is not False
        )

    def set_track_rates(self, ra_rate_deg_s: float, dec_rate_deg_s: float) -> bool:
        """Track a moving object: RA and Dec change at these rates (JNow).

        INDI applies TELESCOPE_TRACK_RATE only in the TRACK_CUSTOM mode. The
        sign of the rates differs between drivers: in the telescope
        simulator a TRACK_RATE_RA above sidereal makes the RA decrease, and a
        positive TRACK_RATE_DE makes the Dec decrease. Each call compares the
        motion since the last call with the rates of that call, and turns
        the sign of an axis that moved the wrong way. A mount without
        TRACK_CUSTOM, or one that refuses the rates, returns False.
        """
        if not self._has_custom_tracking() or not self._enter_custom_tracking():
            return False
        self._check_pier_side()
        self._check_rate_signs()
        values = self._rate_values(ra_rate_deg_s, dec_rate_deg_s)
        reversed_axes = self._set_track_rate_values(
            values["TRACK_RATE_RA"], values["TRACK_RATE_DE"]
        )
        if reversed_axes is None or (reversed_axes and self._rate_sample is not None):
            # The motion right after a reversal tells nothing about the sign.
            self._rate_sample = None
        elif self._rate_sample is None and self.current_ra is not None:
            # A new sample measures only the axes that did not reverse now
            # (a requested rate of zero is not measured). A driver sends no
            # position while RA and Dec stay the same, as with sidereal
            # tracking: an old report is the position now.
            start = self.current_time
            if time.monotonic() - start > RATE_SAMPLE_MAX_AGE_S:
                start = time.monotonic()
            self._rate_sample = (
                start,
                self.current_ra,
                self.current_dec,
                0.0 if "TRACK_RATE_RA" in reversed_axes else ra_rate_deg_s,
                0.0 if "TRACK_RATE_DE" in reversed_axes else dec_rate_deg_s,
            )
        return reversed_axes is not None

    def _check_pier_side(self) -> bool:
        """Use the signs of the current pier side. Some drivers turn the
        direction of an axis with the pier side. True when the side
        changed."""
        if self.rate_signs.set_pier(self.pier_side() or None):
            self._rate_sample = None
            return True
        return False

    def check_track_rate_signs(self) -> None:
        if self._custom_tracking:
            self._check_pier_side()
            self._check_rate_signs()

    def measured_directions(self, ra: int, dec: int) -> tuple[bool, bool]:
        signs = self.rate_signs
        old = (signs.ra.sign, signs.dec.sign)
        signs.measure(ra, dec)
        return old[0] != signs.ra.sign, old[1] != signs.dec.sign

    def _check_rate_signs(self) -> None:
        """Turn the sign of an axis that moved against the requested rate.

        The motion is measured between two position reports of the driver,
        over at least RATE_CHECK_MIN_S. See RateSigns: a sign that is not
        confirmed turns after one measurement against the request, so a
        fast target is not lost. A confirmed or stored sign turns after two
        in a row. Two measurements in a row with the request confirm a sign
        and store it for the pier side.
        """
        sample = self._rate_sample
        if sample is None or self.current_ra is None or self.current_dec is None:
            return
        start, ra0, dec0, ra_rate, dec_rate = sample
        seconds = self.current_time - start
        if seconds < RATE_CHECK_MIN_S:
            return
        self._rate_sample = None
        ra_moved = wrap_degrees(self.current_ra - ra0) / seconds
        dec_moved = (self.current_dec - dec0) / seconds
        self.rate_signs.measure(
            _motion_sign(ra_moved, ra_rate), _motion_sign(dec_moved, dec_rate)
        )

    def connect_track_rate(self) -> str:
        setting = self._load_track_rate()
        if setting in track_rates.TRACK_RATES:
            return setting
        return track_rates.SIDEREAL

    def apply_track_rate(self, rate: str) -> bool:
        """Sidereal, lunar or solar tracking: the INDI track mode if the
        driver has it, else custom rates from the ephemeris."""
        self._body_custom_rate = None
        if self.device is None:
            return rate == track_rates.SIDEREAL
        self._check_pier_side()
        mode = track_rates.INDI_TRACK_MODES[rate]
        if rate == track_rates.SIDEREAL:
            if self._custom_tracking:
                self.restore_sidereal_tracking()
            elif self._has("TELESCOPE_TRACK_MODE"):
                self._set_switch("TELESCOPE_TRACK_MODE", mode)
            return True
        if self.client.get_value(self.device, "TELESCOPE_TRACK_MODE", mode) is not None:
            self.restore_sidereal_tracking()
            return self._set_switch("TELESCOPE_TRACK_MODE", mode)
        if not self._has_custom_tracking():
            return False
        values = self._body_rate_values(rate)
        if values is None or not self._enter_custom_tracking():
            return False
        if (
            self._set_track_rate_values(
                values["TRACK_RATE_RA"], values["TRACK_RATE_DE"]
            )
            is None
        ):
            return False
        self._body_custom_rate = rate
        self._body_rate_time = time.monotonic()
        logger.info("%s rate as custom track rates: %s", rate, values)
        return True

    def reported_track_rate(self) -> Optional[str]:
        """The track rate of the ON element of TELESCOPE_TRACK_MODE.
        TRACK_CUSTOM counts as the rate of the body whose custom rates
        PiFinder set (_body_custom_rate). None without the property or for
        another mode."""
        if self.device is None:
            return None
        prop = self.client.get_property(self.device, "TELESCOPE_TRACK_MODE")
        if prop is None:
            return None
        if prop.elements.get("TRACK_CUSTOM") is True:
            return self._body_custom_rate
        for rate, mode in track_rates.INDI_TRACK_MODES.items():
            if prop.elements.get(mode) is True:
                return rate
        return None

    def refresh_track_rate(self) -> None:
        """The rates of the Moon change in hours: update them every minute,
        and at once on a new pier side, which can have other rate signs.
        Not while tracking is off."""
        if self._body_custom_rate is None or self.tracking_off():
            return
        new_side = self._check_pier_side()
        if not new_side and (
            time.monotonic() - self._body_rate_time < track_rates.RATE_STEP_S
        ):
            return
        values = self._body_rate_values(self._body_custom_rate)
        if (
            values is not None
            and self._set_track_rate_values(
                values["TRACK_RATE_RA"], values["TRACK_RATE_DE"]
            )
            is not None
        ):
            self._body_rate_time = time.monotonic()

    def _body_rate_values(self, rate: str) -> Optional[dict[str, float]]:
        """TELESCOPE_TRACK_RATE values for the Moon or the Sun, or None."""
        location = self.shared_state.location()
        dt = self.shared_state.datetime()
        if location is None or not location.lock or dt is None:
            return None
        rates = track_rates.body_rates(
            rate, location.lat, location.lon, location.altitude, dt
        )
        return None if rates is None else self._rate_values(*rates)

    def restore_sidereal_tracking(self) -> None:
        self._body_custom_rate = None
        if self.device is None or not self._custom_tracking:
            return
        self._set_track_rate_values(SIDEREAL_RATE_ARCSEC_S, 0.0)
        self._set_switch("TELESCOPE_TRACK_MODE", "TRACK_SIDEREAL")
        self._custom_tracking = False

    def move_mount_manual(
        self, direction: MountDirections, step_size_deg: float
    ) -> bool:
        """Move by one step with a goto to the current position plus the step."""
        if self.current_ra is None or self.current_dec is None:
            logger.error("Current mount position unknown, cannot move manually")
            self.warn(_("No position"))
            return False
        ra = self.current_ra
        dec = self.current_dec
        # A step east or west is an angle on the sky: the RA changes by
        # more at a high declination.
        ra_step = step_size_deg / max(
            math.cos(math.radians(dec)), MANUAL_STEP_MIN_COS_DEC
        )
        if direction in (MountDirectionsEquatorial.NORTH, MountDirectionsAltAz.UP):
            dec += step_size_deg
        elif direction in (MountDirectionsEquatorial.SOUTH, MountDirectionsAltAz.DOWN):
            dec -= step_size_deg
        elif direction in (MountDirectionsEquatorial.EAST, MountDirectionsAltAz.RIGHT):
            ra += ra_step
        elif direction in (MountDirectionsEquatorial.WEST, MountDirectionsAltAz.LEFT):
            ra -= ra_step
        else:
            logger.error("Unknown direction: %s", direction)
            return False
        ra %= 360.0
        dec = max(-90.0, min(90.0, dec))
        logger.info("Manual move %s by %.5f°", direction, step_size_deg)
        self._reset_tracking_rate()
        return self._goto(ra, dec)

    def where(self) -> str:
        """The port or the network address, for messages."""
        if self.connection == "wifi":
            return self.address or "the driver address"
        return self.port

    def move_mount_offset(
        self, north: float, east: float, step_size_deg: float
    ) -> bool:
        """Move by one step in a sky direction, as a goto from the current
        position. East is +RA; an RA step grows with 1/cos(Dec)."""
        target = self.step_target(north, east, step_size_deg)
        if target is None:
            logger.error("Current mount position unknown, cannot move manually")
            self.warn(_("No position"))
            return False
        ra, dec = target
        logger.info("Move N %+.2f E %+.2f by %.5f°", north, east, step_size_deg)
        self._reset_tracking_rate()
        return self._goto(ra, dec)

    def recenter_enabled(self) -> bool:
        return self.settings.recenter

    def _text(self, name: str, element: str) -> str:
        """A text element from the client cache, or ""."""
        value = self.client.get_value(self.device or "", name, element)
        return value.strip() if isinstance(value, str) else ""

    def _switch_label(self, name: str) -> tuple[str, str]:
        """The element that is on in a switch property, and its driver
        label, or ("", "")."""
        prop = self.client.get_property(self.device or "", name)
        if prop is None:
            return "", ""
        for element, value in prop.elements.items():
            if value is True:
                return element, prop.element_labels.get(element, "")
        return "", ""

    def _link(self) -> tuple[str, str, str]:
        """(connection, port or address, baud) as the driver has them."""
        mode, _label = self._switch_label("CONNECTION_MODE")
        if mode == "CONNECTION_TCP":
            host = self._text("DEVICE_ADDRESS", "ADDRESS")
            port = self._text("DEVICE_ADDRESS", "PORT")
            return "tcp", f"{host}:{port}" if host and port else host, ""
        port = self._text("DEVICE_PORT", "PORT")
        if not port:
            return "", "", ""
        baud, _label = self._switch_label("DEVICE_BAUD_RATE")
        return "serial", port, baud

    def _mount_type(self) -> str:
        """The mount type for the status page: the setup, "altaz" or
        "equatorial"."""
        return self.settings.setup

    def mount_info(self) -> MountInfo:
        """The base details and the values of the driver, all from the
        client cache: no request goes to the driver."""
        info = super().mount_info()
        if self.device is None or info.connected_at is None:
            return info
        connection, port, baud = self._link()
        track_mode, track_label = self._switch_label("TELESCOPE_TRACK_MODE")
        tracking = self.client.get_value(
            self.device, "TELESCOPE_TRACK_STATE", "TRACK_ON"
        )
        mount_model_info = self._mount_model_info()
        if mount_model_info is not None:
            info = replace(
                info,
                mount_model=mount_model_info,
                model_state=mount_model_info.state,
            )
        return replace(
            info,
            connection=connection,
            port=port,
            baud=baud,
            driver=self._text("DRIVER_INFO", "DRIVER_EXEC")
            or self._text("DRIVER_INFO", "DRIVER_NAME"),
            driver_version=self._text("DRIVER_INFO", "DRIVER_VERSION"),
            firmware_name=self._text(FIRMWARE_INFO, "Name"),
            firmware_number=self._text(FIRMWARE_INFO, "Number"),
            firmware_date=self._text(FIRMWARE_INFO, "Date"),
            mount_type=self._mount_type(),
            tracking=tracking if isinstance(tracking, bool) else None,
            track_mode=track_mode,
            track_mode_label=track_label,
            pier_side=self.pier_side(),
            alignment_points=self._alignment_points(),
        )

    def _alignment_points(self) -> Optional[int]:
        """MountInfo.alignment_points."""
        size = self.client.get_value(self.device or "", POINTSET_SIZE, POINTSET_SIZE)
        return int(size) if isinstance(size, float) else None

    def held_rate_element(self) -> Optional[str]:
        """The TELESCOPE_SLEW_RATE element for a held arrow at the current
        step (step_rate over available_slew_rates), or None for a driver
        without slew rates."""
        return self._slew_rate_element(None)

    def _slew_rate_element(self, rate: Optional[float]) -> Optional[str]:
        """The TELESCOPE_SLEW_RATE element for a rate from 0 (slowest) to 1
        (fastest). None: the rate of the current step."""
        names = self.available_slew_rates
        if not names:
            return None
        if rate is None:
            rate = step_rate(self.step_size)
        return names[round(max(0.0, min(1.0, rate)) * (len(names) - 1))]

    def held_rates(self) -> list[float]:
        last = len(self.available_slew_rates) - 1
        return [index / last for index in range(last, -1, -1)] if last > 0 else []

    def held_speed(self, rate: Optional[float]) -> float:
        """The label of a slew rate such as "800x" gives its speed as a
        multiple of the sidereal rate."""
        element = self._slew_rate_element(rate)
        label = self.slew_rate_labels.get(element, element) if element else ""
        speed = _sidereal_multiple(label)
        if speed is None:
            return super().held_speed(rate)
        return speed * SIDEREAL_DEG_PER_S

    def _axis_parts(self, element: Optional[str]) -> dict[float, str]:
        """The slew rates that the slower axis of a held arrow can have: the
        part of the rate ``element`` and its TELESCOPE_SLEW_RATE element.

        Empty when the driver has one rate for both axes (AXIS_RATE_DRIVERS),
        and until the directions of both axes are confirmed: a slow axis can
        move too little to show that it goes the wrong way."""
        signs = self.motion_signs
        if (
            self._text("DRIVER_INFO", "DRIVER_EXEC") not in AXIS_RATE_DRIVERS
            or not signs.alt.confirmed
            or not signs.az.confirmed
        ):
            return {}
        speeds = {
            name: _sidereal_multiple(self.slew_rate_labels.get(name, name))
            for name in self.available_slew_rates
        }
        full = speeds.get(element) if element else None
        if not full:
            return {}
        return {
            speed / full: name
            for name, speed in speeds.items()
            if speed is not None and AXIS_PART_MIN <= speed / full < 1.0
        }

    def held_slew_rate(self) -> str:
        """The label of held_rate_element. Empty when a held arrow makes
        steps (see continuous_motion) or the driver has no slew rates."""
        element = self.held_rate_element()
        if element is None or self.device is None or not self.continuous_motion():
            return ""
        return self.slew_rate_labels.get(element, element)

    def start_motion(
        self,
        north: float,
        east: float,
        rate: Optional[float] = None,
        fastest: bool = False,
    ) -> bool:
        """Move with TELESCOPE_MOTION_NS/WE until stop_motion. A diagonal
        moves both axes. The switches move an alt-az mount in altitude and
        azimuth, so the sky direction becomes axis directions there
        (_altaz_motion), and one axis can have a lower rate (_axis_parts).
        rate (0 to 1) selects from the driver's slew rates, slowest to
        fastest; None selects the rate of the step (held_rate_element).
        fastest selects the fastest rate and keeps the rate from before for
        restore_slew_rate."""
        if self.device is None:
            return False
        self._axis_motion = None
        ns, we = north, east
        parts: dict[float, str] = {}
        if self.is_altaz():
            if not fastest:
                parts = self._axis_parts(self._slew_rate_element(rate))
            self._axis_motion = self._altaz_motion(north, east, rate, parts)
            if self._axis_motion is None:
                return False
            ns, we = self._altaz_switches(self._axis_motion)
        self._reset_tracking_rate()
        names = self.available_slew_rates
        if fastest and names:
            if self._slew_rate_before is None:
                self._slew_rate_before, _label = self._switch_label(
                    "TELESCOPE_SLEW_RATE"
                )
            element: Optional[str] = names[-1]
        else:
            element = self._slew_rate_element(rate)
        axes = [
            (abs(ns), "TELESCOPE_MOTION_NS", "NORTH" if ns > 0 else "SOUTH"),
            (abs(we), "TELESCOPE_MOTION_WE", "EAST" if we > 0 else "WEST"),
        ]
        # A slower axis starts first, so the driver keeps the rate of the move.
        axes.sort(key=lambda axis: axis[0] not in parts)
        moved = False
        rate_now = None
        for speed, name, direction in axes:
            if speed not in parts and speed <= MOTION_AXIS_THRESHOLD:
                continue
            axis_element = parts.get(speed, element)
            if axis_element is not None and axis_element != rate_now:
                self._set_switch("TELESCOPE_SLEW_RATE", axis_element)
                rate_now = axis_element
            moved = self._set_switch(name, f"MOTION_{direction}") or moved
        logger.info(
            "Continuous move N %+.2f E %+.2f, axes %+.2f %+.2f: %s",
            north,
            east,
            ns,
            we,
            moved,
        )
        return moved

    def restore_slew_rate(self) -> None:
        element, self._slew_rate_before = self._slew_rate_before, None
        if element and self._set_switch("TELESCOPE_SLEW_RATE", element):
            logger.info("Slew rate %s again", element)

    def continuous_motion(self) -> bool:
        """INDI drivers move an alt-az mount with TELESCOPE_MOTION_NS/WE in
        altitude and azimuth. The axis directions of a sky direction need a
        location, a time and a mount position."""
        return not self.is_altaz() or (
            self._mount_position() is not None and self._mount_frame() is not None
        )

    def _mount_position(self) -> Optional[tuple[float, float]]:
        """The RA/Dec that the mount reports, without the pointing model."""
        if self.current_ra is None or self.current_dec is None:
            return None
        return self.current_ra, self.current_dec

    def _altaz_motion(
        self,
        north: float,
        east: float,
        rate: Optional[float],
        parts: Iterable[float] = (),
    ) -> Optional[AxisMotion]:
        """The axis speeds of a move in the sky direction (north, east) from
        the mount position, or None when they are not known. ``parts``: see
        axis_directions."""
        frame = self._mount_frame()
        position = self._mount_position()
        target = self.step_target(north, east, MOTION_CLEAR_DEG)
        if frame is None or position is None or target is None:
            return None
        alt, az = axis_directions(frame, position, target, parts)
        if not alt and not az:
            return None
        now = time.monotonic()
        settled = self._last_motion + MOTION_SETTLE_S
        start = (position, now) if now >= settled else None
        return AxisMotion(north, east, rate, alt, az, settled, start)

    def _altaz_switches(self, motion: AxisMotion) -> tuple[float, float]:
        """The speeds of the north and east switches for the move."""
        return (
            motion.alt * self.motion_signs.alt.sign,
            motion.az * self.motion_signs.az.sign,
        )

    def check_motion_direction(self) -> None:
        """Turn an axis of an alt-az mount that moves the wrong way.

        The drivers do not agree on the directions of the motion switches
        (see motion_signs.py). The motion is measured between two position
        reports, in the frame of one moment, so the turn of the sky does not
        count. A sign that turned starts the move again."""
        motion = self._axis_motion
        if self._motion_started is None or motion is None:
            self._axis_motion = None
            return
        position, reported = self._mount_position(), self.current_time
        if position is None or reported < motion.settled:
            return
        if motion.start is None:
            motion.start = (position, reported)
            return
        last_position, last_time = motion.start
        frame = self._mount_frame()
        if frame is None or position == last_position:
            return
        clear = MOTION_CLEAR_DEG + MOTION_DRIFT_DEG_S * max(0.0, reported - last_time)
        alt, az = axis_offset(frame, last_position, position)
        alt_motion = _axis_motion_sign(alt * _direction(motion.alt), clear)
        az_motion = _axis_motion_sign(az * _direction(motion.az), clear)
        if not alt_motion and not az_motion:
            return
        motion.start = (position, reported)
        if not self.motion_signs.measure(alt_motion, az_motion):
            return
        logger.info("Continuous move goes the wrong way, turning it")
        self._restart_held_arrow(motion.rate)

    def mount_type(self) -> str:
        """ALTAZ for the alt-az setup. For the equatorial setup, EQ_FORK when
        the driver reports a fork, else EQ_GEM, the INDI default. Empty
        without a driver device."""
        if self.device is None:
            return ""
        if self.is_altaz():
            return "ALTAZ"
        if self._switch_on("TELESCOPE_MOUNT_TYPE", "EQ_FORK"):
            return "EQ_FORK"
        return "EQ_GEM"

    def stop_motion(self) -> bool:
        if self.device is None:
            return False
        ok = True
        for name in ("TELESCOPE_MOTION_NS", "TELESCOPE_MOTION_WE"):
            if self._has(name):
                ok = self.client.set_switch_off(self.device, name) and ok
        logger.info("Continuous move stopped")
        return ok

    def disconnect_mount(self) -> bool:
        self._end_fast_reports()
        self._reset_tracking_rate()
        if self.device is not None and self.client.is_connected():
            self._set_switch("CONNECTION", "DISCONNECT")
            logger.info("Telescope %s disconnected", self.device)
        self.client.disconnect()
        # This disconnect is not a lost connection.
        self._connection_lost = False
        return True

    def sync_mount_location_and_time(self) -> bool:
        """Send the location when it changes, and the UTC time when the mount
        has none from PiFinder or PiFinder's clock changed.

        A change moves the RA (and for an alt-az mount also the Dec) that
        the mount reports for the same sky position, so each send calls
        mount_site_changed(). Returns True when something was sent."""
        if self.device is None:
            return False
        sent = False
        location = self.shared_state.location()
        # Without a lock the location is the 0,0 default.
        if location is not None and location.lock:
            # INDI longitude is 0..360 degrees East, 360 excluded. Rounded to
            # about 10 m, so GPS jitter does not resend it.
            current = (
                round(location.lat, 4),
                round(location.lon % 360.0, 4) % 360.0,
                round(location.altitude or 0.0),
            )
            if current != self._last_synced_location and self._set_number(
                "GEOGRAPHIC_COORD",
                {"LAT": current[0], "LONG": current[1], "ELEV": current[2]},
            ):
                previous = self._last_synced_location
                if previous is None:
                    lat, lon = self._driver_location()
                else:
                    lat, lon = previous[0], previous[1]
                self._last_synced_location = current
                log_position(
                    logger,
                    logging.INFO,
                    "Mount location",
                    {
                        "source": location.source,
                        "error_in_m": location.error_in_m,
                        "lat": current[0],
                        "lon": current[1],
                        "altitude": current[2],
                    },
                )
                self.mount_site_changed(
                    max(
                        abs((current[1] - lon + 180.0) % 360.0 - 180.0),
                        abs(current[0] - lat),
                    )
                )
                sent = True
        dt = self.shared_state.datetime()
        if dt is not None and self._has("TIME_UTC"):
            now = time.monotonic()
            shift_s: Optional[float] = None
            if self._last_synced_time is None:
                # The driver's own clock is unknown: count it as changed.
                shift_s = math.inf
            else:
                synced_dt, synced_at = self._last_synced_time
                expected = synced_dt + datetime.timedelta(seconds=now - synced_at)
                if abs((dt - expected).total_seconds()) > TIME_RESYNC_S:
                    shift_s = abs((dt - expected).total_seconds())
            if shift_s is not None and self.client.set_text(
                self.device,
                "TIME_UTC",
                {"UTC": dt.strftime("%Y-%m-%dT%H:%M:%S"), "OFFSET": "0"},
            ):
                self._last_synced_time = (dt, now)
                logger.info("Mount time: %s UTC", dt)
                self.mount_site_changed(shift_s * SIDEREAL_DEG_PER_S)
                sent = True
        return sent

    def _driver_location(self) -> Tuple[float, float]:
        """The latitude and longitude (0..360 East) that the driver has."""
        lat = self.client.get_value(self.device or "", "GEOGRAPHIC_COORD", "LAT")
        lon = self.client.get_value(self.device or "", "GEOGRAPHIC_COORD", "LONG")
        if not isinstance(lat, float) or not isinstance(lon, float):
            return 0.0, 0.0
        return lat, lon

    def slew_active(self) -> bool:
        """True while a goto, a manual step, a continuous move or an RA
        rotation runs, or the driver reports Busy. A Busy that stays after
        the mount stands still at its target does not count."""
        if self._slewing and time.monotonic() - self._slew_start < SLEW_TIMEOUT_S:
            return True
        if self._motion_started is not None or self._rotation is not None:
            return True
        if self.device is not None and not self._stale_busy:
            prop = self.client.get_property(self.device, POSITION)
            if prop is not None and prop.state == "Busy":
                return True
        return False

    def _site_send_blocked(self) -> bool:
        """True while a new location or time must wait.

        Some drivers stop a slew when the location changes. During a
        follow, a new location moves the reported RA: the pointing offset
        of the follow (solve minus mount) and the motion that checks the
        rate signs would then be wrong, and no solve corrects the offset
        during a fast pass. The follow itself uses the clock and location
        of PiFinder, so the mount needs no new site until the follow ends.
        """
        return self.slew_active() or self._follow is not None

    def update_site(self) -> None:
        if self._site_send_blocked():
            return
        self.sync_mount_location_and_time()

    def periodic_mount_task(self) -> None:
        self._connect_aligned_nexus()
        self._check_alignment()
        self._store_mount_model()
        if self._site_send_blocked():
            return
        now = time.monotonic()
        if (
            self.last_periodic_update == 0.0
            or now - self.last_periodic_update >= self.periodic_update_interval
        ):
            self.last_periodic_update = now
            self.sync_mount_location_and_time()


def split_address(address: str) -> Tuple[str, str]:
    """Split "host:port" into host and port. Either part can be empty."""
    host, sep, port = address.strip().rpartition(":")
    if not sep:
        return address.strip(), ""
    return host, port


def settings_from_config() -> MountSettings:
    return MountSettings.from_config(config.Config())


def track_rate_from_config() -> str:
    """The track rate setting: track_rates.AUTO or a fixed rate."""
    return config.Config().get_option(track_rates.OPTION, track_rates.AUTO)


def max_wait_from_config() -> float:
    return max_wait_min(config.Config())


def run(
    mount_queue: Queue,
    console_queue: Queue,
    shared_state: SharedStateObj,
    log_queue: Optional[Queue],
):
    """Process target for mount control. It runs while PiFinder runs, idle
    while mount control is off."""
    if log_queue is not None:
        MultiprocLogging.configurer(log_queue)
    mount_control = MountControlIndi(
        mount_queue,
        console_queue,
        shared_state,
        log_queue,
        settings_from_config(),
        rate_sign_store=RateSignStore(utils.data_dir / RATE_SIGNS_FILE_NAME),
        motion_sign_store=RateSignStore(
            utils.data_dir / motion_signs.FILE_NAME, keys=(motion_signs.STORE_KEY,)
        ),
        known_port_store=KnownPortStore(utils.data_dir / KNOWN_PORT_FILE_NAME),
        model_store=learning_model.ModelStore(
            utils.data_dir / learning_model.FILE_NAME
        ),
        indi_port=indi_drivers.server_port(),
    )
    mount_control.apply_service()
    try:
        mount_control.run()
    except KeyboardInterrupt:
        logger.info("Shutting down MountControlIndi.")
        raise
