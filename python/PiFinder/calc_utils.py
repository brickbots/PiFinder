import math
import numpy as np
from typing import Tuple, Optional

import erfa  # type: ignore[import-untyped]
from skyfield.api import (
    wgs84,
    Loader,
    Angle,
    position_of_radec,
    load_constellation_map,
)
from skyfield.constants import T0 as J2000
from skyfield.magnitudelib import planetary_magnitude
import PiFinder.utils as utils
import json
import hashlib
import logging

logger = logging.getLogger("Catalogs.calc_utils")


class FastAltAz:
    """
    Fast spherical-trig RA/Dec -> Alt/Az conversion.

    Treats catalog RA/Dec as apparent (no precession / nutation /
    aberration). For PiFinder this is fine -- alt/az is used for
    "above the horizon" visibility filtering, not for telescope
    pointing. Total error vs a full apparent-place chain is ~0.3 deg
    in 2026, dominated by J2000 -> epoch precession.

    Construct once per (lat, lon, dt); call radec_to_altaz() for many
    objects. `dt` must be timezone-aware (UTC handling via timestamp()).
    """

    # GMST polynomial coefficients (IAU 1982 / Meeus Ch 12), in seconds.
    _GMST_C0 = 67310.54841
    _GMST_C1 = 876600.0 * 3600.0 + 8640184.812866
    _GMST_C2 = 0.093104
    _GMST_C3 = -6.2e-6

    def __init__(self, lat, lon, dt):
        self.lat = lat
        self.lon = lon
        self.dt = dt

        # Precompute lat trig -- reused for every star.
        self._sin_lat = math.sin(math.radians(lat))
        self._cos_lat = math.cos(math.radians(lat))

        # IAU-1982 GMST from UTC. Earth-rotation only; nutation /
        # equation-of-equinoxes are omitted (sub-arcsec).
        jd = 2440587.5 + dt.timestamp() / 86400.0
        T = (jd - 2451545.0) / 36525.0
        gmst_sec = (
            self._GMST_C0
            + self._GMST_C1 * T
            + self._GMST_C2 * T * T
            + self._GMST_C3 * T * T * T
        ) % 86400.0
        # 86400 sec / 360 deg = 240 sec per degree.
        self.local_siderial_time = (gmst_sec / 240.0 + lon) % 360.0

    def radec_to_altaz(self, ra, dec, alt_only=False) -> Tuple[float, Optional[float]]:
        ha_rad = math.radians((self.local_siderial_time - ra) % 360.0)
        dec_rad = math.radians(dec)
        sin_dec = math.sin(dec_rad)
        cos_dec = math.cos(dec_rad)
        sin_ha = math.sin(ha_rad)
        cos_ha = math.cos(ha_rad)

        sin_alt = sin_dec * self._sin_lat + cos_dec * self._cos_lat * cos_ha
        # Clamp for FP rounding past +/- 1.
        if sin_alt > 1.0:
            sin_alt = 1.0
        elif sin_alt < -1.0:
            sin_alt = -1.0
        alt_deg = math.degrees(math.asin(sin_alt))

        # Bennett (1982) refraction -- lifts apparent altitude above horizon.
        if alt_deg > -1.0:
            cot_arg = math.radians(alt_deg + 7.31 / (alt_deg + 4.4))
            alt_deg += (1.0 / math.tan(cot_arg)) / 60.0

        if alt_only:
            return alt_deg, None

        # Az from north, east-positive. atan2 gives the correct quadrant.
        y = -cos_dec * sin_ha
        x = sin_dec * self._cos_lat - cos_dec * self._sin_lat * cos_ha
        az_deg = math.degrees(math.atan2(y, x)) % 360.0
        return alt_deg, az_deg

    def radec_to_alt_array(self, ra: np.ndarray, dec: np.ndarray) -> np.ndarray:
        """
        Apparent altitude in degrees for arrays of RA/Dec in degrees: the
        same calculation as radec_to_altaz(alt_only=True), done with numpy.
        A NaN coordinate gives a NaN altitude.
        """
        ha_rad = np.radians((self.local_siderial_time - ra) % 360.0)
        dec_rad = np.radians(dec)
        sin_alt = np.sin(dec_rad) * self._sin_lat + np.cos(dec_rad) * (
            self._cos_lat * np.cos(ha_rad)
        )
        alt_deg = np.degrees(np.arcsin(np.clip(sin_alt, -1.0, 1.0)))

        # Bennett (1982) refraction, only above -1 deg as in radec_to_altaz.
        lifted = alt_deg > -1.0
        low = alt_deg[lifted]
        alt_deg[lifted] = (
            low + (1.0 / np.tan(np.radians(low + 7.31 / (low + 4.4)))) / 60.0
        )
        return alt_deg


