"""The mount status report: the rows of the mount status page and of the
table on the web Mount page.

The rows come from the MountStatus and the MountInfo that the mount process
publishes, the mount settings, and the location and the time for the
altitude and the azimuth. A value that the driver does not have gives no
row.
"""

import datetime
import time
from typing import TYPE_CHECKING, Any, Optional

import PiFinder.i18n  # noqa: F401
from PiFinder import calc_utils
from PiFinder.mount_client import pointing_model
from PiFinder.mount_client.settings import MIN_ALT_OFF, MountSettings
from PiFinder.types.mount import (
    UNCONNECTED_PHASES,
    MountInfo,
    MountStatus,
    format_distance,
)

if TYPE_CHECKING:

    def _(a) -> Any:
        return a


# One row: a label and a value. A row with an empty label is a line of
# text, and a row with an empty value is a label alone.
Row = tuple[str, str]
# A header and its rows. An empty header shows no header.
Section = tuple[str, list[Row]]


def format_duration(seconds: float) -> str:
    """A time span in the two largest units: "2h 05m", "4m 12s", "35s"."""
    seconds = max(0, int(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def format_ra(ra_deg: float) -> str:
    """RA in hours, minutes and seconds, rounded to the second."""
    total = round((ra_deg % 360.0) / 15.0 * 3600) % 86400
    minutes, seconds = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02d}h{minutes:02d}m{seconds:02d}s"


def format_dec(dec_deg: float) -> str:
    """Dec in degrees, arcminutes and arcseconds, rounded to the second."""
    sign = "-" if dec_deg < 0 else "+"
    minutes, seconds = divmod(round(abs(dec_deg) * 3600), 60)
    degrees, minutes = divmod(minutes, 60)
    return f"{sign}{degrees:02d}°{minutes:02d}'{seconds:02d}\""


def _clock(timestamp: float, tz: Optional[datetime.tzinfo]) -> str:
    """The time of day of a time.time() value, in tz (UTC without one)."""
    moment = datetime.datetime.fromtimestamp(timestamp, tz or datetime.timezone.utc)
    return moment.strftime("%H:%M:%S")


def _on_off(value: bool) -> str:
    return _("On") if value else _("Off")


def _state(status: MountStatus) -> str:
    if status.phase == "MOUNT_INIT_TELESCOPE":
        return _("Connecting")
    if status.phase in UNCONNECTED_PHASES:
        return _("Not connected")
    if status.parked:
        return _("Parked")
    return _("Connected")


def _connection(status: MountStatus, info: MountInfo, now: float) -> Section:
    rows: list[Row] = [(_("State"), _state(status))]
    connected = status.phase not in UNCONNECTED_PHASES
    if connected and info.connected_at is not None:
        rows.append((_("Uptime"), format_duration(now - info.connected_at)))
    if status.model:
        rows.append((_("Mount"), status.model))
    if connected and info.port:
        port = (
            info.port.rsplit("/", 1)[-1] if info.connection == "serial" else info.port
        )
        rows.append((_("Link"), port))
    if connected and info.baud:
        rows.append((_("Baud"), info.baud))
    return _("Connection"), rows


def _driver(info: MountInfo) -> Section:
    rows: list[Row] = []
    if info.driver:
        rows.append((_("Driver"), info.driver))
    if info.driver_version:
        rows.append((_("Version"), info.driver_version))
    firmware = f"{info.firmware_name} {info.firmware_number}".strip()
    if firmware:
        rows.append((_("Firmware"), firmware))
    if info.firmware_date:
        rows.append((_("FW date"), info.firmware_date))
    if info.mount_type == "altaz":
        rows.append((_("Type"), _("Alt-az")))
    elif info.mount_type == "equatorial":
        rows.append((_("Type"), _("Equatorial")))
    return _("Driver"), rows


def _track_mode(info: MountInfo) -> str:
    names = {
        "TRACK_SIDEREAL": _("Sidereal"),
        "TRACK_LUNAR": _("Lunar"),
        "TRACK_SOLAR": _("Solar"),
        "TRACK_CUSTOM": _("Custom rate"),
    }
    return names.get(info.track_mode, info.track_mode_label or info.track_mode)


def _tracking(info: MountInfo) -> Section:
    rows: list[Row] = []
    if info.tracking is not None:
        rows.append((_("State"), _on_off(info.tracking)))
    if info.track_mode:
        rows.append((_("Mode"), _track_mode(info)))
    sides = {"PIER_EAST": _("East"), "PIER_WEST": _("West")}
    if info.pier_side in sides:
        rows.append((_("Pier side"), sides[info.pier_side]))
    return _("Tracking"), rows


def _position(
    status: MountStatus,
    info: MountInfo,
    location,
    utc_now: Optional[datetime.datetime],
    tz: Optional[datetime.tzinfo],
    now: float,
) -> Section:
    rows: list[Row] = []
    if status.ra_deg is not None and status.dec_deg is not None:
        rows.append((_("RA"), format_ra(status.ra_deg)))
        rows.append((_("Dec"), format_dec(status.dec_deg)))
        if location is not None and location.lock and utc_now is not None:
            altaz = calc_utils.FastAltAz(location.lat, location.lon, utc_now)
            alt, az = altaz.radec_to_altaz(status.ra_deg, status.dec_deg)
            rows.append((_("Alt"), f"{alt:.1f}°"))
            if az is not None:
                rows.append((_("Az"), f"{az:.1f}°"))
    if status.distance_deg is not None:
        rows.append((_("To target"), format_distance(status.distance_deg)))
    if info.synced_at is not None:
        rows.append((_("Last sync"), _clock(info.synced_at, tz)))
        rows.append((_("Sync age"), format_duration(now - info.synced_at)))
    if info.pointing_offset is not None:
        d_ra, d_dec = info.pointing_offset
        rows.append((_("Offset RA"), f"{d_ra:+.3f}°"))
        rows.append((_("Offset Dec"), f"{d_dec:+.3f}°"))
    return _("Position"), rows


def _pointing_model(info: MountInfo, settings: MountSettings) -> Section:
    rows: list[Row] = []
    model = info.pointing_model
    if model is not None:
        rows = [
            (_("Points"), str(model.points)),
            (_("Error"), format_distance(model.rms_deg)),
            (_("Tilt"), f"{model.tilt_deg:.2f}°"),
            (_("Cone"), f"{model.cone_deg:+.2f}°"),
        ]
    elif settings.pointing_model == pointing_model.PIFINDER:
        rows = [(_("Not built"), "")]
    return _("Point model"), rows


def _settings(status: Optional[MountStatus], settings: MountSettings) -> Section:
    min_alt = _("Off") if settings.min_alt == MIN_ALT_OFF else f"{settings.min_alt}°"
    rows: list[Row] = [
        (_("Min alt"), min_alt),
        (_("Mount limit"), _on_off(settings.limit_override)),
        (_("Keep centred"), _on_off(settings.recenter)),
        (_("Mount sync"), _on_off(settings.sync)),
        (
            _("Point model"),
            {
                pointing_model.PIFINDER: "PiFinder",
                pointing_model.MOUNT: _("Mount"),
            }.get(settings.pointing_model, _("Off")),
        ),
    ]
    if status is not None and status.slew_rate:
        rows.append((_("Arrow rate"), status.slew_rate))
    return _("Settings"), rows


def _faults(status: MountStatus, info: MountInfo, tz) -> Section:
    rows: list[Row] = []
    if status.error:
        if info.fault_at is not None:
            rows.append((_("Time"), _clock(info.fault_at, tz)))
        rows.append(("", status.error))
    return _("Faults"), rows


def report_sections(
    status: Optional[MountStatus],
    info: Optional[MountInfo],
    settings: MountSettings,
    location=None,
    utc_now: Optional[datetime.datetime] = None,
    tz: Optional[datetime.tzinfo] = None,
    now: Optional[float] = None,
) -> list[Section]:
    """The sections of the report, with no empty section.

    ``location`` and ``utc_now`` give the altitude and the azimuth (no rows
    without a location lock or a time). ``tz`` is the zone of the times of
    day, UTC without one. ``now`` is time.time().
    """
    if not settings.enabled:
        return [("", [(_("Mount control off"), "")])]
    now = time.time() if now is None else now
    if status is None or status.is_stale(now):
        return [("", [(_("No mount status"), "")]), _settings(None, settings)]
    info = info or MountInfo()
    sections = [_connection(status, info, now)]
    if status.phase not in UNCONNECTED_PHASES:
        sections += [
            _driver(info),
            _tracking(info),
            _position(status, info, location, utc_now, tz, now),
            _pointing_model(info, settings),
        ]
    sections += [_settings(status, settings), _faults(status, info, tz)]
    return [(header, rows) for header, rows in sections if rows]
