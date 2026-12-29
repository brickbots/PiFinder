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

With "tracking": false, "fixed_radec" and "path" simulate a telescope that
does not track: the earth turns and the sky drifts through the view. The
telescope keeps the alt/az that a J2000 waypoint has when the telescope
reaches it, until it moves to the next waypoint.

The alt/az sources need the observer location: "lat_deg" and "lon_deg" in
the settings, or else the location of PiFinder.

In all sources, the telescope points at the source position + pointing
error (a fixed offset that a scenario can change) + noise. A polar error
(polar_error_alt_deg, polar_error_az_deg) turns the mount frame, so that
its pole is the polar axis of the mount. A solve also fails at the failure
rate (clouds, too few stars).

The settings come from a tour or a scenario (see "Tours and scenarios"
below). "events" change settings at a time in seconds after the start, for
example clouds:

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
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Callable, Optional, Union

import numpy as np

from PiFinder import calc_utils, obslist_formats, utils

from PiFinder.mount_client import indi_drivers
from PiFinder.polar_alignment import attitude_mat, extract_plate_solve
from PiFinder.mount_client.indi_client import (
    TELESCOPE_INTERFACE,
    IndiClient,
    IndiProperty,
)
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
# Where the telescope points, without the syncs. The INDI telescope simulator
# sends it since INDI 2.2.5, just before each reported position.
TRUE_POSITION = "EQUATORIAL_PE"
# A jump of the reported position larger than this while the mount does not
# slew is a sync. Sidereal tracking keeps the EOD position still.
SYNC_JUMP_DEG = 0.02
# Properties of a continuous move. While one is on, a jump is motion.
MOTION_PROPERTIES = ("TELESCOPE_MOTION_NS", "TELESCOPE_MOTION_WE")
# After a continuous move stops, the mount can still coast this long.
MOTION_COAST_S = 2.0
SOURCES = ("mount", "fixed_radec", "fixed_altaz", "path")
# What a path does after its last waypoint (setting "at_end").
AT_END = ("hold", "loop", "bounce", "stop")
# The ends of a path that start it again.
REPEATS = ("loop", "bounce")
# The simulated IMU: the time between two updates while the telescope moves.
IMU_PERIOD_S = 0.1
# The integrator commands of the web page: (name, argument) tuples.
SKY_SIM_COMMANDS = ("sky_sim_start", "sky_sim_stop")
SCENARIO_DIR = utils.pifinder_dir / "sky_sim"
# The tours that the web page saves.
USER_SCENARIO_DIR = utils.data_dir / "sky_sim"
TOUR_NAME = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
TOUR_SUFFIX = ".pifinder"
# The top-level key of the simulator settings in a .pifinder file.
SIM_KEY = "sky_sim"
# The "sky_sim" settings of a tour that set its timing.
TIMING_KEYS = ("dwell_s", "slew_deg_s")
# The settings that a tour makes itself: its "sky_sim" cannot set them.
TOUR_KEYS = ("source", "path")
# The timing of a tour that has no other: the stop time on each object and
# the speed between two objects.
DWELL_S = 20.0
SLEW_DEG_S = 1.5
# Star catalogs whose numbers say little: a tour names their stars.
STAR_NAME_CATALOGS = ("Str", "Nam")
# The settings of a tour that the caller does not give.
TOUR_DEFAULTS = {"rate_hz": 2.0, "offset_ra_deg": 0.0, "offset_dec_deg": 0.0}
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
    # One line for the list of tours on the web page.
    description: str = ""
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
    # "fixed_radec" and "path": False for a telescope that does not track.
    tracking: bool = True
    # "path": publish the named waypoint that the telescope is at or moves
    # to, so the PiFinder selects that object (a tour of an observing list).
    select_objects: bool = False
    # "path": what happens after the last waypoint. "hold": the telescope
    # stays on it (and tracks). "loop": it slews back to the first waypoint
    # and starts again. "bounce": it goes back through the waypoints to the
    # first one and starts again. "stop": the simulator stops, and the
    # solves come from the camera again.
    at_end: str = "hold"
    # The observer location for the alt/az sources. None: PiFinder's.
    lat_deg: Optional[float] = None
    lon_deg: Optional[float] = None
    events: list = dataclasses.field(default_factory=list)

    @classmethod
    def load(cls, source: Union[str, Path, None]) -> "SkySimSettings":
        """From a tour or scenario (.pifinder) file or name, a JSON file of
        settings, or the defaults for None or "default"."""
        if source is None or str(source) == "default":
            return cls()
        path = Path(source)
        if not path.is_file():
            path = scenario_path(str(source)) or path
        if path.suffix == TOUR_SUFFIX:
            return cls.from_dict(named_values(path))
        return cls.from_dict(json.loads(path.read_text()))

    @classmethod
    def from_dict(cls, values: dict) -> "SkySimSettings":
        """From the values of a scenario file. Raise ValueError for unknown
        settings or a source without the values it needs."""
        if not isinstance(values, dict):
            raise ValueError("sky simulator settings must be a JSON object")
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
        if self.at_end not in AT_END:
            raise ValueError(f"at_end must be one of {AT_END}")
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


