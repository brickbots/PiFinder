"""The sky simulator: plate solves with no sky and no camera.

The integrator takes its solves from here instead of the solver while it
runs (``--sky-sim``). A pointing source tells where the telescope points.
The solve model then adds a pointing error, noise and failures, and makes
SuccessfulSolve/FailedSolve messages from the result.

Pointing sources ("source" in the settings):

- "mount": the position of an INDI mount (normally the INDI telescope
  simulator), so goto, refine, sync and drift compensation behave as on a
  real sky. The reported position includes the syncs. The simulator keeps
  the sum of the sync jumps, so physical = reported - syncs. A sync shows
  as a jump of the reported position while the mount is not slewing. The
  simulator watches every position update of the driver for this, so a
  short slew between two solves still counts as a slew. While the mount
  slews (state Busy) or moves with the direction keys
  (TELESCOPE_MOTION_NS/WE on), a solve fails: the frame has blur. Such a
  move is not a sync.
  The reported RA also depends on the longitude that the mount has
  (GEOGRAPHIC_COORD): RA = local sidereal time - hour angle. The telescope
  is at the true location (the ``location`` callable, normally the
  PiFinder location). So physical RA = reported RA + true longitude -
  mount longitude - syncs. A new location of the mount is not a sync. The
  telescope simulator takes the sidereal time from the system clock, so
  TIME_UTC does not move the reported RA.
- "fixed_radec": a tracking telescope on one J2000 position.
- "fixed_altaz": a telescope that does not move, for example a Dobsonian.
  The sky drifts through the view.
- "path": timed waypoints, each a J2000 position ("ra", "dec") or an
  alt/az position ("alt", "az"). The telescope moves in a straight line
  between two waypoints and stays on the last one. A solve fails while the
  telescope moves faster than "blur_deg_s".

The alt/az sources need the observer location: "lat_deg" and "lon_deg" in
the settings, or else the location of PiFinder.

In all sources, the telescope points at the source position + pointing
error (a fixed offset that a scenario can change) + noise. A polar error
(polar_error_alt_deg, polar_error_az_deg) turns the mount frame, so that
its pole is the polar axis of the mount. A solve also fails at the failure
rate (clouds, too few stars).

The settings come from a JSON file, or a scenario name: NAME loads
sky_sim/NAME.json in the repository. "events" change settings at a time in
seconds after the start, for example clouds:

    {"rate_hz": 1.0, "offset_ra_deg": 1.5, "offset_dec_deg": -0.8,
     "noise_arcsec": 10, "failure_rate": 0.05, "seed": 1,
     "events": [{"t": 40, "failure_rate": 1.0}, {"t": 60, "failure_rate": 0.05}]}
"""

import dataclasses
import datetime
import json
import logging
import math
import random
import threading
import time
from pathlib import Path
from typing import Callable, Optional, Union

import numpy as np

from PiFinder import calc_utils, indi_drivers, utils
from PiFinder.polar_alignment import attitude_mat, extract_plate_solve
from PiFinder.indi_client import TELESCOPE_INTERFACE, IndiClient, IndiProperty
from PiFinder.state import Location
from PiFinder.types.positioning import (
    FailedSolve,
    Pointing,
    SolveDiagnostics,
    SuccessfulSolve,
)

logger = logging.getLogger("SkySim")

POSITION = "EQUATORIAL_EOD_COORD"
LOCATION = "GEOGRAPHIC_COORD"
# A jump of the reported position larger than this while the mount does not
# slew is a sync. Sidereal tracking keeps the EOD position still.
SYNC_JUMP_DEG = 0.02
# Properties of a continuous move. While one is on, a jump is motion.
MOTION_PROPERTIES = ("TELESCOPE_MOTION_NS", "TELESCOPE_MOTION_WE")
# After a continuous move stops, the mount can still coast this long.
MOTION_COAST_S = 2.0
SOURCES = ("mount", "fixed_radec", "fixed_altaz", "path")
SCENARIO_DIR = utils.pifinder_dir / "sky_sim"
# The time step to measure the speed of a path.
SPEED_DT_S = 0.2

# The PiFinder location, or None if not known.
LocationFn = Callable[[], Optional[Location]]
# The observer (lat, lon) in degrees, or None if not known.
ObserverFn = Callable[[], Optional[tuple[float, float]]]
# (JNow RA, JNow Dec, moving) in degrees, or None if not known.
SourcePosition = Optional[tuple[float, float, bool]]


