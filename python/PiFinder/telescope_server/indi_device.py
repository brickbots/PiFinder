"""PiFinder as an INDI telescope device.

INDI clients such as SkySafari 7 and KStars connect to the public indiserver
and see a telescope device named "PiFinder". Its position is the plate solve,
so it shows where the telescope really points. A target from a client goes to
PiFinder mount control, or to the PiFinder screen when there is no mount.

This process speaks the driver side of the INDI protocol on a Unix socket.
indiserver runs a relay driver (socat) that connects to the socket. The relay
retries the connect, so a PiFinder restart does not stop indiserver. A chained
remote device ("PiFinder@host:port") is not used: when its connect fails,
indiserver exits.
"""

import datetime
import logging
import os
import socket
import tempfile
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from multiprocessing import Queue
from pathlib import Path
from typing import Any, Optional, TypeGuard, cast
from xml.sax.saxutils import escape

from PiFinder import calc_utils, config
from PiFinder.mount_client import track_rates
from PiFinder.mount_client.indi_client import (
    TELESCOPE_INTERFACE,
    parse_number,
    quoteattr,
)
from PiFinder.mount_client.control import angular_distance
from PiFinder.multiproclogging import MultiprocLogging
from PiFinder.telescope_server.lx200 import push_target
from PiFinder.types.mount import UNCONNECTED_PHASES, MountStatus

logger = logging.getLogger("IndiDevice")

DEVICE = "PiFinder"
SOCKET_ENV = "PIFINDER_INDI_SOCKET"
# The device looks for a new position this often, and sends it when it
# changed. The IMU moves the position between two plate solves, so a client
# sees a smooth move. An unchanged position goes out once per heartbeat.
UPDATE_PERIOD_S = 0.25
POSITION_HEARTBEAT_S = 1.0
_RECV_SIZE = 65536
# A goto shows Busy at least this long, because the mount process needs
# some time to publish the new phase.
GOTO_BUSY_MIN_S = 3.0
# Plate solving stops while the mount moves, so the position from the last
# solve stays behind. When the mount reports that it moved more than this
# since that solve, the position is the mount position with the offset of
# the last solve (solve minus mount), until the next solve.
MOUNT_MOVED_DEG = 0.05
# A client Align (a sync) is a PiFinder alignment: the eyepiece is on the
# object. The object must be near the camera center, else the user aligned
# on the wrong object. The camera field of view is about 10 degrees.
ALIGN_MAX_DEG = 5.0
# A client Tracking or Track Mode change shows at once. The mount status
# shows it after the main process and the mount process applied the
# setting, at most this long after the change.
TRACKING_APPLY_S = 3.0
TRACKING_OPTION = "mount_control_tracking"
# A client Park or Unpark shows Busy until the mount status shows the new
# park state, at most this long.
PARK_TIMEOUT_S = 10.0
# The labels of the TELESCOPE_TRACK_MODE elements (track_rates.INDI_TRACK_MODES).
TRACK_MODE_LABELS = {
    track_rates.SIDEREAL: "Sidereal",
    track_rates.LUNAR: "Lunar",
    track_rates.SOLAR: "Solar",
}
# The elements of TELESCOPE_MOUNT_TYPE, as in the INDI telescope base.
MOUNT_TYPES = (("ALTAZ", "ALTAZ"), ("EQ_FORK", "Fork (Eq)"), ("EQ_GEM", "GEM"))

# Vectors that go out to the clients when their values or state change.
_ON_CHANGE = (
    "TELESCOPE_TRACK_MODE",
    "TELESCOPE_PARK",
    "TARGET_EOD_COORD",
    "TELESCOPE_MOUNT_TYPE",
)

MOTION_VECTORS = ("TELESCOPE_MOTION_NS", "TELESCOPE_MOTION_WE")
_MOVING_PHASES = (
    "MOUNT_TARGET_ACQUISITION_MOVE",
    "MOUNT_TARGET_ACQUISITION_REFINE",
    "MOUNT_SPIRAL_SEARCH",
    "MOUNT_RA_ROTATION",
    "MOUNT_TARGET_FOLLOW",
)


def socket_path() -> Path:
    default = Path(tempfile.gettempdir()) / "pifinder-indi.sock"
    return Path(os.environ.get(SOCKET_ENV, default))


@dataclass
class Vector:
    """One property vector of the device."""

    name: str
    type: str  # "Number", "Switch" or "Text"
    label: str
    group: str
    perm: str
    values: dict[str, float | bool | str]
    labels: dict[str, str]
    state: str = "Idle"
    rule: str = ""
    # Number elements: (format, min, max, step).
    formats: dict[str, tuple[str, float, float, float]] = field(default_factory=dict)


def _number(name, label, group, perm, elements) -> Vector:
    """elements: (name, label, format, min, max, value)."""
    return Vector(
        name=name,
        type="Number",
        label=label,
        group=group,
        perm=perm,
        values={e[0]: e[5] for e in elements},
        labels={e[0]: e[1] for e in elements},
        formats={e[0]: (e[2], e[3], e[4], 0.0) for e in elements},
    )