def ra_to_deg(ra_h, ra_m, ra_s):
    ra_deg = ra_h
    if ra_m > 0:
        ra_deg += ra_m / 60
    if ra_s > 0:
        ra_deg += ra_s / 60 / 60
    ra_deg *= 15

    return ra_deg


def dec_to_deg(dec, dec_m, dec_s):
    dec_deg = abs(dec)

    if dec_m > 0:
        dec_deg += dec_m / 60
    if dec_s > 0:
        dec_deg += dec_s / 60 / 60
    if dec < 0:
        dec_deg *= -1

    return dec_deg


def dms_to_dec(sign: str, d: int, m: int, s: float) -> float:
    """
    Convert (sign, degrees, arcminutes, arcseconds) to signed Dec degrees.
    The separate sign argument keeps declinations between -1° and 0°
    negative ("-00:30:00"), which a signed degree value cannot represent.
    """
    dec = dec_to_deg(abs(d), m, s)
    return -dec if sign == "-" else dec


def dec_to_dms_exact(dec: float) -> Tuple[str, int, int, float]:
    """
    Convert Dec degrees to (sign, degrees, arcminutes, float arcseconds).
    No rounding; the explicit sign survives declinations between -1° and 0°.
    """
    sign = "+" if dec >= 0 else "-"
    dec = abs(dec)
    d = int(dec)
    fractional_degree = dec - d
    m = int(fractional_degree * 60)
    s = (fractional_degree * 60 - m) * 60
    return sign, d, m, s


def dec_to_dms(dec):
    try:
        dec = float(dec)
    except TypeError:
        return 0, 0, 0
    sign, d, m, s = dec_to_dms_exact(dec)
    if sign == "-":
        d = -d
    return d, m, int(s)


def ra_to_hms_exact(ra: float) -> Tuple[int, int, float]:
    """
    Convert RA degrees to (hours, minutes, float seconds), no rounding.
    """
    if ra < 0.0:
        ra = ra + 360
    mm, hh = math.modf(ra / 15.0)
    ss, mm = math.modf(mm * 60.0)
    return int(hh), int(mm), ss * 60.0


def ra_to_hms(ra):
    try:
        ra = float(ra)
    except TypeError:
        return 0, 0, 0
    hh, mm, ss = ra_to_hms_exact(ra)
    return hh, mm, round(ss)


def epoch_to_epoch(ep_from, ep_to, ra_hours, dec_deg):
    """
    Convert a (ra_h, dec_d) position from one epoch (e.g. 1991.25) to another (e.g. 2000.0)
    """
    # Load the ephemeris
    ts = sf_utils.ts
    from_epoch = ts.tt(jd=ep_from)
    to_epoch = ts.tt(jd=ep_to)
    _p = position_of_radec(ra_hours=ra_hours, dec_degrees=dec_deg, epoch=from_epoch)
    RA_h, Dec, _ = _p.radec(epoch=to_epoch)
    return RA_h, Dec