# Tours and scenarios
#
# Both are .pifinder observing lists (version 1). The optional top-level
# "sky_sim" object holds the simulator settings; other readers of the
# format ignore it. A list with objects is a tour: the objects to visit in
# order, and its "sky_sim" may set the timing ("dwell_s", "slew_deg_s"),
# noise, tracking and events. A list with no objects is a scenario: its
# "sky_sim" has all the settings, for what has no objects, such as the INDI
# mount or a fixed alt/az.


def _folders() -> list[tuple[str, Path]]:
    """(origin, folder) of the tours and scenarios: the repository, the
    tours that the web page saves, and the observing lists of the user."""
    return [
        ("repo", SCENARIO_DIR),
        ("sky_sim", USER_SCENARIO_DIR),
        ("obslists", Path(utils.data_dir) / "obslists"),
    ]


def scenario_path(name: str) -> Optional[Path]:
    """The file NAME.pifinder of a tour or scenario, in the repository
    first, then in the saved tours."""
    if not TOUR_NAME.match(name):
        return None
    for folder in (SCENARIO_DIR, USER_SCENARIO_DIR):
        path = folder / f"{name}{TOUR_SUFFIX}"
        if path.is_file():
            return path
    return None


def _read_list(path: Path) -> dict:
    data = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} must be a JSON object")
    return data


def tour_sim(path: Path) -> dict:
    """The "sky_sim" settings of a .pifinder file, or {} without them. Raise
    ValueError when it is not an object, or when a list with objects sets
    the source or the path (the tour makes them)."""
    data = _read_list(path)
    values = data.get(SIM_KEY, {})
    if not isinstance(values, dict):
        raise ValueError(f"{path.name}: {SIM_KEY} must be an object")
    made = [key for key in TOUR_KEYS if key in values]
    if data.get("objects") and made:
        raise ValueError(f"{path.name}: a tour makes its own {made}")
    return values


def is_scenario(path: Path) -> bool:
    """True for a .pifinder file with no objects: a scenario."""
    return not _read_list(path).get("objects")


def tour_file(tour_id: str) -> Optional[Path]:
    """The file of a tour id "origin:relative/path.pifinder", or None for
    an unknown id or a path outside its folder."""
    origin, _sep, relative = tour_id.partition(":")
    for name, folder in _folders():
        if name != origin or not relative.endswith(TOUR_SUFFIX):
            continue
        path = (folder / relative).resolve()
        if path.is_file() and path.is_relative_to(folder.resolve()):
            return path
    return None


