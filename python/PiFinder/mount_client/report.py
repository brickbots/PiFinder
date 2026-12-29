"""The mount status report: the rows of the mount status page and of the
table on the web Mount page.

The rows come from the MountStatus and the MountInfo that the mount process
publishes, the mount settings, and the location and the time for the
altitude and the azimuth. A value that the driver does not have gives no
row.
"""

import datetime
import time
from typing import TYPE_CHECKING, Any, NamedTuple, Optional

import PiFinder.i18n  # noqa: F401
from PiFinder import calc_utils
from PiFinder.clock import unix_time
from PiFinder.mount_client.settings import MODEL_MOUNT, MODEL_PIFINDER
from PiFinder.mount_client.settings import MAX_ALT_OFF, MIN_ALT_OFF, MountSettings
from PiFinder.types.mount import (
    BUILD_DONE,
    BUILD_FAILED,
    BUILD_RUNNING,
    BUILD_STOPPED,
    MODEL_LEARNING,
    MODEL_NONE,
    MODEL_NO_LOCATION,
    MODEL_NO_TIME,
    MODEL_OPEN,
    MODEL_READY,
    MODEL_UNKNOWN,
    MODEL_UNSUPPORTED,
    ModelBuild,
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


class Section(NamedTuple):
    """A group of the report. The overview shows the header and the summary,
    and the open group also shows the rows. A section without a header is
    always open."""

    header: str
    summary: str
    rows: list[Row]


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
    """The time of day of a time.monotonic() value, in tz (UTC without one)."""
    moment = datetime.datetime.fromtimestamp(
        unix_time(timestamp), tz or datetime.timezone.utc
    )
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
    return Section(_("Connection"), _state(status), rows)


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
    if info.mount_type:
        source = _("Plate solves") if info.mount_type_measured else _("Driver")
        rows.append((_("Type from"), source))
    return Section(_("Driver"), info.firmware_name or info.driver_version, rows)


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
    summary = ""
    if info.tracking is not None:
        summary = _on_off(info.tracking)
        if info.tracking and info.track_mode:
            summary = _track_mode(info)
    return Section(_("Tracking"), summary, rows)


def _position(
    status: MountStatus,
    info: MountInfo,
    location,
    utc_now: Optional[datetime.datetime],
    tz: Optional[datetime.tzinfo],
    now: float,
) -> Section:
    rows: list[Row] = []
    summary = ""
    if status.ra_deg is not None and status.dec_deg is not None:
        rows.append((_("RA"), format_ra(status.ra_deg)))
        rows.append((_("Dec"), format_dec(status.dec_deg)))
        if location is not None and location.lock and utc_now is not None:
            altaz = calc_utils.FastAltAz(location.lat, location.lon, utc_now)
            alt, az = altaz.radec_to_altaz(status.ra_deg, status.dec_deg)
            rows.append((_("Alt"), f"{alt:.1f}°"))
            summary = _("Alt") + f" {alt:.0f}°"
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
    return Section(_("Position"), summary, rows)


def model_name(choice: str) -> str:
    """The name of the model that a point model setting (MODEL_*) uses."""
    if choice == MODEL_PIFINDER:
        return _("PiFinder model")
    if choice == MODEL_MOUNT:
        return _("OnStep model")
    return _("Point model")


def model_state_text(info: MountInfo) -> str:
    """The state of the point model. Each page that shows the state uses this
    text, and MountInfo.model_state is the only source of it."""
    states = {
        MODEL_READY: _("Ready"),
        MODEL_NONE: _("Not built"),
        MODEL_LEARNING: _("Learning"),
        MODEL_OPEN: _("Not complete"),
        MODEL_NO_LOCATION: _("No location"),
        MODEL_NO_TIME: _("No time"),
        MODEL_UNKNOWN: _("Not known"),
        MODEL_UNSUPPORTED: _("Mount has none"),
    }
    return states.get(info.model_state, _("Off"))


def _build_rows(build: Optional[ModelBuild], tz) -> list[Row]:
    """The end of the last build of a point model."""
    if build is None or build.state == BUILD_RUNNING:
        return []
    results = {
        BUILD_DONE: _("Done"),
        BUILD_FAILED: _("Failed"),
        BUILD_STOPPED: _("Stopped"),
    }
    rows: list[Row] = [(_("Last build"), results.get(build.state, build.state))]
    if build.reason:
        rows.append((_("Reason"), build.reason))
    if build.ended_at:
        rows.append((_("Ended"), _clock(build.ended_at, tz)))
    rows.append((_("Solved"), str(build.solved)))
    return rows


def _pointing_model(
    status: MountStatus,
    info: MountInfo,
    settings: MountSettings,
    utc_now: Optional[datetime.datetime],
    tz,
) -> Section:
    build = status.build
    mount = info.mount_model
    running = build is not None and build.state == BUILD_RUNNING
    summary = model_state_text(info)
    rows: list[Row] = []
    if running and build is not None:
        summary = f"{build.point}/{build.total}" if build.point else _("Starting")
        rows.append((_("Building"), summary))
    elif info.model_state == MODEL_OPEN and mount is not None:
        rows.append((_("State"), summary))
        rows.append((_("Waits for"), f"{mount.point}/{mount.total}"))
    else:
        rows.append((_("State"), summary))
    model = info.pointing_model
    if model is not None:
        rows += [
            (_("Points"), str(model.points)),
            (_("Error"), format_distance(model.rms_deg)),
            (_("Expected"), format_distance(model.expected_deg)),
            (_("Tilt"), f"{model.tilt_deg:.2f}°"),
            (_("Cone"), f"{model.cone_deg:+.2f}°"),
        ]
        if model.track_rate_deg_s is not None:
            rate = model.track_rate_deg_s * 3600.0
            rows.append((_("Tracking"), f'+{rate:.2f}"/s'))
        if model.learned and utc_now is not None:
            age = utc_now.timestamp() - model.learned
            rows.append((_("Last point"), format_duration(age)))
    if mount is not None and mount.state == MODEL_READY:
        if mount.total:
            rows.append((_("Points"), str(mount.total)))
        if mount.tilt_alt_deg is not None and mount.tilt_az_deg is not None:
            rows.append((_("Tilt alt"), f"{mount.tilt_alt_deg:+.2f}°"))
            rows.append((_("Tilt az"), f"{mount.tilt_az_deg:+.2f}°"))
        if mount.stored is not None:
            rows.append((_("Stored"), _("Yes") if mount.stored else _("Not yet")))
    if info.first_slew_deg is not None:
        rows.append((_("First slew"), format_distance(info.first_slew_deg)))
    if info.moved_at is not None and info.moved_deg is not None:
        rows.append((_("Mount moved"), format_distance(info.moved_deg)))
        rows.append((_("Moved at"), _clock(info.moved_at, tz)))
    rows += _build_rows(build, tz)
    return Section(model_name(settings.pointing_model), summary, rows)


def _settings(status: Optional[MountStatus], settings: MountSettings) -> Section:
    min_alt = _("Off") if settings.min_alt == MIN_ALT_OFF else f"{settings.min_alt}°"
    max_alt = _("Off") if settings.max_alt == MAX_ALT_OFF else f"{settings.max_alt}°"
    rows: list[Row] = [
        (_("Min alt"), min_alt),
        (_("Max alt"), max_alt),
        (_("Mount limit"), _on_off(settings.limit_override)),
        (_("Keep centred"), _on_off(settings.recenter)),
        (
            _("Mount sync"),
            _on_off(settings.sync) if settings.sync_used else _("Not used"),
        ),
        (
            _("Point model"),
            {
                MODEL_PIFINDER: "PiFinder",
                MODEL_MOUNT: "OnStep",
            }.get(settings.pointing_model, _("Off")),
        ),
    ]
    if status is not None and status.slew_rate:
        rows.append((_("Arrow rate"), status.slew_rate))
    return Section(_("Settings"), "", rows)


def _faults(status: MountStatus, info: MountInfo, tz) -> Section:
    rows: list[Row] = []
    summary = ""
    if status.error:
        if info.fault_at is not None:
            summary = _clock(info.fault_at, tz)
            rows.append((_("Time"), _clock(info.fault_at, tz)))
        rows.append(("", status.error))
    return Section(_("Faults"), summary, rows)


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
    day, UTC without one. ``now`` is time.monotonic().
    """
    if not settings.enabled:
        return [Section("", "", [(_("Mount control off"), "")])]
    now = time.monotonic() if now is None else now
    if status is None or status.is_stale(now):
        return [
            Section("", "", [(_("No mount status"), "")]),
            _settings(None, settings),
        ]
    info = info or MountInfo()
    sections = [_connection(status, info, now)]
    if status.phase not in UNCONNECTED_PHASES:
        sections += [
            _driver(info),
            _tracking(info),
            _position(status, info, location, utc_now, tz, now),
            _pointing_model(status, info, settings, utc_now, tz),
        ]
    sections += [_settings(status, settings), _faults(status, info, tz)]
    return [section for section in sections if section.rows]
