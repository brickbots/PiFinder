"""Follow a moving target with a goto mount.

A moving target is anything that gives its position and its rates at a
time: a Solar System body, or a comet as a list of position samples.
``TargetFollow`` is the plan of the follow, the same for all of them. The
mount control calls it and moves the mount.

A fast target moves far during a slew, so a single goto is too late when it
ends. The follow of a fast target works in stages:

1. AIM: goto the position where the target will be after the expected
   slew time (the lead).
2. WAIT: the mount is there first. Wait until the target arrives.
3. TRACK: set custom track rates equal to the target motion and update
   them every second. If the error grows too large, aim again.
4. PASS: a mount without custom track rates holds the aim point. The
   target crosses the eyepiece. When it is past, aim again.

A slow target (a comet, a planet) has no lead and no WAIT: the goto ends on
the target, then TRACK or PASS starts.

Each slew measures its duration, and the next lead uses it. Positions are
topocentric RA/Dec of date (JNow), the frame of the mount.

The user can correct the path during the follow (``TargetFollow.nudge``):
an offset north and east of the prediction.
"""

from __future__ import annotations

import math
from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Optional, Protocol, Sequence

from skyfield.api import wgs84

from PiFinder.calc_utils import FastAltAz, sf_utils

# Lead of the first slew to a fast target, before a slew time is measured.
DEFAULT_LEAD_S = 20.0
MIN_LEAD_S = 5.0
MAX_LEAD_S = 90.0
# The lead is this factor times the measured slew time.
LEAD_MARGIN = 1.3
# A target faster than this needs a lead and a wait (degrees per second).
FAST_DEG_S = 0.005
# In TRACK, aim again when the mount is this far from the target.
TRACK_MAX_ERROR_DEG = 0.5
# In PASS, aim again when the target is this far from the mount: this
# angle, or the motion of the target in PASS_SECONDS if that is less.
PASS_DISTANCE_DEG = 1.0
PASS_SECONDS = 60.0
PASS_MIN_DISTANCE_DEG = 0.02
# The follow ends when the target is lower than this.
MIN_ALT_DEG = 5.0
# Seconds between two track rate updates.
RATE_UPDATE_S = 1.0
# In TRACK, the rates remove an offset to the target in about this time,
# at most this fast.
CORRECTION_S = 5.0
MAX_CORRECTION_DEG_S = 0.1
# Largest user correction in degrees.
MAX_OFFSET_DEG = 5.0

# The rotation of the Earth relative to the stars, in degrees per solar day.
SIDEREAL_DEG_PER_DAY = 360.98564736629
# A target whose motion differs from a fixed point in alt-az by less than
# this (degrees per second, 1.8"/s) stays in view with tracking off.
GROUND_FIXED_DEG_S = 0.0005


class FollowStage(Enum):
    AIM = "aim"
    WAIT = "wait"
    TRACK = "track"
    PASS = "pass"


@dataclass(frozen=True)
class FollowPoint:
    """A target at one time, in the frame of the mount."""

    ra: float  # degrees, JNow
    dec: float
    ra_rate: float  # degrees per second
    dec_rate: float
    alt: float

    @property
    def speed(self) -> float:
        """Motion on the sky in degrees per second."""
        return math.hypot(
            self.ra_rate * math.cos(math.radians(self.dec)), self.dec_rate
        )


def ground_fixed(point: FollowPoint) -> bool:
    """True when the target is almost fixed in alt-az: its RA grows at the
    sidereal rate and its Dec stays the same."""
    sidereal = SIDEREAL_DEG_PER_DAY / 86400.0
    off_ra = (point.ra_rate - sidereal) * math.cos(math.radians(point.dec))
    return math.hypot(off_ra, point.dec_rate) < GROUND_FIXED_DEG_S


class MovingTarget(Protocol):
    """A target of a follow."""

    name: str

    def point(self, unix_time: float) -> FollowPoint: ...

    def altitude(self, ra: float, dec: float, unix_time: float) -> float:
        """The altitude (degrees) of a JNow position at the site of the
        target, at this time."""
        ...


def wrap_degrees(angle: float) -> float:
    """An angle difference in the range -180 to 180 degrees."""
    return (angle + 540.0) % 360.0 - 180.0