def tour_objects(path: Path) -> list[dict]:
    """The objects of a tour with a position: [{"name", "ra", "dec"}] in
    J2000 degrees, in list order. A catalog entry gets its position from
    the catalog database. An entry without one is left out."""
    obs_list = obslist_formats.read_file(str(path))
    objects = []
    connection = sqlite3.connect(utils.pifinder_db)
    try:
        for entry in obs_list.entries:
            if entry.catalog_code:
                row = connection.execute(
                    "SELECT o.ra, o.dec, o.id FROM catalog_objects c "
                    "JOIN objects o ON o.id = c.object_id "
                    "WHERE c.catalog_code = ? AND c.sequence = ?",
                    (entry.catalog_code, entry.sequence),
                ).fetchone()
                position = None if row is None else (float(row[0]), float(row[1]))
                name = f"{entry.catalog_code} {entry.sequence}"
                if row is not None and entry.catalog_code in STAR_NAME_CATALOGS:
                    common = connection.execute(
                        "SELECT common_name FROM names WHERE object_id = ? "
                        "ORDER BY id LIMIT 1",
                        (row[2],),
                    ).fetchone()
                    if common is not None:
                        name = common[0]
            else:
                position = (entry.ra, entry.dec)
                name = entry.name
            if position is not None:
                objects.append(
                    {
                        "name": name,
                        "ra": round(position[0], 4),
                        "dec": round(position[1], 4),
                    }
                )
    finally:
        connection.close()
    return objects


def tour_path(objects: list[dict], dwell_s: float, slew_deg_s: float) -> list:
    """The path waypoints that visit the objects in order: dwell_s on each
    object, and a move at slew_deg_s between two objects. Each waypoint has
    the "name" of its object."""
    if not objects:
        raise ValueError("the tour has no object with a position")
    if dwell_s < 0 or slew_deg_s <= 0:
        raise ValueError("the stop time must be 0 or more and the speed above 0")
    path = []
    t = 0.0
    previous = None
    for obj in objects:
        position = (obj["ra"], obj["dec"])
        if previous is not None:
            t += angular_distance(previous, position) / slew_deg_s
        waypoint = {"ra": obj["ra"], "dec": obj["dec"], "name": obj["name"]}
        path.append({"t": round(t, 2), **waypoint})
        t += dwell_s
        path.append({"t": round(t, 2), **waypoint})
        previous = position
    return path


def tour_values(
    path: Path,
    values: Optional[dict] = None,
    dwell_s: float = DWELL_S,
    slew_deg_s: float = SLEW_DEG_S,
    overrides: Optional[dict] = None,
) -> dict:
    """The settings (as for from_dict) of a "path" source that visits the
    objects of a tour. In order of precedence: ``overrides``, the "sky_sim"
    settings of the tour, ``values`` and ``dwell_s``/``slew_deg_s``,
    TOUR_DEFAULTS."""
    sim = tour_sim(path)
    dwell_s = float(sim.get("dwell_s", dwell_s))
    slew_deg_s = float(sim.get("slew_deg_s", slew_deg_s))
    objects = tour_objects(path)
    result = {**TOUR_DEFAULTS, **(values or {})}
    result.update({k: v for k, v in sim.items() if k not in TIMING_KEYS})
    result.update(overrides or {})
    result.update(
        source="path",
        description=f"{path.stem}: {len(objects)} objects",
        path=tour_path(objects, dwell_s, slew_deg_s),
    )
    return result


def named_values(path: Path) -> dict:
    """The settings (as for from_dict) of a .pifinder file: the "sky_sim"
    settings of a scenario, or the path of a tour with its own timing or
    the defaults."""
    if is_scenario(path):
        return dict(tour_sim(path))
    return tour_values(path)