def b1950_to_j2000(ra_hours, dec_deg):
    """
    Convert an FK4 B1950 position to FK5 J2000.

    B1950 catalogs use the FK4 system: the mean equator and equinox of
    B1950, with the E-terms of aberration in the positions. erfa.fk45z
    removes the E-terms, applies the FK4 -> FK5 equinox correction and
    precesses between the mean equators. A plain precession to J2000 skips
    these steps and adds nutation, which puts the result 10-20" off.

    The position is taken to have no proper motion, as for a typed-in
    position or a deep-sky catalog.

    Returns (RA, Dec) as skyfield Angles, like epoch_to_epoch.
    """
    ra_rad, dec_rad = erfa.fk45z(
        math.radians(ra_hours * 15), math.radians(dec_deg), 1950.0
    )
    return (
        Angle(radians=ra_rad % (2 * math.pi), preference="hours"),
        Angle(radians=dec_rad, signed=True),
    )


def j2000_to_jnow(ra_deg: float, dec_deg: float, dt) -> Tuple[float, float]:
    """
    Convert J2000 RA/Dec (degrees) to the epoch of date at the timezone-aware
    datetime ``dt`` (JNow, the EOD coordinates that INDI mounts use).
    Precession and nutation, no aberration or refraction.
    """
    ts = sf_utils.ts
    _p = position_of_radec(
        ra_hours=ra_deg / 15.0, dec_degrees=dec_deg, epoch=ts.tt(jd=J2000)
    )
    ra, dec, _ = _p.radec(epoch=ts.from_datetime(dt))
    return ra.hours * 15.0, dec.degrees


def jnow_to_j2000(ra_deg: float, dec_deg: float, dt) -> Tuple[float, float]:
    """Inverse of :func:`j2000_to_jnow`."""
    ts = sf_utils.ts
    _p = position_of_radec(
        ra_hours=ra_deg / 15.0, dec_degrees=dec_deg, epoch=ts.from_datetime(dt)
    )
    ra, dec, _ = _p.radec(epoch=ts.tt(jd=J2000))
    return ra.hours * 15.0, dec.degrees


def pointing_snapshot(shared_state):
    """(solution, location, datetime), read once from the shared state.

    Each read is a round trip to the multiprocessing manager. A screen that
    calls aim_degrees for many objects in one frame reads this once and passes
    it on, instead of three round trips per object.
    """
    return shared_state.solution(), shared_state.location(), shared_state.datetime()


def aim_degrees(shared_state, mount_type, screen_direction, target, snapshot=None):
    """
    Returns degrees in either
    az/alt or RA/DEC depending on mount type
    from current position
    to target

    snapshot: a pointing_snapshot() of this frame; read now when None.
    """
    solution, location, dt = (
        snapshot if snapshot is not None else pointing_snapshot(shared_state)
    )
    if location.lock and dt and solution and solution.has_pointing():
        aligned = solution.pointing.aligned.estimate
        if mount_type == "Alt/Az":
            if solution.Alt:
                # We have position and time/date!
                sf_utils.set_location(
                    location.lat,
                    location.lon,
                    location.altitude,
                )
                target_alt, target_az = sf_utils.radec_to_altaz(
                    target.ra,
                    target.dec,
                    dt,
                )
                az_diff = target_az - solution.Az
                az_diff = (az_diff + 180) % 360 - 180

                alt_diff = target_alt - solution.Alt
                alt_diff = (alt_diff + 180) % 360 - 180

                return az_diff, alt_diff
        else:
            # EQ Mount type
            ra_diff = target.ra - aligned.RA
            ra_diff = (ra_diff + 180) % 360 - 180  # Convert to -180 to +180

            dec_diff = target.dec - aligned.Dec
            dec_diff = (dec_diff + 180) % 360 - 180

            return ra_diff, dec_diff
    return None, None


