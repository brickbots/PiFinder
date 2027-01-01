"""Mount control settings: the config options, the presets, the web form
check, and the devices on the PiFinder access point."""

import glob
import os
import re
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping, Optional

import PiFinder.i18n  # noqa: F401
from PiFinder.mount_client import indi_drivers

if TYPE_CHECKING:

    def _(a) -> Any:
        return a


CONNECTIONS = ("usb", "wifi")
BAUD_RATES = (9600, 19200, 38400, 57600, 115200)
USB_PORTS = ("/dev/ttyUSB0", "/dev/ttyUSB1", "/dev/ttyACM0", "/dev/ttyACM1")
# The port value "auto": PiFinder finds the USB serial device of the mount at
# each connect (port_search.py).
AUTO_PORT = "auto"
# Links with the serial number of each plugged-in USB-serial device. They do
# not change when two devices get their ttyUSB numbers in another order.
BY_ID_DIR = "/dev/serial/by-id"
# The USB serial devices, for a system without the by-id links.
DEV_GLOBS = ("/dev/ttyUSB*", "/dev/ttyACM*")
# A by-id link with one of these words in its name is a GPS receiver, not a
# mount (lower case).
GPS_WORDS = ("u-blox", "gps", "gnss")
# The min_alt value for no altitude limit.
MIN_ALT_OFF = -90
# The max_alt value for no maximum altitude.
MAX_ALT_OFF = 90
# The lowest and the highest value (degrees) that the user can enter for the
# two limits.
ALT_RANGE = (0, 90)
# The point model of a goto: none, the one that PiFinder calculates
# (pointing_model.py), or the one inside the mount (mount_model.py). The values
# are here because the USB port search runs with a Python without numpy.
MODEL_OFF = "off"
MODEL_PIFINDER = "pifinder"
MODEL_MOUNT = "mount"
MODEL_CHOICES = (MODEL_OFF, MODEL_PIFINDER, MODEL_MOUNT)
# The Mount Type setting of the whole PiFinder: the Push-To numbers, the driver
# and the gotos use it. Its two values, and the MountSettings.setup of each.
TYPE_OPTION = "mount_type"
SETUP_OF_TYPE = {"Alt/Az": indi_drivers.ALTAZ, "EQ": indi_drivers.EQUATORIAL}
# True when the user answered the Mount Type for the selected mount. Alt/Az is
# the default of TYPE_OPTION, so the value alone is not an answer.
TYPE_ANSWERED_OPTION = "mount_type_answered"
# Config option of each MountSettings field. ``setup`` comes from TYPE_OPTION
# and TYPE_ANSWERED_OPTION.
OPTIONS = {
    "enabled": "mount_control",
    "model": "mount_control_model",
    "connection": "mount_control_connection",
    "port": "mount_control_port",
    "baud": "mount_control_baud",
    "address": "mount_control_address",
    "min_alt": "mount_control_min_alt",
    "max_alt": "mount_control_max_alt",
    "limit_override": "mount_control_limit_override",
    "recenter": "mount_control_recenter",
    "tracking": "mount_control_tracking",
    "sync": "mount_control_sync",
    "pointing_model": "mount_control_pointing_model",
}
# The fields that the mount process applies without a new connect: the
# altitude limits, keep centred, tracking, sync and the pointing model. A
# change of only these fields keeps the mount connected.
LIVE_FIELDS = (
    "min_alt",
    "max_alt",
    "limit_override",
    "recenter",
    "tracking",
    "sync",
    "pointing_model",
)
PRESETS_OPTION = "mount_control_presets"
# The longest wait of a satellite follow at its meet point, in minutes.
MAX_WAIT_OPTION = "mount_control_max_wait_min"
MAX_WAIT_DEFAULT_MIN = 30
MAX_WAIT_CHOICES_MIN = (15, 30, 60, 120)


def max_wait_min(cfg) -> float:
    """The wait setting, or the default for a value that is not a number
    above zero."""
    value = cfg.get_option(MAX_WAIT_OPTION, MAX_WAIT_DEFAULT_MIN)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return float(MAX_WAIT_DEFAULT_MIN)
    return float(value)