@dataclasses.dataclass
class SkySimSettings:
    source: str = "mount"
    rate_hz: float = 1.0
    offset_ra_deg: float = 1.5
    offset_dec_deg: float = -0.8
    noise_arcsec: float = 10.0
    failure_rate: float = 0.0
    roll_deg: float = 0.0
    # The polar axis of the mount points this much higher and this much
    # farther east than the pole. It needs the site latitude and longitude.
    polar_error_alt_deg: float = 0.0
    polar_error_az_deg: float = 0.0
    latitude_deg: Optional[float] = None
    longitude_deg: Optional[float] = None
    seed: Optional[int] = None
    # "mount"
    indi_host: str = "localhost"
    indi_port: int = dataclasses.field(default_factory=indi_drivers.server_port)
    # "fixed_radec" (J2000)
    ra_deg: Optional[float] = None
    dec_deg: Optional[float] = None
    # "fixed_altaz"
    alt_deg: Optional[float] = None
    az_deg: Optional[float] = None
    # "path"
    path: list = dataclasses.field(default_factory=list)
    blur_deg_s: float = 2.0
    # The observer location for the alt/az sources. None: PiFinder's.
    lat_deg: Optional[float] = None
    lon_deg: Optional[float] = None
    events: list = dataclasses.field(default_factory=list)

    @classmethod
    def load(cls, source: Union[str, Path, None]) -> "SkySimSettings":
        """From a JSON file or a scenario name, or the defaults for None or
        "default"."""
        if source is None or str(source) == "default":
            return cls()
        path = Path(source)
        if not path.is_file() and (SCENARIO_DIR / f"{source}.json").is_file():
            path = SCENARIO_DIR / f"{source}.json"
        values = json.loads(path.read_text())
        known = {f.name for f in dataclasses.fields(cls)}
        unknown = set(values) - known
        if unknown:
            raise ValueError(f"unknown sky simulator settings: {sorted(unknown)}")
        settings = cls(**values)
        settings.check()
        return settings

    def check(self) -> None:
        """Raise ValueError if the source has not got the values it needs."""
        if self.source not in SOURCES:
            raise ValueError(f"sky simulator source must be one of {SOURCES}")
        if self.source == "fixed_radec" and None in (self.ra_deg, self.dec_deg):
            raise ValueError("source fixed_radec needs ra_deg and dec_deg")
        if self.source == "fixed_altaz" and None in (self.alt_deg, self.az_deg):
            raise ValueError("source fixed_altaz needs alt_deg and az_deg")
        if self.source == "path":
            if not self.path:
                raise ValueError("source path needs waypoints in path")
            for point in self.path:
                if "t" not in point or not (
                    {"ra", "dec"} <= set(point) or {"alt", "az"} <= set(point)
                ):
                    raise ValueError(
                        f"a path waypoint needs t and ra/dec or alt/az: {point}"
                    )


# Coordinates


def _gmst_deg(dt: datetime.datetime) -> float:
    """Greenwich mean sidereal time in degrees."""
    j2000 = datetime.datetime(2000, 1, 1, 12, tzinfo=datetime.timezone.utc)
    days = (dt - j2000).total_seconds() / 86400.0
    return (280.46061837 + 360.98564736629 * days) % 360.0


def altaz_to_radec(
    alt: float, az: float, lat: float, lon: float, dt: datetime.datetime
) -> tuple[float, float]:
    """The JNow RA/Dec in degrees of a geometric alt/az (azimuth from north
    through east). No refraction: a simulated sky needs none."""
    alt_r, az_r, lat_r = map(math.radians, (alt, az, lat))
    sin_dec = math.sin(alt_r) * math.sin(lat_r) + math.cos(alt_r) * math.cos(
        lat_r
    ) * math.cos(az_r)
    dec_r = math.asin(max(-1.0, min(1.0, sin_dec)))
    # sin(HA) cos(Dec) = -sin(Az) cos(Alt);
    # cos(HA) cos(Dec) = (sin(Alt) - sin(Lat) sin(Dec)) / cos(Lat).
    ha_r = math.atan2(
        -math.sin(az_r) * math.cos(alt_r) * math.cos(lat_r),
        math.sin(alt_r) - math.sin(lat_r) * sin_dec,
    )
    ra = (_gmst_deg(dt) + lon - math.degrees(ha_r)) % 360.0
    return ra, math.degrees(dec_r)