def calc_object_altitude(shared_state, obj) -> Optional[float]:
    solution = shared_state.solution()
    location = shared_state.location()
    dt = shared_state.datetime()
    if location and dt and solution:
        aa = FastAltAz(
            location.lat,
            location.lon,
            dt,
        )
        alt, _ = aa.radec_to_altaz(
            obj.ra,
            obj.dec,
            alt_only=True,
        )
        return alt

    return None


def hadec_to_pa(ha_deg, dec_deg, lat_deg):
    """
    Returns the parallactic angle of an object at (ha, dec) for an observer
    at latitude lat.

    The parallactic angle is the angle between the great circles between the
    zenith (Z) to the source (S) and the North Pole (P) to the source. By
    convention, the parallactic angle is measured from PS to ZS, positive
    towards East. The parallactic angle is negative when H < 0 and positive
    when H > 0. When At the meridian (i.e. H=0), the parallactic angle is 0
    when dec < latitude and +/-180 degrees when dec > latitude.

    INPUTS:
    ha_deg, dec_deg: Hour Angle (HA) and declination of the target [deg]
    lat_deg: Latitude of the observer [deg]

    RETURNS:
    pa_deg: Parallactic angle [deg]
    """
    ha = np.deg2rad(ha_deg)
    dec = np.deg2rad(dec_deg)
    lat = np.deg2rad(lat_deg)

    pa = np.arctan2(np.sin(ha), np.cos(dec) * np.tan(lat) - np.sin(dec) * np.cos(ha))

    return np.rad2deg(pa)  # Parallactic angle [deg]


def hadec_to_roll(ha_deg, dec_deg, lat_deg):
    """
    Returns the roll of a target at a given (HA, Dec) for and observer at
    latitude lat.

    The roll or the field rotation angle, as returned by the Tetra3 solver,
    describes how much the source (S) is rotated on the sky as seen by and
    the observer. The roll measures the same angle as the parallactic but
    measured with a different orientation. See hadec_to_pa() for explanation of
    the parallactic angle. The roll is positive for anti-clockwise rotation of
    ZS to PS when looking out towards the sky.

    INPUTS:
    ha_deg: Hour Angle (HA) of the target [deg]
    dec_deg: Declination of the target [deg]
    lat_deg: Latitude of the observer [deg]

    RETURNS:
    roll: Roll [deg]
    """
    pa_deg = hadec_to_pa(ha_deg, dec_deg, lat_deg)  # Calculate the parallactic angle

    if dec_deg <= lat_deg:
        roll_deg = -pa_deg
    else:
        roll_deg = -pa_deg + np.sign(ha_deg) * 180

    return roll_deg


def hash_dict(d):
    serialized_data = json.dumps(d, sort_keys=True).encode()
    return hashlib.sha256(serialized_data).hexdigest()