def angular_distance(ra1: float, dec1: float, ra2: float, dec2: float) -> float:
    r1, d1, r2, d2 = map(math.radians, (ra1, dec1, ra2, dec2))
    cos_d = math.sin(d1) * math.sin(d2) + math.cos(d1) * math.cos(d2) * math.cos(
        r1 - r2
    )
    return math.degrees(math.acos(max(-1.0, min(1.0, cos_d))))


def _altitude(lat: float, lon: float, ra: float, dec: float, unix_time: float) -> float:
    """The altitude (degrees) of a JNow position at a site and a time."""
    dt = datetime.fromtimestamp(unix_time, tz=timezone.utc)
    alt, _az = FastAltAz(lat, lon, dt).radec_to_altaz(ra, dec, alt_only=True)
    return alt


def _skyfield_point(apparent_at, unix_time: float, step_s: float) -> FollowPoint:
    """The point of a skyfield target: position now, rates from the position
    ``step_s`` later. ``apparent_at(times)`` gives the topocentric position."""
    dt = datetime.fromtimestamp(unix_time, tz=timezone.utc)
    times = sf_utils.ts.from_datetimes([dt, dt + timedelta(seconds=step_s)])
    position = apparent_at(times)
    ra, dec, _distance = position.radec(epoch="date")
    alt, _az, _range = position.altaz()
    ra_deg = ra._degrees
    dec_deg = dec.degrees
    return FollowPoint(
        ra=float(ra_deg[0]) % 360.0,
        dec=float(dec_deg[0]),
        ra_rate=float(wrap_degrees(ra_deg[1] - ra_deg[0]) / step_s),
        dec_rate=float((dec_deg[1] - dec_deg[0]) / step_s),
        alt=float(alt.degrees[0]),
    )


class BodyTarget:
    """A body of the ephemeris: the Moon, the Sun or a planet. The position
    is topocentric, so the parallax of the Moon is in it."""

    RATE_STEP_S = 60.0

    def __init__(self, body: str, lat: float, lon: float, altitude_m: float):
        bodies = dict(zip(sf_utils.planet_names, sf_utils.planets))
        if body.upper() not in bodies:
            raise ValueError(f"unknown body {body!r}")
        self.name = body.capitalize()
        self._body = bodies[body.upper()]
        self._observer = sf_utils.eph["earth"] + wgs84.latlon(lat, lon, altitude_m)
        self._lat, self._lon = lat, lon

    def point(self, unix_time: float) -> FollowPoint:
        return _skyfield_point(
            lambda times: self._observer.at(times).observe(self._body).apparent(),
            unix_time,
            self.RATE_STEP_S,
        )

    def altitude(self, ra: float, dec: float, unix_time: float) -> float:
        return _altitude(self._lat, self._lon, ra, dec, unix_time)


class SampledTarget:
    """A target given as position samples (unix time, RA, Dec in JNow
    degrees), in time order. Used for comets: the process that
    has the orbit computes the samples, the mount process only interpolates.
    After the last sample the target continues at the last rates."""

    def __init__(
        self,
        name: str,
        samples: Sequence[tuple[float, float, float]],
        lat: float,
        lon: float,
    ):
        if len(samples) < 2:
            raise ValueError("a sampled target needs two samples or more")
        self.name = name
        self._samples = sorted(
            (float(t), float(ra), float(dec)) for t, ra, dec in samples
        )
        self._times = [sample[0] for sample in self._samples]
        if any(b <= a for a, b in zip(self._times, self._times[1:])):
            raise ValueError("two samples have the same time")
        self._lat, self._lon = lat, lon

    def point(self, unix_time: float) -> FollowPoint:
        index = bisect_right(self._times, unix_time) - 1
        index = max(0, min(len(self._samples) - 2, index))
        t0, ra0, dec0 = self._samples[index]
        t1, ra1, dec1 = self._samples[index + 1]
        ra_rate = wrap_degrees(ra1 - ra0) / (t1 - t0)
        dec_rate = (dec1 - dec0) / (t1 - t0)
        ra = (ra0 + ra_rate * (unix_time - t0)) % 360.0
        dec = max(-90.0, min(90.0, dec0 + dec_rate * (unix_time - t0)))
        alt = self.altitude(ra, dec, unix_time)
        return FollowPoint(ra, dec, ra_rate, dec_rate, alt)

    def altitude(self, ra: float, dec: float, unix_time: float) -> float:
        return _altitude(self._lat, self._lon, ra, dec, unix_time)