@dataclass(frozen=True)
class MountSettings:
    """The mount control settings.

    ``setup`` is the Mount Type: indi_drivers.ALTAZ or EQUATORIAL. It is empty
    until the user answers for the selected mount, and PiFinder does not
    connect the mount before that. ``min_alt`` is the lowest altitude (degrees)
    of a goto or a manual move, or MIN_ALT_OFF. PiFinder checks it in addition
    to the limits of the mount. With ``limit_override``, PiFinder also writes
    it to the limit of the mount (mountcontrol_indi). ``max_alt`` is the
    highest altitude, or MAX_ALT_OFF: there the mount also stops when it tracks
    an object that rises. PiFinder does not write it to the mount. With
    ``recenter``, PiFinder keeps a goto target centred: a target that drifts
    off centre gets a refine round. ``tracking`` off stops the tracking of the
    mount: the mount stands still after a connect, an unpark and a goto.
    ``sync`` off: PiFinder never syncs the mount. It keeps a pointing offset
    from the plate solves and adds it to each goto, so a pointing model in the
    mount (for example TPoint) does not change. ``pointing_model`` is
    MODEL_OFF, MODEL_PIFINDER or MODEL_MOUNT. With MOUNT, PiFinder builds the
    model inside the mount, and then does not sync it. With PIFINDER, PiFinder
    corrects each goto for the tilt and the cone error of the mount. It then
    syncs only an alt-az mount, one time, when its zero points are far off.
    """

    enabled: bool = False
    model: str = ""
    connection: str = "usb"
    port: str = AUTO_PORT
    baud: int = 9600
    address: str = ""
    min_alt: int = 0
    max_alt: int = MAX_ALT_OFF
    limit_override: bool = False
    recenter: bool = False
    tracking: bool = True
    sync: bool = True
    pointing_model: str = MODEL_OFF
    setup: str = ""

    @classmethod
    def from_config(cls, cfg) -> "MountSettings":
        default = cls()
        answered = cfg.get_option(TYPE_ANSWERED_OPTION, False)
        mount_type = cfg.get_option(TYPE_OPTION, "")
        return cls(
            setup=SETUP_OF_TYPE.get(mount_type, "") if answered else "",
            **{
                field: cfg.get_option(option, getattr(default, field))
                for field, option in OPTIONS.items()
            },
        )

    @property
    def type_missing(self) -> bool:
        """True when the mount waits for the answer to the Mount Type."""
        return bool(self.enabled and self.model and not self.setup)

    @property
    def sync_used(self) -> bool:
        """False with a point model: a sync changes the zero points of the
        mount, so PiFinder does not sync it to the solves then, for each
        value of ``sync``."""
        return self.pointing_model == MODEL_OFF

    @property
    def usb_port(self) -> Optional[str]:
        """The serial port with a real USB mount connection, else None."""
        if (
            self.connection != "usb"
            or not self.model
            or self.model == indi_drivers.SIMULATOR
        ):
            return None
        return self.port

    def only_live_fields_differ(self, other: "MountSettings") -> bool:
        """True when the two settings differ only in LIVE_FIELDS."""
        keep = {field: getattr(self, field) for field in LIVE_FIELDS}
        return self != other and replace(other, **keep) == self

    def as_dict(self) -> dict:
        return asdict(self)

    def options(self) -> dict:
        """The config options. Without an answer, the Mount Type stays as it
        is: Push-To uses it too."""
        values = asdict(self)
        options = {option: values[field] for field, option in OPTIONS.items()}
        options[TYPE_ANSWERED_OPTION] = bool(self.setup)
        for mount_type, setup in SETUP_OF_TYPE.items():
            if setup == self.setup:
                options[TYPE_OPTION] = mount_type
        return options


@dataclass(frozen=True)
class Preset:
    """A named mount setup. A preset does not turn mount control on or off."""

    name: str
    model: str
    connection: str
    port: str = AUTO_PORT
    baud: int = 9600
    address: str = ""
    builtin: bool = False
    setup: str = ""

    def apply(self, settings: MountSettings) -> MountSettings:
        """A preset without a setup keeps the answer of the user for the same
        mount. For another mount, the user must answer again."""
        same_mount = self.model == settings.model
        return replace(
            settings,
            model=self.model,
            setup=self.setup or (settings.setup if same_mount else ""),
            connection=self.connection,
            port=self.port,
            baud=self.baud,
            address=self.address,
        )