def list_tours() -> list[dict]:
    """The tours and scenarios of all folders. Each has an "id"
    ("origin:relative path"), a "name", a "kind" ("tour" or "scenario"),
    its "origin", its "description", its "sky_sim" settings and
    "deletable" (a tour that the web page saved). A tour has its
    "objects". A file that does not load has its "error". In the observing
    lists of the user, only the tours count."""
    tours = []
    for origin, folder in _folders():
        if not folder.is_dir():
            continue
        files = (
            folder.rglob(f"*{TOUR_SUFFIX}")
            if origin == "obslists"
            else folder.glob(f"*{TOUR_SUFFIX}")
        )
        for path in sorted(files):
            entry = _tour_entry(origin, folder, path)
            if origin != "obslists" or entry["kind"] == "tour":
                tours.append(entry)
    return tours


def _tour_entry(origin: str, folder: Path, path: Path) -> dict:
    tour: dict = {
        "id": f"{origin}:{path.relative_to(folder).as_posix()}",
        "name": path.stem,
        "kind": "tour",
        "origin": origin,
        "deletable": origin == "sky_sim",
    }
    try:
        data = _read_list(path)
        tour["description"] = data.get("description", "")
        tour["sky_sim"] = tour_sim(path)
        if is_scenario(path):
            tour["kind"] = "scenario"
            tour["source"] = tour["sky_sim"].get("source", "mount")
        else:
            tour["objects"] = tour_objects(path)
        SkySimSettings.from_dict(named_values(path))
    except (OSError, ValueError, TypeError, AttributeError, sqlite3.Error) as e:
        tour["error"] = str(e)
    return tour


def save_tour(name: str, objects: list, sim: Optional[dict] = None) -> Path:
    """Write a tour of J2000 positions [{"ra", "dec"}, optional "name"] to
    the saved tours as a .pifinder list, with ``sim`` as its "sky_sim"
    settings. Raise ValueError for a bad name, a repository name, bad
    positions or bad settings."""
    if not TOUR_NAME.match(name):
        raise ValueError("a tour name has 1 to 40 letters, digits, - or _")
    if (SCENARIO_DIR / f"{name}{TOUR_SUFFIX}").is_file():
        raise ValueError(f"{name} is a built-in tour")
    if sim:
        made = [key for key in TOUR_KEYS if key in sim]
        if made:
            raise ValueError(f"a tour makes its own {made}")
        SkySimSettings.from_dict({k: v for k, v in sim.items() if k not in TIMING_KEYS})
    if not isinstance(objects, list) or not objects:
        raise ValueError("a tour needs one point or more")
    entries = []
    for i, obj in enumerate(objects):
        try:
            ra, dec = float(obj["ra"]), float(obj["dec"])
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"point {i + 1} needs ra and dec")
        if not (0.0 <= ra < 360.0 and -90.0 <= dec <= 90.0):
            raise ValueError(f"point {i + 1} is not on the sky")
        entries.append(
            obslist_formats.ObsListEntry(
                name=str(obj.get("name") or f"Point {i + 1}"),
                ra=ra,
                dec=dec,
                obj_type="?",
            )
        )
    data = json.loads(
        obslist_formats.write_pifinder(
            obslist_formats.ObsList(name=name, entries=entries)
        )
    )
    if sim:
        data[SIM_KEY] = sim
    USER_SCENARIO_DIR.mkdir(parents=True, exist_ok=True)
    path = USER_SCENARIO_DIR / f"{name}{TOUR_SUFFIX}"
    path.write_text(json.dumps(data, indent=2) + "\n")
    return path


def delete_tour(name: str) -> bool:
    """Remove a saved tour. False if there is no saved tour of that name."""
    if not TOUR_NAME.match(name):
        return False
    path = USER_SCENARIO_DIR / f"{name}{TOUR_SUFFIX}"
    if not path.is_file():
        return False
    path.unlink()
    return True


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