def _vector(ra: float, dec: float) -> tuple[float, float, float]:
    ra_r, dec_r = math.radians(ra), math.radians(dec)
    return (
        math.cos(dec_r) * math.cos(ra_r),
        math.cos(dec_r) * math.sin(ra_r),
        math.sin(dec_r),
    )


def interpolate(
    a: tuple[float, float], b: tuple[float, float], fraction: float
) -> tuple[float, float]:
    """The RA/Dec at a fraction of the way from a to b, along a great
    circle (normalized linear interpolation of the unit vectors)."""
    va, vb = _vector(*a), _vector(*b)
    v = [p + (q - p) * fraction for p, q in zip(va, vb)]
    norm = math.sqrt(sum(c * c for c in v)) or 1.0
    x, y, z = (c / norm for c in v)
    return math.degrees(math.atan2(y, x)) % 360.0, math.degrees(
        math.asin(max(-1.0, min(1.0, z)))
    )


def angular_distance(a: tuple[float, float], b: tuple[float, float]) -> float:
    va, vb = _vector(*a), _vector(*b)
    dot = sum(p * q for p, q in zip(va, vb))
    return math.degrees(math.acos(max(-1.0, min(1.0, dot))))


# Pointing sources


class MountSource:
    """The position of an INDI mount, without the syncs and in the frame
    of the true location."""

    def __init__(
        self,
        settings: SkySimSettings,
        client: Optional[IndiClient],
        location: Optional[LocationFn] = None,
        clock: Callable[[], float] = time.time,
    ):
        # The true location of the telescope. Without one, or without a
        # lock, the location of the mount counts as true.
        self._location = location
        self._clock = clock
        self._client = client or IndiClient(settings.indi_host, settings.indi_port)
        self._client.add_listener(self._on_property)
        self._lock = threading.Lock()
        self._device: Optional[str] = None
        # The last reported position: RA, Dec, state, and the longitude
        # (0..360 East) that the mount had at that update.
        self._last_reported: Optional[tuple[float, float, str, float]] = None
        self._last_ok = False
        # The continuous moves that are on, and when the last one stopped.
        self._moving: set[str] = set()
        self._motion_end = 0.0
        # The longitude of the mount (degrees East).
        self._mount_lon = 0.0
        # The sum of the sync jumps in RA and Dec (degrees).
        self.sync_ra = 0.0
        # Every jump that counted as a sync: (RA, Dec) in degrees. A new
        # location of the mount is not in it.
        self.sync_jumps: list[tuple[float, float]] = []
        self.sync_dec = 0.0

    def _mount_position(self) -> Optional[tuple[float, float, str, float]]:
        """The reported JNow RA/Dec in degrees, the property state, and the
        longitude of the mount at that report."""
        if not self._client.is_connected() and not self._client.connect(timeout=1.0):
            return None
        if self._device is None:
            for device in self._client.devices():
                interface = self._client.device_interface(device)
                if interface is not None and interface & TELESCOPE_INTERFACE:
                    self._device = device
                    logger.info("Sky simulator follows %s", device)
                    break
        if self._device is None:
            return None
        with self._lock:
            if self._last_reported is not None:
                # The listener's copy: its longitude belongs to it.
                return self._last_reported
        prop = self._client.get_property(self._device, POSITION)
        if prop is None:
            return None
        ra = prop.elements.get("RA")
        dec = prop.elements.get("DEC")
        if not isinstance(ra, float) or not isinstance(dec, float):
            return None
        with self._lock:
            return ra * 15.0, dec, prop.state, self._mount_lon

    def _on_property(
        self,
        event: str,
        device: str,
        name: Optional[str],
        prop: Optional[IndiProperty],
    ) -> None:
        """Every position, location and motion update of the mount (client
        reader thread). The driver sends a new location before the positions
        that use it."""
        if event not in ("def", "set") or prop is None:
            return
        if name in MOTION_PROPERTIES:
            with self._lock:
                if any(value is True for value in prop.elements.values()):
                    self._moving.add(name)
                elif name in self._moving:
                    self._moving.discard(name)
                    self._motion_end = self._clock()
            return
        if name not in (POSITION, LOCATION):
            return
        if self._device is not None and device != self._device:
            return
        if name == LOCATION:
            lon = prop.elements.get("LONG")
            if isinstance(lon, float):
                with self._lock:
                    self._mount_lon = lon
            return
        ra = prop.elements.get("RA")
        dec = prop.elements.get("DEC")
        if isinstance(ra, float) and isinstance(dec, float):
            with self._lock:
                self._track_syncs(ra * 15.0, dec, prop.state)

    def _track_syncs(self, ra: float, dec: float, state: str) -> None:
        """Add a jump of the reported position between two updates with state
        Ok to the sync record. A driver confirms a sync with state Ok; a slew
        reports Busy, and the first positions after the driver starts are
        Idle. The RA is compared without the longitude of the mount, so a
        new location is no jump."""
        if (
            self._last_reported is not None
            and state == "Ok"
            and self._last_ok
            and not self._in_motion()
        ):
            last_ra, last_dec, _state, last_lon = self._last_reported
            d_ra = (ra - self._mount_lon - last_ra + last_lon + 180.0) % 360.0 - 180.0
            d_dec = dec - last_dec
            if abs(d_ra) > SYNC_JUMP_DEG or abs(d_dec) > SYNC_JUMP_DEG:
                self.sync_ra += d_ra
                self.sync_jumps.append((d_ra, d_dec))
                self.sync_dec += d_dec
                logger.info("Sync seen: RA %+.4f°, Dec %+.4f°", d_ra, d_dec)
        self._last_reported = (ra, dec, state, self._mount_lon)
        self._last_ok = state == "Ok"

    def _in_motion(self) -> bool:
        """A continuous move runs or just stopped (call with the lock)."""
        return bool(self._moving) or (self._clock() - self._motion_end < MOTION_COAST_S)

    def physical(
        self,
        reported_ra: float,
        reported_dec: float,
        mount_lon: Optional[float] = None,
    ) -> tuple:
        """The physical position (JNow degrees) of a reported position.
        ``mount_lon`` is the longitude of the mount at the report; None is
        the current one."""
        with self._lock:
            sync_ra, sync_dec = self.sync_ra, self.sync_dec
            if mount_lon is None:
                mount_lon = self._mount_lon
        true_lon = mount_lon
        location = self._location() if self._location is not None else None
        if location is not None and location.lock:
            true_lon = location.lon
        site_ra = (true_lon - mount_lon + 180.0) % 360.0 - 180.0
        return reported_ra + site_ra - sync_ra, reported_dec - sync_dec

    def position(self, elapsed: float, dt: datetime.datetime) -> SourcePosition:
        mount = self._mount_position()
        if mount is None:
            return None
        ra, dec, state, mount_lon = mount
        ra, dec = self.physical(ra, dec, mount_lon)
        with self._lock:
            moving = self._in_motion()
        # A slew or a continuous move blurs the frame.
        return ra, dec, state == "Busy" or moving