# Defaults of common mounts. A user preset with the same name overrides one.
BUILTIN_PRESETS = (
    Preset(
        "OnStep WiFi", "LX200 OnStep", "wifi", address="192.168.0.1:9999", builtin=True
    ),
    Preset("OnStep USB", "LX200 OnStep", "usb", port=AUTO_PORT, builtin=True),
    Preset(
        "AZ-GTi WiFi",
        "AZ-GTi Alt-Az WiFi",
        "wifi",
        address="192.168.4.1:11880",
        builtin=True,
    ),
    Preset(
        "Nexus DSC WiFi",
        indi_drivers.NEXUS,
        "wifi",
        address=indi_drivers.NEXUS_ADDRESS,
        builtin=True,
    ),
    Preset(
        "Simulator",
        indi_drivers.SIMULATOR,
        "usb",
        builtin=True,
        setup=indi_drivers.EQUATORIAL,
    ),
)


def presets(cfg) -> list[Preset]:
    """The built-in presets with the user presets over them, by name."""
    merged = {p.name.lower(): p for p in BUILTIN_PRESETS}
    for raw in cfg.get_option(PRESETS_OPTION, []) or []:
        try:
            preset = Preset(**{**raw, "builtin": False})
        except TypeError:
            continue
        merged[preset.name.lower()] = preset
    return list(merged.values())


def find_preset(cfg, name: str) -> Optional[Preset]:
    for preset in presets(cfg):
        if preset.name.lower() == name.strip().lower():
            return preset
    return None


def save_preset(cfg, name: str, settings: MountSettings) -> Preset:
    """Store settings as a user preset. Same name: replace it."""
    name = name.strip()
    if not name or len(name) > 40:
        raise ValueError(_("Preset name must have 1 to 40 characters"))
    preset = Preset(
        name,
        settings.model,
        settings.connection,
        settings.port,
        settings.baud,
        settings.address,
        setup=settings.setup,
    )
    user = [
        raw
        for raw in cfg.get_option(PRESETS_OPTION, []) or []
        if str(raw.get("name", "")).lower() != name.lower()
    ]
    record = asdict(preset)
    del record["builtin"]
    cfg.set_option(PRESETS_OPTION, user + [record])
    return preset


def delete_preset(cfg, name: str) -> None:
    """Delete a user preset. A built-in preset with that name shows again."""
    user = cfg.get_option(PRESETS_OPTION, []) or []
    cfg.set_option(
        PRESETS_OPTION,
        [raw for raw in user if str(raw.get("name", "")).lower() != name.lower()],
    )


# NetworkManager runs dnsmasq for the PiFinder access point ("shared" mode).
LEASE_GLOB = "/var/lib/NetworkManager/dnsmasq-*.leases"

PORT_RE = re.compile(r"^/dev/(tty(USB|ACM)[0-9]+|serial/by-(id|path)/[\w:.+@-]+)$")
_HOST_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,252})$")


@dataclass(frozen=True)
class WifiClient:
    hostname: str
    ip: str


def wifi_clients(lease_glob: str = LEASE_GLOB) -> list[WifiClient]:
    """Devices with a DHCP lease from the PiFinder access point, for
    example a mount controller in station mode. Empty if there are none or
    the lease files cannot be read."""
    clients = []
    for path in sorted(glob.glob(lease_glob)):
        try:
            with open(path) as f:
                lines = f.readlines()
        except OSError:
            continue
        for line in lines:
            # expiry mac ip hostname client-id
            fields = line.split()
            if len(fields) >= 4:
                hostname = "" if fields[3] == "*" else fields[3]
                clients.append(WifiClient(hostname=hostname, ip=fields[2]))
    return clients


def usb_port_choices(by_id_dir: str = BY_ID_DIR) -> list[str]:
    """Auto, the usual USB ports, and the by-id link of each plugged-in
    device."""
    names = sorted(Path(path).name for path in glob.glob(f"{by_id_dir}/*"))
    links = [f"{BY_ID_DIR}/{name}" for name in names]
    return [AUTO_PORT, *USB_PORTS] + [link for link in links if PORT_RE.match(link)]


def port_links(directory: str) -> list[str]:
    """The links in a /dev/serial directory with a permitted port name."""
    return [
        link
        for link in sorted(glob.glob(f"{directory}/*"))
        if PORT_RE.match(f"{BY_ID_DIR}/{Path(link).name}")
    ]


def unlinked_devices(
    by_id_dir: str = BY_ID_DIR, dev_globs: tuple[str, ...] = DEV_GLOBS
) -> list[str]:
    """The ttyUSB and ttyACM devices with no by-id link. When two devices
    have the same by-id name, only one of them has the link."""
    linked = {os.path.realpath(link) for link in glob.glob(f"{by_id_dir}/*")}
    devices = sorted(path for pattern in dev_globs for path in glob.glob(pattern))
    return [path for path in devices if os.path.realpath(path) not in linked]