def radec_to_altaz(
    ra: float, dec: float, lat: float, lon: float, dt: datetime.datetime
) -> tuple[float, float]:
    """The geometric alt/az in degrees (azimuth from north through east) of
    a JNow RA/Dec. The inverse of altaz_to_radec."""
    ha_r = math.radians(_gmst_deg(dt) + lon - ra)
    dec_r, lat_r = math.radians(dec), math.radians(lat)
    sin_alt = math.sin(dec_r) * math.sin(lat_r) + math.cos(dec_r) * math.cos(
        lat_r
    ) * math.cos(ha_r)
    alt_r = math.asin(max(-1.0, min(1.0, sin_alt)))
    az_r = math.atan2(
        -math.sin(ha_r) * math.cos(dec_r),
        math.sin(dec_r) * math.cos(lat_r)
        - math.cos(dec_r) * math.sin(lat_r) * math.cos(ha_r),
    )
    return math.degrees(alt_r), math.degrees(az_r) % 360.0


def _drift(
    radec: tuple[float, float],
    observer: Optional[tuple[float, float]],
    then: datetime.datetime,
    now: datetime.datetime,
) -> tuple[float, float]:
    """The JNow RA/Dec at ``now`` of a telescope that pointed at the J2000
    ``radec`` at ``then`` and did not move since. Without an observer: the
    position of a tracking telescope."""
    if observer is None:
        return calc_utils.j2000_to_jnow(*radec, now)
    ra, dec = calc_utils.j2000_to_jnow(*radec, then)
    alt, az = radec_to_altaz(ra, dec, *observer, then)
    return altaz_to_radec(alt, az, *observer, now)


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
        clock: Callable[[], float] = time.monotonic,
    ):
        # The true location of the telescope. Without one, or without a
        # lock, the location of the mount counts as true.
        self._location = location
        self._clock = clock
        # A client of its own is closed by stop(); a given one is not.
        self._own_client = client is None
        self._client = client or IndiClient(settings.indi_host, settings.indi_port)
        self._client.add_listener(self._on_property)
        self._lock = threading.Lock()
        self._device: Optional[str] = None
        # The last reported position: RA, Dec, state, and the longitude
        # (0..360 East) that the mount had at that update.
        self._last_reported: Optional[tuple[float, float, str, float]] = None
        self._last_ok = False
        # The last TRUE_POSITION: RA, Dec in degrees.
        self._last_true: Optional[tuple[float, float]] = None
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
        if name not in (POSITION, LOCATION, TRUE_POSITION):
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
        if name == TRUE_POSITION:
            ra, dec = prop.elements.get("RA_PE"), prop.elements.get("DEC_PE")
            # The values are not real before the first state Ok.
            if prop.state == "Ok" and isinstance(ra, float) and isinstance(dec, float):
                with self._lock:
                    self._last_true = (ra * 15.0, dec)
            return
        if isinstance(ra, float) and isinstance(dec, float):
            with self._lock:
                self._track_syncs(ra * 15.0, dec, prop.state)

    def _track_syncs(self, ra: float, dec: float, state: str) -> None:
        """Add a jump of the reported position between two updates with state
        Ok to the sync record. A driver confirms a sync with state Ok; a slew
        reports Busy, and the first positions after the driver starts are
        Idle. The RA is compared without the longitude of the mount, so a
        new location is no jump."""
        if self._last_true is not None:
            self._use_true_position(ra, dec)
        elif (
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

    def _use_true_position(self, ra: float, dec: float) -> None:
        """Take the sync sum from the true position (call with the lock). A
        driver with an alignment model changes it a little in a slew too."""
        assert self._last_true is not None
        sync_ra = (ra - self._last_true[0] + 180.0) % 360.0 - 180.0
        sync_dec = dec - self._last_true[1]
        d_ra, d_dec = sync_ra - self.sync_ra, sync_dec - self.sync_dec
        self.sync_ra, self.sync_dec = sync_ra, sync_dec
        if abs(d_ra) > SYNC_JUMP_DEG or abs(d_dec) > SYNC_JUMP_DEG:
            self.sync_jumps.append((d_ra, d_dec))
            logger.info("Sync seen: RA %+.4f°, Dec %+.4f°", d_ra, d_dec)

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

    def stop(self) -> None:
        if self._own_client:
            self._client.disconnect()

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
    """A telescope on one J2000 position: it tracks, or it keeps the alt/az
    of the start."""

    def __init__(self, settings: SkySimSettings, location: ObserverFn):
        assert settings.ra_deg is not None and settings.dec_deg is not None
        self._radec = (settings.ra_deg, settings.dec_deg)
        self._tracking = settings.tracking
        self._location = location

    def position(self, elapsed: float, dt: datetime.datetime) -> SourcePosition:
        if self._tracking:
            ra, dec = calc_utils.j2000_to_jnow(*self._radec, dt)
        else:
            start = dt - datetime.timedelta(seconds=elapsed)
            ra, dec = _drift(self._radec, self._location(), start, dt)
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


def _position_key(point: dict) -> tuple:
    if "ra" in point:
        return ("radec", point["ra"], point["dec"])
    return ("altaz", point["alt"], point["az"])


def _sphere_position(point: dict) -> tuple[float, float]:
    """A waypoint as (longitude, latitude): RA/Dec, or az/alt. Both are on a
    sphere, so angular_distance measures a move in either."""
    if "ra" in point:
        return point["ra"], point["dec"]
    return point["az"], point["alt"]


def _stops(points: list) -> list[dict]:
    """The stops of a path: a row of waypoints on the same position is one
    stop, {"point", "arrive", "leave"}."""
    stops: list[dict] = []
    for point in points:
        if stops and _position_key(point) == _position_key(stops[-1]["point"]):
            stops[-1]["leave"] = point["t"]
        else:
            stops.append({"point": point, "arrive": point["t"], "leave": point["t"]})
    return stops


def path_round(points: list, at_end: str) -> list:
    """The waypoints of one round of a path that starts again: it ends on
    its first stop. Each waypoint gets "stop", the index of its stop in the
    path. "loop" adds a slew from the last stop to the first, at the mean
    speed of the other moves. "bounce" goes back through the stops, with
    the same stop times and move times. Other ends: the path as it is."""
    stops = _stops(points)
    if at_end not in REPEATS or len(stops) < 2:
        result = []
        index = -1
        for i, point in enumerate(points):
            if i == 0 or _position_key(point) != _position_key(points[i - 1]):
                index += 1
            result.append({**point, "stop": index})
        return result
    moves = [stops[i + 1]["arrive"] - stops[i]["leave"] for i in range(len(stops) - 1)]
    if at_end == "bounce":
        order = list(range(len(stops))) + list(range(len(stops) - 2, -1, -1))
        times = moves + moves[::-1]
    else:
        speeds = [
            angular_distance(
                _sphere_position(stops[i]["point"]),
                _sphere_position(stops[i + 1]["point"]),
            )
            / move
            for i, move in enumerate(moves)
            if move > 0
        ]
        speed = sum(speeds) / len(speeds) if speeds else SLEW_DEG_S
        back = angular_distance(
            _sphere_position(stops[-1]["point"]), _sphere_position(stops[0]["point"])
        )
        order = list(range(len(stops))) + [0]
        times = moves + [back / max(speed, 1e-6)]
    result = []
    t = 0.0
    for k, index in enumerate(order):
        stop = stops[index]
        if k:
            t += times[k - 1]
        result.append({**stop["point"], "t": round(t, 3), "stop": index})
        if k == len(order) - 1:
            break  # The arrival on the first stop ends the round.
        dwell = stop["leave"] - stop["arrive"]
        if dwell > 0:
            t += dwell
            result.append({**stop["point"], "t": round(t, 3), "stop": index})
    return result


class PathSource:
    """Timed waypoints, J2000 RA/Dec or alt/az."""

    def __init__(self, settings: SkySimSettings, location: ObserverFn):
        points = sorted(settings.path, key=lambda p: p["t"])
        self._points = path_round(points, settings.at_end)
        self._blur_deg_s = settings.blur_deg_s
        self._tracking = settings.tracking
        self._location = location
        # The time the telescope reaches each waypoint: the first of a row of
        # waypoints on the same position. A telescope that does not track
        # keeps the alt/az of that time.
        self._reached: list[float] = []
        for i, point in enumerate(self._points):
            same = i > 0 and _position_key(point) == _position_key(self._points[i - 1])
            self._reached.append(self._reached[-1] if same else point["t"])

    def _point(self, index: int, elapsed: float, dt: datetime.datetime):
        """A waypoint as JNow RA/Dec in degrees at time dt."""
        point = self._points[index]
        if "ra" in point:
            radec = (point["ra"], point["dec"])
            if self._tracking:
                return calc_utils.j2000_to_jnow(*radec, dt)
            reached = dt - datetime.timedelta(seconds=elapsed - self._reached[index])
            return _drift(radec, self._location(), reached, dt)
        where = self._location()
        if where is None:
            return None
        return altaz_to_radec(point["alt"], point["az"], *where, dt)

    def _at(self, elapsed: float, dt: datetime.datetime):
        points = self._points
        if elapsed <= points[0]["t"]:
            return self._point(0, elapsed, dt)
        for i in range(1, len(points)):
            a, b = points[i - 1], points[i]
            if elapsed < b["t"]:
                start = self._point(i - 1, elapsed, dt)
                end = self._point(i, elapsed, dt)
                if start is None or end is None:
                    return None
                fraction = (elapsed - a["t"]) / (b["t"] - a["t"])
                return interpolate(start, end, fraction)
        return self._point(len(points) - 1, elapsed, dt)

    @property
    def duration(self) -> float:
        """The time of the last waypoint, in seconds after the start."""
        return float(self._points[-1]["t"])

    def target(self, elapsed: float) -> dict:
        """The waypoint that the telescope is at or moves to."""
        for candidate in self._points:
            if elapsed < candidate["t"]:
                return candidate
        return self._points[-1]

    def between_stops(self, elapsed: float) -> bool:
        """True while the telescope moves from one stop to the next, at any
        speed."""
        points = self._points
        for i in range(1, len(points)):
            if elapsed < points[i]["t"]:
                return elapsed >= points[0]["t"] and _position_key(
                    points[i - 1]
                ) != _position_key(points[i])
        return False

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
        clock: Callable[[], float] = time.monotonic,
        location: Optional[LocationFn] = None,
        name: str = "default",
    ):
        self.settings = settings
        # The scenario name, or "custom" for settings from the web page.
        self.name = name
        self.started = clock()
        # The J2000 RA/Dec where the source points (no pointing error, no
        # noise), at the last solve, or None.
        self.position: Optional[tuple[float, float]] = None
        # A path: the waypoint that the telescope is at or moves to,
        # {"stop", "name", "ra", "dec"} (name and position when it has
        # them), or None.
        self.target: Optional[dict] = None
        # True while the telescope moves: a path between two stops, or a
        # slewing mount.
        self.moving = False

        # Seconds since the start at the last solve.
        self.elapsed = 0.0
        # The time of the last successful solve. A failed solve carries it,
        # as a failed solve of the solver does.
        self._last_success: Optional[float] = None
        self._last_imu = 0.0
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
            self.source = FixedRaDecSource(settings, self.observer)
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

    def _path_target(self, elapsed: float) -> tuple[Optional[dict], bool]:
        """The target and "moving" of a path at a time after the start."""
        if not isinstance(self.source, PathSource):
            return None, False
        on_path = self._source_elapsed(elapsed)
        point = self.source.target(on_path)
        target = {k: point[k] for k in ("stop", "name", "ra", "dec") if k in point}
        return target, self.source.between_stops(on_path)

    def poll_target(self) -> bool:
        """Update the target of a path as soon as it changes, also between
        two solves, so the PiFinder selects the next object at once. True
        when it changed."""
        if self._start is None or not isinstance(self.source, PathSource):
            return False
        target, moving = self._path_target(self._clock() - self._start)
        if (target, moving) == (self.target, self.moving):
            return False
        self.target, self.moving = target, moving
        return True

    def stop(self) -> None:
        """Close the connection to the INDI server of a "mount" source."""
        if isinstance(self.source, MountSource):
            self.source.stop()

    def duration(self) -> Optional[float]:
        """The time of a path, or None for the other sources."""
        if isinstance(self.source, PathSource):
            return self.source.duration
        return None

    def _source_elapsed(self, elapsed: float) -> float:
        """The time on the path: with "loop" it starts again at the end."""
        duration = self.duration()
        if self.settings.at_end in REPEATS and duration:
            return elapsed % duration
        return elapsed

    def done(self) -> bool:
        """True after the last waypoint of a path that does not start
        again."""
        duration = self.duration()
        return (
            duration is not None
            and self.settings.at_end not in REPEATS
            and self._start is not None
            and self.elapsed >= duration
        )

    def status(self) -> dict:
        """What the web page and the title bar show while it runs."""
        return {
            "name": self.name,
            "source": self.settings.source,
            "started": self.started,
            "tracking": self.settings.tracking,
            "position": self.position,
            "target": self.target,
            "duration": self.duration(),
            "at_end": self.settings.at_end,
            "done": self.done(),
            "moving": self.moving,
            "select": self.settings.select_objects,
        }

    def imu_pointing(self) -> Optional[Pointing]:
        """Where the IMU of a PiFinder would say the telescope points: the
        true pointing without noise, every IMU_PERIOD_S while the telescope
        moves. During a fast slew the solves fail, and on a real PiFinder
        the IMU keeps the position up to date. None while the telescope
        does not move, before the first solve, or when no update is due."""
        now = self._clock()
        if self._start is None or now - self._last_imu < IMU_PERIOD_S:
            return None
        self._last_imu = now
        dt = self._now_utc() or datetime.datetime.now(datetime.timezone.utc)
        position = self.source.position(self._source_elapsed(now - self._start), dt)
        if position is None or not position[2]:
            return None
        true_ra, true_dec = self.true_pointing(position[0], position[1])
        ra, dec = calc_utils.jnow_to_j2000(true_ra, true_dec, dt)
        return Pointing(RA=ra, Dec=dec, Roll=self.settings.roll_deg)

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
        self.elapsed = elapsed
        self._apply_events(elapsed)

        dt = self._now_utc() or datetime.datetime.now(datetime.timezone.utc)
        position = self.source.position(self._source_elapsed(elapsed), dt)
        if position is None:
            return None
        ra, dec, moving = position
        j2000 = calc_utils.jnow_to_j2000(ra, dec, dt)
        self.position = (round(float(j2000[0]), 4), round(float(j2000[1]), 4))
        if isinstance(self.source, PathSource):
            self.target, self.moving = self._path_target(elapsed)
        else:
            # A slewing mount.
            self.moving = moving
        if moving or self._random.random() < self.settings.failure_rate:
            return FailedSolve(
                diagnostics=SolveDiagnostics(Matches=0),
                last_solve_attempt=now,
                last_solve_success=self._last_success,
            )

        true_ra, true_dec, roll = self.true_attitude(ra, dec, dt)
        noise = self.settings.noise_arcsec / 3600.0
        true_dec += self._random.gauss(0.0, noise)
        cos_dec = max(math.cos(math.radians(true_dec)), 1e-6)
        true_ra += self._random.gauss(0.0, noise) / cos_dec
        j2000_ra, j2000_dec = calc_utils.jnow_to_j2000(true_ra % 360.0, true_dec, dt)
        pointing = Pointing(RA=j2000_ra, Dec=j2000_dec, Roll=roll)
        self._last_success = now
        return SuccessfulSolve(
            camera=pointing,
            aligned=pointing,
            imu_anchor=None,
            last_solve_attempt=now,
            last_solve_success=now,
            diagnostics=SolveDiagnostics(Matches=30, RMSE=noise * 3600.0),
        )