class FixedRaDecSource:
    """A tracking telescope on one J2000 position."""

    def __init__(self, settings: SkySimSettings):
        assert settings.ra_deg is not None and settings.dec_deg is not None
        self._radec = (settings.ra_deg, settings.dec_deg)

    def position(self, elapsed: float, dt: datetime.datetime) -> SourcePosition:
        ra, dec = calc_utils.j2000_to_jnow(*self._radec, dt)
        return ra, dec, False


class FixedAltAzSource:
    """A telescope that does not move: the sky drifts through the view."""

    def __init__(self, settings: SkySimSettings, location: ObserverFn):
        assert settings.alt_deg is not None and settings.az_deg is not None
        self._altaz = (settings.alt_deg, settings.az_deg)
        self._location = location

    def position(self, elapsed: float, dt: datetime.datetime) -> SourcePosition:
        where = self._location()
        if where is None:
            return None
        ra, dec = altaz_to_radec(*self._altaz, *where, dt)
        return ra, dec, False


class PathSource:
    """Timed waypoints, J2000 RA/Dec or alt/az."""

    def __init__(self, settings: SkySimSettings, location: ObserverFn):
        self._points = sorted(settings.path, key=lambda p: p["t"])
        self._blur_deg_s = settings.blur_deg_s
        self._location = location

    def _point(self, point: dict, dt: datetime.datetime):
        """A waypoint as JNow RA/Dec in degrees at time dt."""
        if "ra" in point:
            return calc_utils.j2000_to_jnow(point["ra"], point["dec"], dt)
        where = self._location()
        if where is None:
            return None
        return altaz_to_radec(point["alt"], point["az"], *where, dt)

    def _at(self, elapsed: float, dt: datetime.datetime):
        points = self._points
        if elapsed <= points[0]["t"]:
            return self._point(points[0], dt)
        for a, b in zip(points, points[1:]):
            if elapsed < b["t"]:
                start, end = self._point(a, dt), self._point(b, dt)
                if start is None or end is None:
                    return None
                fraction = (elapsed - a["t"]) / (b["t"] - a["t"])
                return interpolate(start, end, fraction)
        return self._point(points[-1], dt)

    def position(self, elapsed: float, dt: datetime.datetime) -> SourcePosition:
        now = self._at(elapsed, dt)
        before = self._at(elapsed - SPEED_DT_S, dt)
        if now is None or before is None:
            return None
        speed = angular_distance(now, before) / SPEED_DT_S
        return now[0], now[1], speed > self._blur_deg_s