def _is_gps(name: str) -> bool:
    return any(word in name.lower() for word in GPS_WORDS)


def auto_port_candidates(
    by_id_dir: str = BY_ID_DIR, dev_globs: tuple[str, ...] = DEV_GLOBS
) -> list[str]:
    """The USB serial devices that can be the mount, for the port "auto".

    These are the by-id links without the GPS receivers (GPS_WORDS), and
    the ttyUSB and ttyACM devices that have neither such a link nor a GPS
    link.
    """
    links = [link for link in port_links(by_id_dir) if not _is_gps(Path(link).name)]
    gps = [link for link in glob.glob(f"{by_id_dir}/*") if _is_gps(Path(link).name)]
    named = {os.path.realpath(link) for link in links + gps}
    devices = sorted(path for pattern in dev_globs for path in glob.glob(pattern))
    return links + [path for path in devices if os.path.realpath(path) not in named]


def check_address(address: str) -> str:
    """Return the normalised "host:port" (either part may be empty), or
    raise ValueError."""
    address = address.strip()
    if not address:
        return ""
    host, sep, port = address.rpartition(":")
    if not sep:
        host, port = address, ""
    if host and not _HOST_RE.match(host):
        raise ValueError(_("Address must be a host name or an IP address"))
    if port and not (port.isdigit() and 0 < int(port) < 65536):
        raise ValueError(_("Port must be a number from 1 to 65535"))
    return f"{host}:{port}" if port else host


def altitude_limits_fault(min_alt: int, max_alt: int) -> str:
    """Why the mount cannot use the two altitude limits together, or ""."""
    if min_alt < max_alt:
        return ""
    return _("Min altitude must be below max altitude")


def _altitude_from_form(form: Mapping[str, str], field: str, off: int) -> int:
    """An altitude limit from the Mount form. An empty field is ``off``.
    Raises ValueError with a message for the user."""
    text = form.get(field)
    if text is None:
        return getattr(MountSettings, field)
    text = text.strip()
    if not text:
        return off
    lowest, highest = ALT_RANGE
    if not (text.isdecimal() and lowest <= int(text) <= highest):
        raise ValueError(
            _("An altitude limit is a whole number from {low} to {high}").format(
                low=lowest, high=highest
            )
        )
    return int(text)


def settings_from_form(form: Mapping[str, str]) -> MountSettings:
    """The settings from the Mount form. Raises ValueError with a message
    for the user."""
    connection = form.get("connection", "usb")
    if connection not in CONNECTIONS:
        raise ValueError(_("Unknown connection"))
    model = form.get("model", "")
    if model and indi_drivers.find_model(model) is None:
        raise ValueError(_("Unknown mount model"))
    setup = form.get("setup", "")
    if setup not in indi_drivers.SETUPS:
        if setup or form.get("enabled") == "on":
            raise ValueError(_("Select the Mount Type: Alt/Az or Equatorial"))
    port = form.get("port", "").strip() or AUTO_PORT
    if port != AUTO_PORT and not PORT_RE.match(port):
        raise ValueError(
            _("Port must be a USB serial device, for example /dev/ttyUSB0")
        )
    try:
        baud = int(form.get("baud", "9600"))
    except ValueError:
        baud = 0
    if baud not in BAUD_RATES:
        raise ValueError(_("Unknown baud rate"))
    min_alt = _altitude_from_form(form, "min_alt", MIN_ALT_OFF)
    max_alt = _altitude_from_form(form, "max_alt", MAX_ALT_OFF)
    if fault := altitude_limits_fault(min_alt, max_alt):
        raise ValueError(fault)
    model_choice = form.get("pointing_model", MODEL_OFF)
    if model_choice not in MODEL_CHOICES:
        raise ValueError(_("Unknown pointing model"))
    return MountSettings(
        enabled=form.get("enabled") == "on",
        model=model,
        connection=connection,
        port=port,
        baud=baud,
        address=check_address(form.get("address", "")),
        min_alt=min_alt,
        max_alt=max_alt,
        limit_override=form.get("limit_override") == "on",
        recenter=form.get("recenter") == "on",
        tracking=form.get("tracking") == "on",
        sync=form.get("sync") == "on",
        pointing_model=model_choice,
        setup=setup,
    )