def target_from_command(command: dict, location) -> MovingTarget:
    """The target of a ``follow_target`` command.

    ``kind`` is "samples" (with name and samples). Raises KeyError or
    ValueError for a bad command.
    """
    kind = command["kind"]
    if kind == "samples":
        return SampledTarget(
            command.get("name", "Target"),
            command["samples"],
            location.lat,
            location.lon,
        )
    raise ValueError(f"unknown target kind {kind!r}")


class TargetFollow:
    """The plan of a follow. The mount control calls it and moves the mount."""

    def __init__(self, target: MovingTarget, now: float):
        self.name = target.name
        self._target = target
        # The user correction: degrees north and east.
        self.offset_north = 0.0
        self.offset_east = 0.0
        self.fast = target.point(now).speed > FAST_DEG_S
        self.lead_s = DEFAULT_LEAD_S if self.fast else 0.0
        self.stage = FollowStage.AIM
        self.aim_time: Optional[float] = None
        self.aim_ra: Optional[float] = None
        self.aim_dec: Optional[float] = None
        self.slew_started: Optional[float] = None
        self.last_rate_update = 0.0
        self.last_alt_check = 0.0
        self.aim_count = 0

    @property
    def target(self) -> MovingTarget:
        """The target without the user correction."""
        return self._target

    def point(self, unix_time: float) -> FollowPoint:
        """The target with the user correction. The altitude is that of
        the corrected position: the altitude limit applies to the place
        where the mount points."""
        point = self._target.point(unix_time)
        north, east = self.offset_north, self.offset_east
        if not north and not east:
            return point
        dec = max(-89.9, min(89.9, point.dec + north))
        ra = (point.ra + east / math.cos(math.radians(dec))) % 360.0
        alt = self._target.altitude(ra, dec, unix_time)
        return FollowPoint(ra, dec, point.ra_rate, point.dec_rate, alt)

    def nudge(self, north_deg: float, east_deg: float, now: float) -> None:
        """Move the path by this angle on the sky: the target is north_deg
        north and east_deg east of the prediction. The offsets change at
        once."""
        self.offset_north = clamp(self.offset_north + north_deg, MAX_OFFSET_DEG)
        self.offset_east = clamp(self.offset_east + east_deg, MAX_OFFSET_DEG)

    # -- stages -------------------------------------------------------------

    def aim(self, now: float) -> FollowPoint:
        """Start an AIM: the point where the target is after the lead."""
        self.aim_time = now + self.lead_s
        target = self.point(self.aim_time)
        self.aim_ra, self.aim_dec = target.ra, target.dec
        self.slew_started = now
        self.stage = FollowStage.AIM
        self.aim_count += 1
        return target

    def slew_done(self, now: float) -> None:
        """The mount is at the aim point: learn the slew time, then wait."""
        if self.fast and self.slew_started is not None:
            measured = now - self.slew_started
            self.lead_s = min(MAX_LEAD_S, max(MIN_LEAD_S, measured * LEAD_MARGIN))
        self.stage = FollowStage.WAIT

    def late(self, now: float) -> bool:
        """The fast target passed the aim point before the slew ended."""
        return self.fast and self.aim_time is not None and now > self.aim_time

    def arrived(self, now: float) -> bool:
        return self.aim_time is not None and now >= self.aim_time

    def seconds_to_arrival(self, now: float) -> float:
        return 0.0 if self.aim_time is None else max(0.0, self.aim_time - now)

    def rate_update_due(self, now: float) -> bool:
        if now - self.last_rate_update >= RATE_UPDATE_S:
            self.last_rate_update = now
            return True
        return False

    def alt_check_due(self, now: float) -> bool:
        """True once per RATE_UPDATE_S: the time to check the altitude."""
        if now - self.last_alt_check >= RATE_UPDATE_S:
            self.last_alt_check = now
            return True
        return False

    def pass_distance(self, point: FollowPoint) -> float:
        """In PASS: the angle between mount and target that starts a new aim."""
        return min(
            PASS_DISTANCE_DEG,
            max(PASS_MIN_DISTANCE_DEG, point.speed * PASS_SECONDS),
        )


def clamp(value: float, limit: float) -> float:
    """The value, limited to the range -limit to limit."""
    return max(-limit, min(limit, value))