# The simulator


class SkySimulator:
    """Makes SuccessfulSolve/FailedSolve messages from a pointing source."""

    def __init__(
        self,
        settings: SkySimSettings,
        now_utc: Callable[[], Optional[datetime.datetime]],
        client: Optional[IndiClient] = None,
        clock: Callable[[], float] = time.time,
        location: Optional[LocationFn] = None,
    ):
        self.settings = settings
        self._now_utc = now_utc
        self._clock = clock
        self._random = random.Random(settings.seed)
        self._start: Optional[float] = None
        self._next_due = 0.0
        self._events = sorted(settings.events, key=lambda e: e["t"])
        # The true location of the telescope (normally the PiFinder
        # location). It counts only with a lock.
        self._location = location
        self.source: Union[MountSource, FixedRaDecSource, FixedAltAzSource, PathSource]
        if settings.source == "mount":
            self.source = MountSource(settings, client, location, clock)
        elif settings.source == "fixed_radec":
            self.source = FixedRaDecSource(settings)
        elif settings.source == "fixed_altaz":
            self.source = FixedAltAzSource(settings, self.observer)
        else:
            self.source = PathSource(settings, self.observer)
        self._no_location_logged = False

    def observer(self) -> Optional[tuple[float, float]]:
        """The observer (lat, lon): from the settings, else PiFinder's after
        a lock."""
        if self.settings.lat_deg is not None and self.settings.lon_deg is not None:
            return self.settings.lat_deg, self.settings.lon_deg
        location = self._location() if self._location is not None else None
        where = None
        if location is not None and location.lock:
            where = (location.lat, location.lon)
        if where is None and not self._no_location_logged:
            logger.warning("Sky simulator: no location for an alt/az source")
            self._no_location_logged = True
        return where

    # Scenario

    def _apply_events(self, elapsed: float) -> None:
        while self._events and self._events[0]["t"] <= elapsed:
            event = self._events.pop(0)
            for key, value in event.items():
                if key != "t" and hasattr(self.settings, key):
                    setattr(self.settings, key, value)
            logger.info("Sky simulator event at %.0f s: %s", elapsed, event)

    # Solves

    def true_pointing(
        self,
        source_ra: float,
        source_dec: float,
        dt: Optional[datetime.datetime] = None,
    ) -> tuple:
        """Where the telescope points (JNow degrees), without noise. With
        ``dt``, the polar error turns the position."""
        ra = source_ra + self.settings.offset_ra_deg
        dec = source_dec + self.settings.offset_dec_deg
        dec = max(-90.0, min(90.0, dec))
        if dt is not None:
            ra, dec = self._polar_error(ra, dec, dt)
        return ra % 360.0, dec

    def true_attitude(
        self, source_ra: float, source_dec: float, dt: datetime.datetime
    ) -> tuple[float, float, float]:
        """RA, Dec and camera roll (JNow degrees) of the telescope, without
        noise. The camera is fixed to the mount, so a polar error turns the
        roll as well as the position."""
        ra, dec = self.true_pointing(source_ra, source_dec)
        settings = self.settings
        if not (settings.polar_error_alt_deg or settings.polar_error_az_deg):
            return ra, dec, settings.roll_deg
        # The rotation from the mount frame to the sky: the images of the
        # three axes of the equatorial frame.
        columns = []
        for axis_ra, axis_dec in ((0.0, 0.0), (90.0, 0.0), (0.0, 90.0)):
            image_ra, image_dec = self._polar_error(axis_ra, axis_dec, dt)
            columns.append(np.array(_vector(image_ra, image_dec)))
        rotation = np.column_stack(columns)
        attitude = rotation @ attitude_mat(ra, dec, settings.roll_deg)
        true_ra, true_dec, true_roll = extract_plate_solve(attitude)
        return float(true_ra), float(true_dec), float(true_roll)

    def _polar_error(
        self, ra: float, dec: float, dt: datetime.datetime
    ) -> tuple[float, float]:
        """The sky position of a mount position when the polar axis of the
        mount is off the pole by polar_error_alt_deg and polar_error_az_deg.

        The mount position is turned into a vector in the horizon frame
        (north, east, up) as if the axis were on the pole. That frame turns
        so that the pole moves to the axis of the mount. The vector then
        goes back to RA and Dec with the true pole."""
        settings = self.settings
        if not (settings.polar_error_alt_deg or settings.polar_error_az_deg):
            return ra, dec
        if settings.latitude_deg is None or settings.longitude_deg is None:
            raise ValueError("a polar error needs latitude_deg and longitude_deg")
        t = calc_utils.sf_utils.ts.from_datetime(dt)
        lst = (float(t.gast) * 15.0 + settings.longitude_deg) % 360.0
        lat = math.radians(settings.latitude_deg)
        hour_angle = math.radians(lst - ra)
        d = math.radians(dec)
        x = math.cos(d) * math.cos(hour_angle)
        y = -math.cos(d) * math.sin(hour_angle)
        z = math.sin(d)
        north = -math.sin(lat) * x + math.cos(lat) * z
        east = y
        up = math.cos(lat) * x + math.sin(lat) * z
        b = math.radians(settings.polar_error_alt_deg)
        north, up = (
            north * math.cos(b) - up * math.sin(b),
            north * math.sin(b) + up * math.cos(b),
        )
        a = math.radians(settings.polar_error_az_deg)
        north, east = (
            north * math.cos(a) - east * math.sin(a),
            north * math.sin(a) + east * math.cos(a),
        )
        x = -math.sin(lat) * north + math.cos(lat) * up
        y = east
        z = math.cos(lat) * north + math.sin(lat) * up
        true_dec = math.degrees(math.asin(max(-1.0, min(1.0, z))))
        true_ra = (lst - math.degrees(math.atan2(-y, x))) % 360.0
        return true_ra, true_dec

    def next_message(self) -> Union[SuccessfulSolve, FailedSolve, None]:
        """The next solve when one is due, else None."""
        now = self._clock()
        if self._start is None:
            self._start = now
            self._next_due = now
        if now < self._next_due:
            return None
        self._next_due = now + 1.0 / max(self.settings.rate_hz, 0.01)
        elapsed = now - self._start
        self._apply_events(elapsed)

        dt = self._now_utc() or datetime.datetime.now(datetime.timezone.utc)
        position = self.source.position(elapsed, dt)
        if position is None:
            return None
        ra, dec, moving = position
        if moving or self._random.random() < self.settings.failure_rate:
            return FailedSolve(
                diagnostics=SolveDiagnostics(Matches=0),
                last_solve_attempt=now,
                last_solve_success=None,
            )

        true_ra, true_dec, roll = self.true_attitude(ra, dec, dt)
        noise = self.settings.noise_arcsec / 3600.0
        true_dec += self._random.gauss(0.0, noise)
        cos_dec = max(math.cos(math.radians(true_dec)), 1e-6)
        true_ra += self._random.gauss(0.0, noise) / cos_dec
        j2000_ra, j2000_dec = calc_utils.jnow_to_j2000(true_ra % 360.0, true_dec, dt)
        pointing = Pointing(RA=j2000_ra, Dec=j2000_dec, Roll=roll)
        return SuccessfulSolve(
            camera=pointing,
            aligned=pointing,
            imu_anchor=None,
            last_solve_attempt=now,
            last_solve_success=now,
            diagnostics=SolveDiagnostics(Matches=30, RMSE=noise * 3600.0),
        )