class Skyfield_utils:
    """
    Class to persist various
    expensive items that
    skyfield requires (ephemeris, constellations, etc)
    and provide useful util functions using them.
    """

    def __init__(self):
        load = Loader(utils.astro_data_dir)
        self.eph = load("de421.bsp")
        self.earth = self.eph["earth"]
        self.observer_loc = None  # Barycenter used to calculate the target pos
        self._observer_geoid = None  # To get geographic position (lat, long)
        self._last_location = None  # (lat, lon, altitude) of last set_location
        self.constellation_map = load_constellation_map()
        self.ts = load.timescale()
        self._set_planet_names()

    def _set_planet_names(self):
        full_planet_names = [
            name[0]
            for index, name in self.eph.names().items()
            if name[0] != "EARTH" and "BARYCENTER" not in name[0]
        ]
        full_planet_names += [
            "JUPITER_BARYCENTER",
            "SATURN_BARYCENTER",
            "URANUS_BARYCENTER",
            "NEPTUNE_BARYCENTER",
            "PLUTO_BARYCENTER",
        ]
        self.planets = [self.eph[name] for name in full_planet_names]
        self.planet_names = []
        for name in full_planet_names:
            if "BARYCENTER" in name:
                name = name.replace("_BARYCENTER", "")
            self.planet_names.append(name)

    def set_location(self, lat, lon, altitude):
        """
        set observing location.
        lat, long are in degrees. altitude is in meters.
        """
        # Skip the wgs84 rebuilds when the location hasn't changed -- callers
        # like integrator/chart invoke this on every tick.
        if self._last_location == (lat, lon, altitude):
            return
        # Barycenter used to calculate the target position:
        self.observer_loc = self.earth + wgs84.latlon(lat, lon, altitude)
        # To get geographic position (e.g. latitude, longitude)
        # Note: We can't get this info from self.observer_loc
        self._observer_geoid = wgs84.latlon(lat, lon, altitude)
        self._last_location = (lat, lon, altitude)

    def get_lat_lon_alt(self):
        """Returns the observer latitude & longitude in degrees"""
        return (
            self._observer_geoid.latitude.degrees,
            self._observer_geoid.longitude.degrees,
            self._observer_geoid.elevation.m,
        )

    def altaz_to_radec(self, alt, az, dt):
        """
        returns the ra/dec of a specfic
        apparent alt/az at the given time
        """
        t = self.ts.from_datetime(dt)

        observer = self.observer_loc.at(t)
        a = observer.from_altaz(alt_degrees=alt, az_degrees=az)
        ra, dec, _distance = a.radec(epoch=t)
        return ra._degrees, dec._degrees

    def radec_to_altaz(self, ra, dec, dt, atmos=True):
        """
        returns the apparent ALT/AZ of a specific RA/DEC at the given time.

        Implemented via erfa.atco13 (ICRS -> observed), which runs the same
        precession / nutation / aberration / diurnal-aberration chain
        skyfield uses, but in C; ~20x faster than the skyfield call and
        accurate to ~arcsec for finder use. Refraction is included when
        `atmos` is True (standard atmosphere: 1010 hPa, 10 C, 50 % RH).
        """
        if self._last_location is None:
            raise RuntimeError("radec_to_altaz: set_location() must be called first")
        lat, lon, altitude = self._last_location

        # POSIX UTC seconds -> Julian Date, split into two parts to preserve
        # precision over short intervals.
        utc1 = 2440587.5
        utc2 = dt.timestamp() / 86400.0

        phpa = 1010.0 if atmos else 0.0  # 0 hPa disables refraction in atco13.
        aob, zob, _hob, _dob, _rob, _eo = erfa.atco13(
            math.radians(ra),
            math.radians(dec),
            0.0,
            0.0,
            0.0,
            0.0,  # pmRA, pmDec, parallax, RV (unused)
            utc1,
            utc2,
            0.0,  # dut1 (UT1-UTC) -- sub-arcsec impact
            math.radians(lon),
            math.radians(lat),
            altitude,
            0.0,
            0.0,  # polar motion (unused)
            phpa,
            10.0,
            0.5,
            0.55,  # pressure, T(C), RH, wavelength(um)
        )
        alt_deg = 90.0 - math.degrees(zob)
        az_deg = math.degrees(aob) % 360.0
        return alt_deg, az_deg

    def get_lst_hrs(self, dt):
        """
        Returns the local sidereal time in hrs.

        INPUTS:
        dt: Python datetime object (must be timezone-aware)

        RETURNS:
        lst_hrs: Local sidereal time [hrs]
        """
        t = self.ts.from_datetime(dt)
        return self._observer_geoid.lst_hours_at(t)  # LST in hrs

    def ra_to_ha(self, ra_deg, dt):
        """
        Converts RA (right ascension in deg) to HA (hour angle in deg) at time
        dt. Note that HA is in deg.

        INPUTS:
        ra_deg: Right asension [deg]
        dt: Python datetime object (must be timezone-aware)

        RETURNS:
        ha_deg: Hour angle [deg]
        """
        lst_hrs = self.get_lst_hrs(dt)
        ha_hrs = lst_hrs - (ra_deg * 12 / 180)  # ra converted to hrs
        ha_hrs = (ha_hrs + 12) % 24 - 12  # Unwrap to -12 to +12hrs

        return ha_hrs * 180 / 12  # Hour angle [deg]

    def radec_to_pa(self, ra_deg, dec_deg, dt):
        """
        Returns the parallactic angle of an object at (ra, dec) as seen from an
        observer at latitiude, lat and time, dt. See hadec_to_pa() for how
        parallactic angle is defined.

        INPUTS:
        ra_deg: Right ascension [deg]
        dec_deg: Declination [deg]
        dt: Python datetime object (must be timezone-aware)

        RETURNS:
        pa_deg: Parallactic angle [deg]
        """
        ha_deg = self.ra_to_ha(ra_deg, dt)  # Note that HA is in deg
        lat_deg = self._observer_geoid.latitude.degrees
        pa_deg = hadec_to_pa(ha_deg, dec_deg, lat_deg)
        return pa_deg  # Parallactic angle [deg]

    def radec_to_roll(self, ra_deg, dec_deg, dt):
        """
        Returns the roll (field rotation) of an object at (ra, dec) as
        seen from an observer at latitiude, lat and time, dt. See hadec_to_roll()
        for how 'roll' is defined.

        INPUTS:
        ra_deg:
        dec:
        dt:

        RETURNS:
        roll_deg: Roll angle [deg]
        """
        ha_deg = self.ra_to_ha(ra_deg, dt)  # Note that HA is in deg
        lat_deg = self._observer_geoid.latitude.degrees
        roll_deg = hadec_to_roll(ha_deg, dec_deg, lat_deg)

        return roll_deg  # roll angle [deg]

    def radec_to_constellation(self, ra, dec):
        """
        Take a ra/dec and return the constellation
        """
        sky_pos = position_of_radec(Angle(degrees=ra)._hours, dec)
        return self.constellation_map(sky_pos)

    def radec_to_constellations(self, ra: np.ndarray, dec: np.ndarray) -> np.ndarray:
        """``radec_to_constellation`` for arrays of RA and Dec in degrees."""
        sky_pos = position_of_radec(np.asarray(ra) / 15.0, np.asarray(dec))
        return self.constellation_map(sky_pos)

    def calc_planets(self, dt):
        """Returns dictionary with all planet positions:
        {'SUN': {'radec': (279.05819685702846, -23.176809282384962),
                 'radec_pretty': ((18.0, 36.0, 14), (-23, 10, 36.51)),
                 'altaz': (1.667930045300066, 228.61434416619613)},
        }
        """
        if not self.observer_loc:
            logger.warning("no observer location set")
            return {}
        t = self.ts.from_datetime(dt)
        observer = self.observer_loc.at(t)
        planet_dict = {}
        for name, planet in zip(self.planet_names, self.planets):
            astrometric = observer.observe(planet).apparent()
            ra, dec, _ = astrometric.radec()
            alt, az, _ = astrometric.altaz()
            ra_dec = (ra._degrees, dec.degrees)
            ra_dec_pretty = (ra_to_hms(ra._degrees), dec_to_dms(dec.degrees))
            alt_az = (alt.degrees, az.degrees)
            try:
                mag = float(planetary_magnitude(astrometric))
            except ValueError:
                mag = float("nan")
            if math.isnan(mag):
                mag = "?"
            else:
                mag = "%.2f" % mag

            if "BARYCENTER" in name:
                name = name.replace("_BARYCENTER", "")
            planet_dict[name] = {
                "radec": ra_dec,
                "radec_pretty": ra_dec_pretty,
                "altaz": alt_az,
                "mag": mag,
            }
        return planet_dict


sf_utils = Skyfield_utils()