def _switch(name, label, group, rule, elements, perm="rw") -> Vector:
    """elements: (name, label, on)."""
    return Vector(
        name=name,
        type="Switch",
        label=label,
        group=group,
        perm=perm,
        rule=rule,
        values={e[0]: e[2] for e in elements},
        labels={e[0]: e[1] for e in elements},
    )


def _text(name, label, group, perm, elements) -> Vector:
    """elements: (name, label, value)."""
    return Vector(
        name=name,
        type="Text",
        label=label,
        group=group,
        perm=perm,
        values={e[0]: e[2] for e in elements},
        labels={e[0]: e[1] for e in elements},
    )


def _value_text(vector: Vector, value: float | bool | str) -> str:
    if vector.type == "Switch":
        return "On" if value else "Off"
    if vector.type == "Number":
        return format(float(value), ".10g")
    return escape(str(value))


def _key(vector: Vector) -> tuple:
    """What a client sees of a vector: its values and its state."""
    return tuple(vector.values.values()), vector.state


def _connected(status: Optional[MountStatus]) -> TypeGuard[MountStatus]:
    """True when this current status is from a connected mount."""
    return status is not None and status.phase not in UNCONNECTED_PHASES


def _timestamp() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())


class IndiDevice:
    """The properties of the PiFinder device and the answers to client
    messages. It does no socket I/O: every method returns the XML to send."""

    def __init__(
        self,
        shared_state,
        mount_queue: Queue,
        ui_queue: Queue,
        clock: Callable[[], float] = time.monotonic,
        load_config: Callable[[], Any] = config.Config,
    ) -> None:
        self.shared_state = shared_state
        self.mount_queue = mount_queue
        self.ui_queue = ui_queue
        self.clock = clock
        self.load_config = load_config
        # The Tracking value that a client set, and the time, until the
        # mount status shows it (TRACKING_APPLY_S).
        self._tracking_request: Optional[tuple[bool, float]] = None
        # The track rate that a client set, and the time, until the mount
        # status shows it (TRACKING_APPLY_S).
        self._track_rate_request: Optional[tuple[str, float]] = None
        self._goto_time: Optional[float] = None
        # The error_count of the mount status when the goto started.
        self._goto_errors = 0
        self._location_key: Optional[tuple[float, float, float]] = None
        self._tracking_sent: Optional[bool] = None
        self._position_sent: Optional[tuple] = None
        self._position_time = 0.0
        # Solve minus mount (RA, Dec in degrees, of date), the mount position
        # at that solve, and the solve time.
        self._mount_offset: Optional[tuple[float, float]] = None
        self._offset_mount: Optional[tuple[float, float]] = None
        self._offset_solve: object = None
        # A client Park (True) or Unpark (False), its time and the
        # error_count of the mount status at that time, until the mount
        # status shows it or PARK_TIMEOUT_S passed.
        self._park_request: Optional[tuple[bool, float, int]] = None
        # The message of a Park or Unpark that failed, for the next update.
        self._park_failed = ""
        # The key (_key) that the clients last got of the vectors that go
        # out on a change.
        self._sent: dict[str, tuple] = {}
        main = "Main Control"
        motion = "Motion Control"
        site = "Site Management"
        # TELESCOPE_MOUNT_TYPE is in self.vectors once the mount type is
        # known.
        self._mount_type = _switch(
            "TELESCOPE_MOUNT_TYPE",
            "Mount Type",
            motion,
            "OneOfMany",
            [(name, label, False) for name, label in MOUNT_TYPES],
            perm="ro",
        )
        self.vectors: dict[str, Vector] = {
            v.name: v
            for v in (
                _switch(
                    "CONNECTION",
                    "Connection",
                    main,
                    "OneOfMany",
                    [("CONNECT", "Connect", False), ("DISCONNECT", "Disconnect", True)],
                ),
                _text(
                    "DRIVER_INFO",
                    "Driver Info",
                    "General Info",
                    "ro",
                    [
                        ("DRIVER_NAME", "Name", "PiFinder"),
                        ("DRIVER_EXEC", "Exec", "indi_pifinder"),
                        ("DRIVER_VERSION", "Version", "0.1"),
                        ("DRIVER_INTERFACE", "Interface", str(TELESCOPE_INTERFACE)),
                    ],
                ),
                _number(
                    "EQUATORIAL_EOD_COORD",
                    "Eq. Coordinates",
                    main,
                    "rw",
                    [
                        ("RA", "RA (hh:mm:ss)", "%010.6m", 0.0, 24.0, 0.0),
                        ("DEC", "DEC (dd:mm:ss)", "%010.6m", -90.0, 90.0, 0.0),
                    ],
                ),
                _switch(
                    "ON_COORD_SET",
                    "On Set",
                    main,
                    "OneOfMany",
                    [
                        ("TRACK", "Track", True),
                        ("SLEW", "Slew", False),
                        ("SYNC", "Sync", False),
                    ],
                ),
                _switch(
                    "TELESCOPE_ABORT_MOTION",
                    "Abort Motion",
                    main,
                    "AtMostOne",
                    [("ABORT", "Abort", False)],
                ),
                _switch(
                    "TELESCOPE_MOTION_NS",
                    "Motion N/S",
                    motion,
                    "AtMostOne",
                    [
                        ("MOTION_NORTH", "North", False),
                        ("MOTION_SOUTH", "South", False),
                    ],
                ),
                _switch(
                    "TELESCOPE_MOTION_WE",
                    "Motion W/E",
                    motion,
                    "AtMostOne",
                    [("MOTION_WEST", "West", False), ("MOTION_EAST", "East", False)],
                ),
                _switch(
                    "TELESCOPE_SLEW_RATE",
                    "Slew Rate",
                    motion,
                    "OneOfMany",
                    [
                        ("1x", "Guide", False),
                        ("2x", "Centering", False),
                        ("3x", "Find", True),
                        ("4x", "Max", False),
                    ],
                ),
                _switch(
                    "TELESCOPE_TRACK_STATE",
                    "Tracking",
                    main,
                    "OneOfMany",
                    [("TRACK_ON", "On", False), ("TRACK_OFF", "Off", True)],
                ),
                _switch(
                    "TELESCOPE_TRACK_MODE",
                    "Track Mode",
                    main,
                    "OneOfMany",
                    [
                        (
                            track_rates.INDI_TRACK_MODES[rate],
                            TRACK_MODE_LABELS[rate],
                            rate == track_rates.SIDEREAL,
                        )
                        for rate in track_rates.TRACK_RATES
                    ],
                ),
                _switch(
                    "TELESCOPE_PARK",
                    "Parking",
                    main,
                    "OneOfMany",
                    [("PARK", "Park(ed)", False), ("UNPARK", "UnPark(ed)", False)],
                ),
                _number(
                    "TARGET_EOD_COORD",
                    "Slew Target",
                    motion,
                    "ro",
                    [
                        ("RA", "RA (hh:mm:ss)", "%010.6m", 0.0, 24.0, 0.0),
                        ("DEC", "DEC (dd:mm:ss)", "%010.6m", -90.0, 90.0, 0.0),
                    ],
                ),
                _number(
                    "GEOGRAPHIC_COORD",
                    "Location",
                    site,
                    "rw",
                    [
                        ("LAT", "Lat (dd:mm:ss)", "%010.6m", -90.0, 90.0, 0.0),
                        ("LONG", "Lon (dd:mm:ss)", "%010.6m", 0.0, 360.0, 0.0),
                        ("ELEV", "Elevation (m)", "%g", -200.0, 10000.0, 0.0),
                    ],
                ),
                _text(
                    "TIME_UTC",
                    "UTC",
                    site,
                    "rw",
                    [("UTC", "UTC Time", ""), ("OFFSET", "UTC Offset", "0")],
                ),
            )
        }

    # XML out

    def def_vector(self, vector: Vector) -> str:
        tag = f"def{vector.type}Vector"
        attrs = (
            f"device={quoteattr(DEVICE)} name={quoteattr(vector.name)} "
            f"label={quoteattr(vector.label)} group={quoteattr(vector.group)} "
            f"state={quoteattr(vector.state)} perm={quoteattr(vector.perm)} "
            f'timeout="60" timestamp={quoteattr(_timestamp())}'
        )
        if vector.rule:
            attrs += f" rule={quoteattr(vector.rule)}"
        lines = [f"<{tag} {attrs}>"]
        for element, value in vector.values.items():
            one = f"def{vector.type}"
            extra = ""
            if vector.type == "Number":
                fmt, low, high, step = vector.formats[element]
                extra = (
                    f" format={quoteattr(fmt)} min={quoteattr(str(low))}"
                    f" max={quoteattr(str(high))} step={quoteattr(str(step))}"
                )
            label = quoteattr(vector.labels[element])
            lines.append(
                f"  <{one} name={quoteattr(element)} label={label}{extra}>"
                f"{_value_text(vector, value)}</{one}>"
            )
        lines.append(f"</{tag}>\n")
        return "\n".join(lines)

    def set_vector(self, vector: Vector, message: str = "") -> str:
        tag = f"set{vector.type}Vector"
        attrs = (
            f"device={quoteattr(DEVICE)} name={quoteattr(vector.name)} "
            f"state={quoteattr(vector.state)} timestamp={quoteattr(_timestamp())}"
        )
        if message:
            attrs += f" message={quoteattr(message)}"
        lines = [f"<{tag} {attrs}>"]
        for element, value in vector.values.items():
            one = f"one{vector.type}"
            lines.append(
                f"  <{one} name={quoteattr(element)}>"
                f"{_value_text(vector, value)}</{one}>"
            )
        lines.append(f"</{tag}>\n")
        return "\n".join(lines)

    def all_defs(self) -> list[str]:
        self._refresh()
        for name in _ON_CHANGE:
            if name in self.vectors:
                self._sent[name] = _key(self.vectors[name])
        return [self.def_vector(v) for v in self.vectors.values()]

    def _answer(self, vector: Vector, alert: str = "") -> list[str]:
        """The answer to a client write of a vector that goes out on a
        change: the refreshed vector, or Alert with the message ``alert``.
        An Alert stays with the clients until the refreshed vector
        changes."""
        self._refresh()
        self._sent[vector.name] = _key(vector)
        if alert:
            vector.state = "Alert"
        return [self.set_vector(vector, alert)]

    # XML in

    def handle(self, elem: ET.Element) -> list[str]:
        """The answer to one top-level element from indiserver."""
        if elem.get("name") == "GEOGRAPHIC_COORD":
            # The values are the site: they do not go to the log.
            logger.info("INDI in: %s GEOGRAPHIC_COORD", elem.tag)
        else:
            logger.info("INDI in: %s", ET.tostring(elem, encoding="unicode").strip())
        if elem.tag == "getProperties":
            device = elem.get("device")
            if device and device != DEVICE:
                return []
            name = elem.get("name")
            if name:
                vector = self.vectors.get(name)
                return [self.def_vector(vector)] if vector else []
            return self.all_defs()
        if elem.get("device") != DEVICE:
            return []
        vector = self.vectors.get(elem.get("name", ""))
        if vector is None or elem.tag != f"new{vector.type}Vector":
            return []
        values: dict[str, float | bool | str] = {}
        for child in elem:
            element = child.get("name", "")
            if element not in vector.values:
                continue
            text = (child.text or "").strip()
            if vector.type == "Number":
                try:
                    values[element] = parse_number(text)
                except ValueError:
                    return [self.set_vector(vector, f"Bad number {text!r}")]
            elif vector.type == "Switch":
                values[element] = text == "On"
            else:
                values[element] = text
        return self._new_values(vector, values)

    def _new_values(
        self, vector: Vector, values: dict[str, float | bool | str]
    ) -> list[str]:
        name = vector.name
        if name in ("CONNECTION", "ON_COORD_SET", "TELESCOPE_SLEW_RATE"):
            self._set_switches(vector, values)
            vector.state = "Ok"
            return [self.set_vector(vector)]
        if name == "EQUATORIAL_EOD_COORD":
            return self._new_coordinates(values)
        if name == "TELESCOPE_ABORT_MOTION":
            abort = bool(values.get("ABORT"))
            vector.values["ABORT"] = False
            vector.state = "Ok"
            if not abort:
                return [self.set_vector(vector)]
            self._send_mount({"type": "stop_movement"})
            self._goto_time = None
            # The stop also ends a direction move: its switches go off, so
            # the next direction button moves only its own axis.
            return [self.set_vector(vector)] + self._clear_motion()
        if name in MOTION_VECTORS:
            return self._new_motion(vector, values)
        if name == "TELESCOPE_TRACK_STATE":
            return self._new_tracking(vector, values)
        if name == "TELESCOPE_TRACK_MODE":
            return self._new_track_mode(vector, values)
        if name == "TELESCOPE_PARK":
            return self._new_park(vector, values)
        # GEOGRAPHIC_COORD and TIME_UTC come from PiFinder (GPS or manual
        # entry). A client value is answered with PiFinder's.
        logger.info("Client sets %s, PiFinder keeps its own", name)
        self._refresh()
        vector.state = "Ok"
        return [self.set_vector(vector)]

    def _set_switches(self, vector: Vector, values: dict) -> None:
        """Apply the switch values of a client with the rule of the vector.
        A switch that goes on turns the other switches of a OneOfMany or
        AtMostOne vector off: a client can send only the switch that
        changes. A OneOfMany vector always has one switch on, so values
        with no switch on do not change it."""
        exclusive = vector.rule in ("OneOfMany", "AtMostOne")
        on = next((e for e in vector.values if values.get(e)), None)
        if exclusive and on is not None:
            for element in vector.values:
                vector.values[element] = element == on
        elif vector.rule != "OneOfMany":
            vector.values.update(values)

    def _motion_on(self) -> bool:
        """True when a direction switch is on."""
        return any(any(self.vectors[name].values.values()) for name in MOTION_VECTORS)

    def _clear_motion(self) -> list[str]:
        """Turn the direction switches off. Returns the messages for the
        vectors that changed."""
        out = []
        for name in MOTION_VECTORS:
            vector = self.vectors[name]
            if vector.state != "Busy" and not any(vector.values.values()):
                continue
            for element in vector.values:
                vector.values[element] = False
            vector.state = "Ok"
            out.append(self.set_vector(vector))
        return out

    def connection_closed(self) -> None:
        """The relay connection ended: no client can send the stop of a
        direction move or see a goto. Stop a direction move, so the next
        connection starts with the direction switches off."""
        if self._motion_on():
            logger.info("Relay connection ended in a direction move: stop")
            self._send_mount({"type": "motion_stop"})
        self._clear_motion()
        self._goto_time = None

    def _new_coordinates(self, values: dict) -> list[str]:
        vector = self.vectors["EQUATORIAL_EOD_COORD"]
        coord_set = self.vectors["ON_COORD_SET"].values
        if "RA" not in values or "DEC" not in values:
            vector.state = "Alert"
            return [self.set_vector(vector, "RA and DEC are both needed")]
        ra_hours, dec_deg = float(values["RA"]), float(values["DEC"])
        # A comparison with NaN is False, so NaN is out of range too.
        if not (0.0 <= ra_hours <= 24.0 and -90.0 <= dec_deg <= 90.0):
            vector.state = "Alert"
            return [self.set_vector(vector, "RA or DEC is out of range")]
        ra_deg = ra_hours * 15.0
        if coord_set["SYNC"]:
            return self._align(ra_deg, dec_deg)
        # The PiFinder shows the target, with or without a mount. The client
        # sends JNow; the catalogs are J2000.
        dt = self.shared_state.datetime()
        if dt is not None:
            ra_j2000, dec_j2000 = calc_utils.jnow_to_j2000(ra_deg, dec_deg, dt)
            push_target(self.ui_queue, ra_j2000, dec_j2000)
        status = self._mount_status()
        if _connected(status):
            # JNow, the coordinates of date that the mount uses. Mount control
            # refuses a goto of a parked mount and a goto below the altitude
            # limit, and shows why on the PiFinder.
            self._send_mount(
                {
                    "type": "goto_target",
                    "ra": ra_deg,
                    "dec": dec_deg,
                    "track_rate": self._goto_track_rate(),
                }
            )
            if status.parked:
                vector.state = "Alert"
                return [self.set_vector(vector, "Mount parked")]
            self._goto_time = self.clock()
            self._goto_errors = status.error_count
            vector.state = "Busy"
            return [self.set_vector(vector)]
        if dt is None:
            vector.state = "Alert"
            return [self.set_vector(vector, "PiFinder has no time")]
        vector.state = "Ok"
        return [self.set_vector(vector, "No mount: target is on the PiFinder")]

    def _align(self, ra_deg: float, dec_deg: float) -> list[str]:
        """A client Align: the eyepiece is on the object at RA/Dec (JNow).
        The main process does the PiFinder alignment and shows the result.
        The mount is not synced: mount control syncs it to the plate solve."""
        vector = self.vectors["EQUATORIAL_EOD_COORD"]
        vector.state = "Alert"
        dt = self.shared_state.datetime()
        if dt is None:
            return [self.set_vector(vector, "PiFinder has no time")]
        solution = self.shared_state.solution()
        if not (solution and solution.has_pointing()):
            return [self.set_vector(vector, "No align: PiFinder has no plate solve")]
        camera = solution.pointing.camera.estimate or solution.pointing.aligned.estimate
        ra_j2000, dec_j2000 = calc_utils.jnow_to_j2000(ra_deg, dec_deg, dt)
        distance = angular_distance(
            ra_j2000, dec_j2000, float(camera.RA), float(camera.Dec)
        )
        if distance > ALIGN_MAX_DEG:
            return [
                self.set_vector(
                    vector,
                    f"No align: the object is {distance:.0f} degrees "
                    "from the PiFinder camera center",
                )
            ]
        logger.info("Align on RA %.4f Dec %.4f (J2000)", ra_j2000, dec_j2000)
        self.ui_queue.put(("align_on_radec", ra_j2000, dec_j2000))
        vector.state = "Ok"
        return [self.set_vector(vector, "PiFinder aligns on the object")]

    def _new_motion(self, vector: Vector, values: dict) -> list[str]:
        self._set_switches(vector, values)
        status = self._mount_status()
        if not _connected(status):
            for element in vector.values:
                vector.values[element] = False
            vector.state = "Alert"
            return [self.set_vector(vector, "No mount")]
        ns = self.vectors["TELESCOPE_MOTION_NS"].values
        we = self.vectors["TELESCOPE_MOTION_WE"].values
        north = float(bool(ns["MOTION_NORTH"])) - float(bool(ns["MOTION_SOUTH"]))
        east = float(bool(we["MOTION_EAST"])) - float(bool(we["MOTION_WEST"]))
        if north or east:
            self._goto_time = None
            self._send_mount(
                {
                    "type": "motion_start",
                    "north": north,
                    "east": east,
                    "rate": self._slew_rate(),
                }
            )
            if status.parked:
                for element in vector.values:
                    vector.values[element] = False
                vector.state = "Alert"
                return [self.set_vector(vector, "Mount parked")]
            vector.state = "Busy"
        else:
            self._send_mount({"type": "motion_stop"})
            vector.state = "Ok"
        return [self.set_vector(vector)]

    def _new_tracking(self, vector: Vector, values: dict) -> list[str]:
        """A client Tracking On or Off sets the Tracking setting of mount
        control. The mount process applies it at once, a parked mount at
        its unpark."""
        status = self._mount_status()
        if not _connected(status):
            self._refresh()
            vector.state = "Alert"
            return [self.set_vector(vector, "No mount")]
        self._set_switches(vector, values)
        on = bool(vector.values["TRACK_ON"])
        logger.info("Client sets the Tracking setting %s", "on" if on else "off")
        self.load_config().set_option(TRACKING_OPTION, on)
        # The main process reloads the config, and the mount process applies
        # the setting.
        self.ui_queue.put("reload_config")
        if status.parked:
            self._refresh()
            return [self.set_vector(vector, "Mount parked: tracking follows at unpark")]
        self._tracking_request = (on, self.clock())
        self._refresh()
        return [self.set_vector(vector)]

    def _new_track_mode(self, vector: Vector, values: dict) -> list[str]:
        """A client track mode sets the Track Rate setting to that rate, as
        the PiFinder menu does: the mount process applies it at once, with
        tracking off at the next tracking on. INDI has no Auto element, so
        a client sets a fixed rate."""
        if not _connected(self._mount_status()):
            return self._answer(vector, "No mount")
        self._set_switches(vector, values)
        rate = next(
            (
                rate
                for rate, mode in track_rates.INDI_TRACK_MODES.items()
                if vector.values[mode]
            ),
            None,
        )
        if rate is None:
            return self._answer(vector)
        logger.info("Client sets the Track Rate setting to %s", rate)
        self.load_config().set_option(track_rates.OPTION, rate)
        # The main process reloads the config, so the menu shows the rate.
        self.ui_queue.put("reload_config")
        self._send_mount({"type": "set_track_rate", "rate": rate})
        self._track_rate_request = (rate, self.clock())
        return self._answer(vector)

    def _goto_track_rate(self) -> str:
        """The track rate of a client goto: a fixed Track Rate setting, else
        sidereal. The device does not know the object of a client goto."""
        setting = self.load_config().get_option(track_rates.OPTION, track_rates.AUTO)
        return track_rates.rate_for_object(setting, None)

    def _track_rate_shown(self, status: Optional[MountStatus]) -> Optional[str]:
        """The track rate of the mount status (MountStatus.track_rate), or
        None without a mount. A client change shows at once, until the
        mount status shows it or TRACKING_APPLY_S passed."""
        if not _connected(status):
            self._track_rate_request = None
            return None
        rate = status.track_rate
        if self._track_rate_request is not None:
            wanted, since = self._track_rate_request
            if rate != wanted and self.clock() - since < TRACKING_APPLY_S:
                return wanted
            self._track_rate_request = None
        return rate

    def _new_park(self, vector: Vector, values: dict) -> list[str]:
        """A client Park or Unpark goes to mount control. The PiFinder asks
        no confirmation: the client write is the confirmation."""
        self._park_request = None
        self._park_failed = ""
        status = self._mount_status()
        if not _connected(status):
            return self._answer(vector, "No mount")
        self._set_switches(vector, values)
        park = bool(vector.values["PARK"])
        if park != status.parked:
            self._send_mount({"type": "park" if park else "unpark"})
            self._park_request = (park, self.clock(), status.error_count)
        return self._answer(vector)

    def _tracking_shown(self, status: Optional[MountStatus]) -> bool:
        """True when the mount tracks: connected, not parked, and the
        Tracking setting on or tracking on for the RA rotations of the
        polar alignment (MountStatus.tracking_off). A client change shows
        at once, until the mount status shows it or TRACKING_APPLY_S
        passed."""
        on = _connected(status) and not status.parked and not status.tracking_off
        if self._tracking_request is not None:
            wanted, since = self._tracking_request
            if on != wanted and self.clock() - since < TRACKING_APPLY_S:
                return wanted
            self._tracking_request = None
        return on

    def _slew_rate(self) -> float:
        """The Slew Rate that the client selected, from 0 (Guide) to 1
        (Max)."""
        values = list(self.vectors["TELESCOPE_SLEW_RATE"].values.values())
        selected = next((i for i, on in enumerate(values) if on), len(values) // 2)
        return selected / (len(values) - 1)

    def _send_mount(self, command: dict) -> None:
        logger.info("Mount command: %s", command)
        self.mount_queue.put(command)

    # Shared state

    def _mount_status(self) -> Optional[MountStatus]:
        """The mount status, or None when it is not current. Each call reads
        it from the shared state, so a refresh or a client write reads it
        one time and gives it to the methods below."""
        status = self.shared_state.mount_status()
        if status is None or status.is_stale(self.clock()):
            return None
        return status

    def _position_state(self, has_pointing: bool, status: Optional[MountStatus]) -> str:
        now = self.clock()
        if self._goto_time is not None:
            moving = status is not None and status.phase in _MOVING_PHASES
            if moving or now - self._goto_time < GOTO_BUSY_MIN_S:
                return "Busy"
            self._goto_time = None
            # Only a fault after the start of this goto: an older fault
            # stays in the status until the next good connect.
            if status is not None and status.error_count != self._goto_errors:
                return "Alert"
        return "Ok" if has_pointing else "Idle"

    def _refresh_park(self, status: Optional[MountStatus]) -> None:
        """PARK or UNPARK from the mount status, Busy while a client Park or
        Unpark waits for it. A new fault or the timeout ends the wait with
        a message for the next update (_park_failed)."""
        vector = self.vectors["TELESCOPE_PARK"]
        connected = _connected(status)
        parked = status is not None and connected and status.parked
        if self._park_request is not None:
            park, since, errors = self._park_request
            if status is not None and status.error_count != errors:
                self._park_failed = status.error or "Mount fault"
            elif not connected:
                self._park_failed = "No mount"
            elif parked != park and self.clock() - since < PARK_TIMEOUT_S:
                vector.values["PARK"] = park
                vector.values["UNPARK"] = not park
                vector.state = "Busy"
                return
            elif parked != park:
                self._park_failed = (
                    "Mount did not park" if park else "Mount did not unpark"
                )
            self._park_request = None
        vector.values["PARK"] = parked
        vector.values["UNPARK"] = connected and not parked
        vector.state = "Ok" if connected else "Idle"

    def _refresh_mount(self, status: Optional[MountStatus]) -> None:
        """The track mode, the goto target and the mount type from the
        mount status. Without a mount the track mode keeps its last value.
        With tracking off it is the rate that tracking on uses, and its
        state stays Ok: TELESCOPE_TRACK_STATE shows that the mount does not
        track."""
        connected = _connected(status)
        mode = self.vectors["TELESCOPE_TRACK_MODE"]
        rate = self._track_rate_shown(status)
        if rate in track_rates.INDI_TRACK_MODES:
            for each, element in track_rates.INDI_TRACK_MODES.items():
                mode.values[element] = each == rate
        mode.state = "Ok" if connected else "Idle"

        target = self.vectors["TARGET_EOD_COORD"]
        target.state = "Idle"
        if (
            connected
            and status is not None
            and status.target_ra_deg is not None
            and status.target_dec_deg is not None
        ):
            target.values["RA"] = float(status.target_ra_deg) / 15.0
            target.values["DEC"] = float(status.target_dec_deg)
            target.state = "Ok"

        mount_type = self._mount_type
        kind = status.mount_type if connected and status is not None else ""
        if kind in mount_type.values:
            for element in mount_type.values:
                mount_type.values[element] = element == kind
            mount_type.state = "Ok"
            self.vectors.setdefault(mount_type.name, mount_type)
        else:
            mount_type.state = "Idle"

    def _mount_position(
        self, status: Optional[MountStatus]
    ) -> Optional[tuple[float, float]]:
        """The mount position of date in degrees, or None."""
        if status is None or status.ra_deg is None or status.dec_deg is None:
            return None
        return float(status.ra_deg), float(status.dec_deg)

    def _learn_offset(
        self,
        solution,
        solve: tuple[float, float],
        status: Optional[MountStatus],
    ) -> None:
        """Keep solve minus mount from a new solve while the mount stands
        still."""
        mount = self._mount_position(status)
        if mount is None or status is None or status.phase in _MOVING_PHASES:
            return
        solve_time = getattr(solution, "last_solve_success", None)
        if solve_time == self._offset_solve and self._offset_mount is not None:
            return
        self._offset_solve = solve_time
        self._mount_offset = (
            (solve[0] - mount[0] + 180.0) % 360.0 - 180.0,
            solve[1] - mount[1],
        )
        self._offset_mount = mount

    def _shown_position(
        self, solve: Optional[tuple[float, float]], status: Optional[MountStatus]
    ) -> Optional[tuple[float, float]]:
        """The position for the clients: the solve, or the mount position
        with the solve offset after the mount moved."""
        mount = self._mount_position(status)
        if mount is not None and self._mount_offset is not None:
            assert self._offset_mount is not None
            if angular_distance(*mount, *self._offset_mount) > MOUNT_MOVED_DEG:
                d_ra, d_dec = self._mount_offset
                dec = max(-90.0, min(90.0, mount[1] + d_dec))
                return (mount[0] + d_ra) % 360.0, dec
        if solve is not None:
            return solve
        # No solve yet: the mount's own position.
        return mount

    def _refresh(self) -> None:
        """Copy the position, location and time into the vectors."""
        position = self.vectors["EQUATORIAL_EOD_COORD"]
        solution = self.shared_state.solution()
        dt = self.shared_state.datetime()
        status = self._mount_status()
        solve = None
        if solution and dt and solution.has_pointing():
            estimate = solution.pointing.aligned.estimate
            solve = calc_utils.j2000_to_jnow(
                float(estimate.RA), float(estimate.Dec), dt
            )
            self._learn_offset(solution, solve, status)
        shown = self._shown_position(solve, status)
        if shown is not None:
            position.values["RA"] = shown[0] / 15.0
            position.values["DEC"] = shown[1]
        position.state = self._position_state(shown is not None, status)

        tracking = self.vectors["TELESCOPE_TRACK_STATE"]
        on = self._tracking_shown(status)
        tracking.values["TRACK_ON"] = on
        tracking.values["TRACK_OFF"] = not on
        tracking.state = "Ok" if on else "Idle"
        self._refresh_park(status)
        self._refresh_mount(status)

        location = self.shared_state.location()
        if location is not None and location.lock:
            site = self.vectors["GEOGRAPHIC_COORD"]
            site.values["LAT"] = location.lat
            site.values["LONG"] = location.lon % 360.0
            site.values["ELEV"] = location.altitude
            site.state = "Ok"
        if dt is not None:
            clock = self.vectors["TIME_UTC"]
            clock.values["UTC"] = dt.astimezone(datetime.timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%S"
            )
            clock.state = "Ok"

    def updates(self) -> list[str]:
        """The periodic updates: the position on a change or a heartbeat,
        the tracking state, the site and the _ON_CHANGE vectors on a
        change."""
        self._refresh()
        out = []
        position = self.vectors["EQUATORIAL_EOD_COORD"]
        shown = (position.values["RA"], position.values["DEC"], position.state)
        now = self.clock()
        if shown != self._position_sent or now - self._position_time >= (
            POSITION_HEARTBEAT_S
        ):
            self._position_sent = shown
            self._position_time = now
            out.append(self.set_vector(position))
        tracking = self.vectors["TELESCOPE_TRACK_STATE"]
        if tracking.values["TRACK_ON"] != self._tracking_sent:
            self._tracking_sent = bool(tracking.values["TRACK_ON"])
            out.append(self.set_vector(tracking))
        site = self.vectors["GEOGRAPHIC_COORD"]
        key = (
            float(site.values["LAT"]),
            float(site.values["LONG"]),
            float(site.values["ELEV"]),
        )
        if key != self._location_key:
            self._location_key = key
            out.append(self.set_vector(site))
            out.append(self.set_vector(self.vectors["TIME_UTC"]))
        for name in _ON_CHANGE:
            vector = self.vectors.get(name)
            if vector is None:
                continue
            key = _key(vector)
            if name == "TELESCOPE_PARK" and self._park_failed:
                # The clients keep the Alert until the park state changes.
                self._sent[name] = key
                vector.state = "Alert"
                out.append(self.set_vector(vector, self._park_failed))
                self._park_failed = ""
                continue
            if key == self._sent.get(name):
                continue
            # The mount type needs a definition when the clients do not
            # know it yet.
            new = vector is self._mount_type and name not in self._sent
            self._sent[name] = key
            out.append(self.def_vector(vector) if new else self.set_vector(vector))
        return out


def _elements(sock: socket.socket, on_idle: Callable[[], None]) -> Iterator[ET.Element]:
    """The top-level XML elements from the socket. on_idle runs when no data
    came for UPDATE_PERIOD_S. The iterator ends when the peer closes."""
    parser = ET.XMLPullParser(events=("start", "end"))
    parser.feed(b"<indi>")
    root: Optional[ET.Element] = None
    depth = 0
    sock.settimeout(UPDATE_PERIOD_S)
    while True:
        try:
            data = sock.recv(_RECV_SIZE)
        except socket.timeout:
            on_idle()
            continue
        if not data:
            return
        try:
            parser.feed(data)
            events = cast(Iterator[tuple[str, object]], parser.read_events())
            for event, elem in events:
                if not isinstance(elem, ET.Element):
                    continue
                if event == "start":
                    depth += 1
                    if depth == 1:
                        root = elem
                    continue
                depth -= 1
                if depth == 1:
                    yield elem
                    if root is not None:
                        root.remove(elem)
        except ET.ParseError as exc:
            logger.error("INDI XML parse error, parser reset: %s", exc)
            parser = ET.XMLPullParser(events=("start", "end"))
            parser.feed(b"<indi>")
            root = None
            depth = 0


def serve_connection(conn: socket.socket, device: IndiDevice) -> None:
    last_update = 0.0

    def send(messages: list[str]) -> None:
        if messages:
            conn.sendall("".join(messages).encode("utf-8"))

    def update() -> None:
        nonlocal last_update
        if time.monotonic() - last_update >= UPDATE_PERIOD_S:
            last_update = time.monotonic()
            send(device.updates())

    try:
        send(device.all_defs())
        for elem in _elements(conn, update):
            send(device.handle(elem))
            update()
    except (BrokenPipeError, ConnectionResetError):
        # The relay closed the socket: indiserver stopped or restarts it.
        return
    finally:
        device.connection_closed()


def run(shared_state, mount_queue: Queue, ui_queue: Queue, log_queue) -> None:
    """Process target: serve the relay driver of indiserver, one connection
    at a time."""
    MultiprocLogging.configurer(log_queue)
    device = IndiDevice(shared_state, mount_queue, ui_queue)
    path = socket_path()
    while True:
        try:
            path.unlink(missing_ok=True)
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
                server.bind(str(path))
                server.listen(1)
                logger.info("INDI device listens on %s", path)
                while True:
                    conn, _address = server.accept()
                    logger.info("indiserver relay connected")
                    with conn:
                        try:
                            serve_connection(conn, device)
                        except OSError as exc:
                            logger.warning("INDI relay connection failed: %s", exc)
                    logger.info("indiserver relay disconnected")
        except KeyboardInterrupt:
            logger.info("INDI device shutting down")
            break
        except Exception:
            logger.exception("INDI device failed, restart in 5 seconds")
            time.sleep(5)
