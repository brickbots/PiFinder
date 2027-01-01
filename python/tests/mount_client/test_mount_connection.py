"""USB and WiFi mount connections: the driver properties that PiFinder sets,
the settings and presets, and the Mount web form."""

import datetime
import json
import time
from dataclasses import replace
from pathlib import Path
from queue import Queue
from unittest.mock import Mock

import jinja2
import pytest

from PiFinder.mount_client.known_port import KnownPort
from PiFinder.mount_client import indi_drivers

from PiFinder.mount_client import settings as mount_settings

from PiFinder.mount_client import control_indi as mountcontrol_indi
from PiFinder.mount_client.rate_signs import RateSigns, RateSignStore
from PiFinder.mount_client.settings import MountSettings, Preset
from PiFinder.mount_client.indi_client import IndiProperty
from PiFinder.mount_client.control_indi import (
    SLEW_START_GRACE_S,
    STILL_END_S,
    MountControlIndi,
    split_address,
)
from PiFinder.mount_client.control import MAX_MOTION_S, MountControlPhases
from PiFinder.state import SharedStateObj

pytestmark = pytest.mark.unit

VIEWS = Path(__file__).parents[2] / "views"


class FakeClient:
    """The part of IndiClient that _configure_connection uses."""

    def __init__(self, props: dict[str, dict]):
        self.props = {
            name: IndiProperty("Mount", name, "switch", elements=dict(elements))
            for name, elements in props.items()
        }
        self.sent: list[tuple] = []
        self.driver_messages: list[str] = []

    def get_property(self, device, name):
        return self.props.get(name)

    def messages(self, device=""):
        return list(self.driver_messages)

    def get_value(self, device, name, element):
        prop = self.props.get(name)
        return None if prop is None else prop.elements.get(element)

    def wait_for(self, predicate, timeout):
        return predicate()

    def set_switch(self, device, name, element, on=True):
        self.sent.append(("switch", name, element))
        return True

    def set_text(self, device, name, values):
        self.sent.append(("text", name, values))
        return True


def _mount(client, connection, address="", port="/dev/ttyACM0", baud=115200):
    shared_state = Mock(spec=SharedStateObj)
    # No location and no time yet.
    shared_state.location.return_value = None
    shared_state.datetime.return_value = None
    mount = MountControlIndi(
        Queue(),
        Queue(),
        shared_state,
        None,
        MountSettings(
            True, "SAL-33", connection, port, baud, address, setup="equatorial"
        ),
    )
    mount.client = client
    mount.device = "Mount"
    mount.port_wait_s = 0.0
    return mount


TCP_DRIVER = {
    "CONNECTION_MODE": {"CONNECTION_SERIAL": True, "CONNECTION_TCP": False},
    "DEVICE_PORT": {"PORT": "/dev/ttyUSB0"},
    "DEVICE_BAUD_RATE": {"9600": True, "115200": False},
    "DEVICE_ADDRESS": {"ADDRESS": "", "PORT": ""},
}


# A port setting that names one device: the connect does not search.
DEVICE_LINK = "/dev/serial/by-id/usb-A"


def test_usb_sets_serial_mode_port_and_baud():
    client = FakeClient(TCP_DRIVER)
    assert _mount(client, "usb", port=DEVICE_LINK)._configure_connection()
    assert client.sent == [
        ("switch", "CONNECTION_MODE", "CONNECTION_SERIAL"),
        ("text", "DEVICE_PORT", {"PORT": DEVICE_LINK}),
        ("switch", "DEVICE_BAUD_RATE", "115200"),
    ]


def test_usb_waits_for_the_port_settings_of_a_new_driver(monkeypatch):
    """A new driver defines DEVICE_PORT and DEVICE_BAUD_RATE a moment after
    CONNECTION_MODE: the connect waits for them and sets both."""
    client = FakeClient(
        {"CONNECTION_MODE": {"CONNECTION_SERIAL": True, "CONNECTION_TCP": False}}
    )
    later = FakeClient(
        {
            "DEVICE_PORT": {"PORT": "/dev/ttyUSB1"},
            "DEVICE_BAUD_RATE": {"9600": True, "115200": False},
        }
    ).props
    waits = []

    def wait_for(predicate, _timeout):
        waits.append(1)
        if len(waits) == 3:
            client.props.update(later)
        return predicate()

    client.wait_for = wait_for
    monkeypatch.setattr(mountcontrol_indi, "WAIT_SLICE_S", 0.01)
    assert _mount(client, "usb", port=DEVICE_LINK)._configure_connection()
    assert client.sent == [
        ("switch", "CONNECTION_MODE", "CONNECTION_SERIAL"),
        ("text", "DEVICE_PORT", {"PORT": DEVICE_LINK}),
        ("switch", "DEVICE_BAUD_RATE", "115200"),
    ]


def test_wifi_sets_tcp_mode_and_address():
    client = FakeClient(TCP_DRIVER)
    assert _mount(client, "wifi", "192.168.0.1:9999")._configure_connection()
    assert client.sent == [
        ("switch", "CONNECTION_MODE", "CONNECTION_TCP"),
        ("text", "DEVICE_ADDRESS", {"ADDRESS": "192.168.0.1", "PORT": "9999"}),
    ]


def test_wifi_empty_address_keeps_driver_default():
    client = FakeClient(TCP_DRIVER)
    assert _mount(client, "wifi", "")._configure_connection()
    assert client.sent == [("switch", "CONNECTION_MODE", "CONNECTION_TCP")]


def test_wifi_host_only_keeps_driver_port():
    client = FakeClient(TCP_DRIVER)
    assert _mount(client, "wifi", "10.42.0.23")._configure_connection()
    assert client.sent[-1] == ("text", "DEVICE_ADDRESS", {"ADDRESS": "10.42.0.23"})


def test_wifi_fails_for_driver_without_network():
    client = FakeClient({"DEVICE_PORT": {"PORT": "/dev/ttyUSB0"}})
    mount = _mount(client, "wifi", "192.168.0.1:9999")
    assert not mount._configure_connection()
    assert mount.console_queue.get_nowait()[0] == "WARNING"
    assert client.sent == []


@pytest.mark.parametrize(
    "address, expected",
    [
        ("192.168.0.1:9999", ("192.168.0.1", "9999")),
        ("onstep.local", ("onstep.local", "")),
        (":11880", ("", "11880")),
        ("", ("", "")),
    ],
)
def test_split_address(address, expected):
    assert split_address(address) == expected


# The Mount web form


@pytest.fixture
def drivers(tmp_path, monkeypatch):
    (tmp_path / "drivers.xml").write_text(
        '<driversList><devGroup group="Telescopes">'
        '<device label="SAL-33" manufacturer="MLAstro">'
        '<driver name="LX200 OnStep">indi_lx200_OnStep</driver></device>'
        "</devGroup></driversList>"
    )
    monkeypatch.setenv("INDI_DATA_DIR", str(tmp_path))


def _form(**values):
    form = {
        "enabled": "on",
        "model": "SAL-33",
        "setup": "equatorial",
        "connection": "wifi",
        "port": "/dev/ttyUSB0",
        "baud": "9600",
        "address": " 192.168.0.1:9999 ",
        "tracking": "on",
        "sync": "on",
    }
    form.update(values)
    return {k: v for k, v in form.items() if v is not None}


def test_form_to_settings(drivers):
    assert mount_settings.settings_from_form(_form()) == MountSettings(
        enabled=True,
        model="SAL-33",
        connection="wifi",
        port="/dev/ttyUSB0",
        baud=9600,
        address="192.168.0.1:9999",
        setup="equatorial",
    )
    off = mount_settings.settings_from_form(_form(enabled=None, model=""))
    assert off.enabled is False
    assert off.model == ""
    by_id = "/dev/serial/by-id/usb-Silicon_Labs_CP2102_0001-if00-port0"
    assert mount_settings.settings_from_form(_form(port=by_id)).port == by_id


@pytest.mark.parametrize(
    "values",
    [
        {"connection": "bluetooth"},
        {"model": "No Such Mount"},
        {"setup": None},
        {"setup": "sideways"},
        {"port": "/etc/passwd"},
        {"port": "/dev/ttyUSB0; reboot"},
        {"baud": "1234"},
        {"baud": "fast"},
        {"address": "bad host:9999"},
        {"address": "192.168.0.1:70000"},
        {"address": "192.168.0.1:port"},
    ],
)
def test_form_errors(drivers, values):
    with pytest.raises(ValueError):
        mount_settings.settings_from_form(_form(**values))


def test_wifi_clients_from_leases(tmp_path):
    (tmp_path / "dnsmasq-wlan0.leases").write_text(
        "1794400000 aa:bb:cc:dd:ee:ff 10.42.0.23 OnStep-SWS 01:aa:bb\n"
        "1794400000 11:22:33:44:55:66 10.42.0.24 * *\n"
        "garbage\n"
    )
    clients = mount_settings.wifi_clients(str(tmp_path / "dnsmasq-*.leases"))
    assert clients == [
        mount_settings.WifiClient("OnStep-SWS", "10.42.0.23"),
        mount_settings.WifiClient("", "10.42.0.24"),
    ]
    assert mount_settings.wifi_clients(str(tmp_path / "none-*.leases")) == []


def test_mount_template_renders():
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(VIEWS)))
    env.globals["_"] = lambda s: s
    html = env.get_template("mount.html").render(
        title="Mount",
        values={
            "enabled": True,
            "model": "SAL-33",
            "connection": "wifi",
            "port": "/dev/ttyACM0",
            "baud": 115200,
            "address": "10.42.0.23:9999",
        },
        manufacturers={"MLAstro": ["SAL-33"], "OnStep": ["LX200 OnStep"]},
        usb_ports=mount_settings.USB_PORTS,
        baud_rates=mount_settings.BAUD_RATES,
        alt_range=mount_settings.ALT_RANGE,
        presets=mount_settings.presets(FakeConfig()),
        clients=[mount_settings.WifiClient("OnStep-SWS", "10.42.0.23")],
        error_message=None,
        status_message="Settings applied",
    )
    assert '<option value="SAL-33" selected>' in html
    assert 'value="wifi" id="connection_wifi" checked' in html
    assert '<option value="115200" selected>' in html
    assert "OnStep-SWS (10.42.0.23)" in html
    assert "/mount/update" in html
    assert "Settings applied" in html
    assert "OnStep WiFi" in html and "(built-in)" in html


class FakeConfig:
    """The get_option/set_option part of Config, in memory."""

    def __init__(self, options=None):
        self.options = dict(options or {})

    def get_option(self, option, default=None):
        return self.options.get(option, default)

    def set_option(self, option, value):
        self.options[option] = value


def test_settings_round_trip_through_config():
    cfg = FakeConfig()
    settings = MountSettings(True, "SAL-33", "wifi", "/dev/ttyACM0", 115200, "x:1")
    for option, value in settings.options().items():
        cfg.set_option(option, value)
    assert MountSettings.from_config(cfg) == settings
    assert MountSettings.from_config(FakeConfig()) == MountSettings()


def test_builtin_presets_use_installed_models():
    # Each built-in preset names a model label that INDI ships.
    labels = {
        "LX200 OnStep",
        "AZ-GTi Alt-Az WiFi",
        indi_drivers.NEXUS,
        indi_drivers.SIMULATOR,
    }
    assert {p.model for p in mount_settings.BUILTIN_PRESETS} <= labels


def test_user_preset_overrides_builtin_and_delete_restores_it():
    cfg = FakeConfig()
    builtin = mount_settings.find_preset(cfg, "OnStep WiFi")
    assert builtin.builtin and builtin.address == "192.168.0.1:9999"

    mine = MountSettings(True, "SAL-33", "wifi", address="10.42.0.23:9998")
    mount_settings.save_preset(cfg, "onstep wifi", mine)
    override = mount_settings.find_preset(cfg, "OnStep WiFi")
    assert not override.builtin
    assert (override.model, override.address) == ("SAL-33", "10.42.0.23:9998")
    names = [p.name.lower() for p in mount_settings.presets(cfg)]
    assert names.count("onstep wifi") == 1

    # Saving again under the same name replaces it.
    mount_settings.save_preset(cfg, "OnStep WiFi", mine)
    assert len(cfg.options[mount_settings.PRESETS_OPTION]) == 1

    mount_settings.delete_preset(cfg, "ONSTEP WIFI")
    assert mount_settings.find_preset(cfg, "OnStep WiFi").builtin


def test_preset_apply_keeps_enabled():
    preset = Preset("Mine", "SAL-33", "wifi", address="10.42.0.23")
    off = preset.apply(MountSettings(enabled=False))
    assert off.enabled is False
    assert (off.model, off.connection, off.address) == ("SAL-33", "wifi", "10.42.0.23")


@pytest.mark.parametrize("name", ["", "   ", "x" * 41])
def test_preset_name_checked(name):
    with pytest.raises(ValueError):
        mount_settings.save_preset(FakeConfig(), name, MountSettings())


def test_bad_user_preset_in_config_is_skipped():
    cfg = FakeConfig({mount_settings.PRESETS_OPTION: [{"name": "x", "bogus": 1}]})
    assert len(mount_settings.presets(cfg)) == len(mount_settings.BUILTIN_PRESETS)


def test_reload_config_command_reloads_settings():
    settings = [MountSettings(enabled=False)]
    mount = MountControlIndi(
        Queue(),
        Queue(),
        Mock(spec=SharedStateObj),
        None,
        settings[0],
        load_settings=lambda: settings[0],
    )
    assert mount.state.name == "MOUNT_UNKNOWN"
    settings[0] = MountSettings(enabled=True, model="SAL-33")
    for _step in mount._process_command({"type": "reload_config"}):
        pass
    assert mount.settings.model == "SAL-33"
    assert mount.state.name == "MOUNT_INIT_TELESCOPE"
    assert mount.console_queue.get_nowait()[0] == "MOUNT"


def test_max_wait_setting_from_config():
    option = mount_settings.MAX_WAIT_OPTION
    default_config = json.loads(
        (Path(__file__).parents[3] / "default_config.json").read_text()
    )
    assert default_config[option] == mount_settings.MAX_WAIT_DEFAULT_MIN == 30
    assert mount_settings.max_wait_min(FakeConfig()) == 30.0
    assert mount_settings.max_wait_min(FakeConfig({option: 120})) == 120.0
    for bad in (0, -5, "1 h", None, True):
        assert mount_settings.max_wait_min(FakeConfig({option: bad})) == 30.0


def test_reload_config_reads_the_max_wait_without_a_new_connection():
    settings = MountSettings(enabled=False)
    waits = [30.0]
    mount = MountControlIndi(
        Queue(),
        Queue(),
        Mock(spec=SharedStateObj),
        None,
        settings,
        load_settings=lambda: settings,
        load_max_wait=lambda: waits[0],
    )
    assert mount.max_wait_min == 30.0
    client = mount.client
    waits[0] = 120.0
    for _step in mount._process_command({"type": "reload_config"}):
        pass
    assert mount.max_wait_min == 120.0
    assert mount.client is client
    assert mount.state.name == "MOUNT_UNKNOWN"


def _slewing_mount(target):
    mount = _mount(FakeClient({}), "usb")
    mount._slewing = True
    mount._slew_busy_seen = True
    mount._slew_start = time.monotonic()
    mount._slew_target = target
    return mount


def test_slew_end_at_target_is_target_reached():
    mount = _slewing_mount((84.0, 22.0))
    before = time.monotonic()
    mount._mount_current_position(84.001, 22.0, "Ok")
    assert mount.target_reached
    assert mount.console_queue.empty()
    # The position keeps the time of its report.
    assert mount.current_time >= before


def test_slew_end_far_from_target_is_interrupted():
    """The driver ended the slew elsewhere: no target reached, so REFINE
    does not sync to a wrong place."""
    mount = _slewing_mount((84.0, 22.0))
    mount.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE
    mount._mount_current_position(325.8, 22.0, "Ok")
    assert not mount.target_reached
    # The reader thread only stores the failure: the goto stays active and
    # the mount loop sets the phase.
    assert mount.state == MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE
    assert mount.is_mount_moving()
    assert mount.console_queue.empty()
    mount.check_slew_end()
    assert not mount.is_mount_moving()
    assert mount.state == MountControlPhases.MOUNT_STOPPED
    assert mount.console_queue.get_nowait() == ["WARNING", "Goto interrupted"]
    # The failure is used once.
    mount.state = MountControlPhases.MOUNT_TRACKING
    mount.check_slew_end()
    assert mount.state == MountControlPhases.MOUNT_TRACKING
    assert mount.console_queue.empty()


def _busy_at(mount, ra, dec, seconds_ago):
    """The driver reports Busy at this position, and then sends no report."""
    mount.device = "Mount"
    mount.client.props["EQUATORIAL_EOD_COORD"] = IndiProperty(
        "Mount", "EQUATORIAL_EOD_COORD", "number", state="Busy"
    )
    mount._mount_current_position(ra, dec, "Busy")
    mount._slew_moved = (mount._slew_moved[0], time.monotonic() - seconds_ago)


def test_a_mount_that_stands_still_near_its_target_ends_the_slew():
    """LX200 Basic reports Busy until the mount is within 3 arcmin of the
    target. The mount stopped 3.6 arcmin away."""
    mount = _slewing_mount((84.0, 22.0))
    _busy_at(mount, 84.0, 22.06, STILL_END_S - 1.0)
    mount.check_slew_end()
    assert not mount.target_reached
    _busy_at(mount, 84.0, 22.06, STILL_END_S + 1.0)
    mount.check_slew_end()
    assert mount.target_reached
    # The Busy that stays does not count, until a park starts.
    assert not mount.is_mount_moving()
    mount.park_mount()
    assert mount.is_mount_moving()


def test_the_abort_of_a_stale_slew_does_not_end_the_next_goto():
    """The driver still slews for the old goto. It aborts that slew before
    the new one, and reports Idle at the old position."""
    mount = _slewing_mount((84.0, 22.0))
    _busy_at(mount, 84.0, 22.06, STILL_END_S + 1.0)
    mount.check_slew_end()
    mount.target_reached = False
    # The reply to the sync, then the old Busy again.
    mount._mount_current_position(82.0, 21.0, "Ok")
    mount._mount_current_position(82.0, 21.0, "Busy")
    assert not mount.is_mount_moving()
    mount.client.set_number = lambda *_args: True
    assert mount._goto(84.0, 22.0)
    for state in ("Busy", "Idle", "Busy"):
        mount._mount_current_position(82.0, 21.0, state)
    mount.check_slew_end()
    assert mount.is_mount_moving()
    # A short goto ends before the start wait is over, and the driver sends
    # no other report.
    mount._mount_current_position(84.0, 22.0, "Ok")
    mount.check_slew_end()
    assert not mount.target_reached
    mount._slew_start -= SLEW_START_GRACE_S
    mount.check_slew_end()
    assert mount.target_reached


def test_a_mount_that_stands_still_far_from_its_target_still_slews():
    mount = _slewing_mount((84.0, 22.0))
    _busy_at(mount, 90.0, 22.0, STILL_END_S + 1.0)
    mount.check_slew_end()
    assert not mount.target_reached
    assert mount.is_mount_moving()


def test_only_a_real_movement_starts_the_standstill_time_again():
    mount = _slewing_mount((84.0, 22.0))
    _busy_at(mount, 84.0, 22.5, STILL_END_S + 1.0)
    moved = mount._slew_moved
    mount._mount_current_position(84.0, 22.5 - 0.036, "Busy")
    assert mount._slew_moved == moved
    mount._mount_current_position(84.0, 22.4, "Busy")
    mount.check_slew_end()
    assert not mount.target_reached


def test_a_stop_drops_the_failure_of_its_goto():
    """A stop that comes between the failure and the next pass of the
    mount loop ends the goto: no warning follows the stop."""
    mount = _slewing_mount((84.0, 22.0))
    mount.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE
    mount._mount_current_position(325.8, 22.0, "Ok")
    # The state after stop_mount().
    mount._slewing = False
    mount.state = MountControlPhases.MOUNT_STOPPED
    mount.check_slew_end()
    assert mount.console_queue.empty()


def test_an_alert_right_after_the_goto_ends_it():
    """The driver refuses the goto with an Alert and no Busy state. The
    wait for the start of the slew does not hide it."""
    mount = _mount(FakeClient({}), "usb")
    mount.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE
    mount._slewing = True
    mount._slew_busy_seen = False
    mount._slew_start = time.monotonic()
    mount._slew_target = (84.0, 22.0)
    # An Ok before the slew starts is not its end, for example a sync reply.
    mount._mount_current_position(10.0, 0.0, "Ok")
    assert mount._slewing
    mount._mount_current_position(10.0, 0.0, "Alert")
    mount.check_slew_end()
    assert not mount._slewing
    assert mount.state == MountControlPhases.MOUNT_STOPPED
    assert mount.console_queue.get_nowait() == ["WARNING", "Goto failed!"]


def test_a_refused_goto_shows_the_reason_of_the_driver(caplog):
    """OnStep refuses a target above its overhead limit: the driver sends
    the reason as a message, then the Alert."""
    client = FakeClient({})
    client.driver_messages = ["2026-12-21T20:00:00: an old message"]
    mount = _mount(client, "usb")
    mount.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE
    mount._slewing = True
    mount._slew_busy_seen = False
    mount._slew_start = time.monotonic()
    mount._slew_target = (84.0, 22.0)
    mount._slew_messages_before = client.messages()
    client.driver_messages.append(
        "2026-12-21T20:01:00: OnStep slew/syncError: Above Overhead limit"
    )
    mount._mount_current_position(10.0, 0.0, "Alert")
    mount.check_slew_end()
    assert mount.console_queue.get_nowait() == ["WARNING", "Target too high"]
    assert "Above Overhead limit" in caplog.text
    assert "an old message" not in caplog.text


@pytest.mark.parametrize(
    "message, warning",
    [
        ("OnStep slew/syncError: Above Overhead limit", "Target too high"),
        ("OnStep slew/syncError: Below the horizon limit", "Target too low"),
        ("Object below horizon.", "Target too low"),
        ("Object below the minimum elevation limit.", "Target too low"),
        (
            "OnStep slew/syncError: Outside limits: Max/Min Dec, Under Pole Limit",
            "Outside mount limits",
        ),
        ("OnStep slew/syncError: Mount is Parked", "Mount parked"),
        ("OnStep slew/syncError: Hardware Fault", None),
    ],
)
def test_goto_refusal(message, warning):
    assert mountcontrol_indi.goto_refusal(["Slewing to RA", message]) == warning


def test_the_upper_altitude_limit_comes_from_the_driver():
    client = FakeClient({"Slew elevation Limit": {"minAlt": 0.0, "maxAlt": 85.0}})
    assert _mount(client, "usb").upper_altitude_limit() == 85.0
    assert _mount(FakeClient({}), "usb").upper_altitude_limit() is None


@pytest.mark.parametrize(
    "max_alt, reported, expected",
    [
        (70, None, 70.0),
        (70, 85.0, 70.0),
        (80, 75.0, 75.0),
        (mount_settings.MAX_ALT_OFF, None, None),
        (mount_settings.MAX_ALT_OFF, 85.0, 85.0),
    ],
)
def test_the_lowest_upper_altitude_limit_counts(max_alt, reported, expected):
    numbers = {} if reported is None else {"Slew elevation Limit": {"maxAlt": reported}}
    mount = _mount(FakeClient(numbers), "usb")
    mount.settings = MountSettings(True, "SAL-33", "usb", max_alt=max_alt)
    assert mount.upper_altitude_limit() == expected
    # A follow, a move and the tracking use only the setting.
    off = max_alt == mount_settings.MAX_ALT_OFF
    assert mount.max_altitude() == (None if off else max_alt)


class SlewProbe(MountControlIndi):
    """Records the goto values at the moment _slewing becomes True: the
    reader thread can use them from then on."""

    at_start: tuple = ()

    @property
    def _slewing(self):
        return self.__dict__.get("slewing", False)

    @_slewing.setter
    def _slewing(self, value):
        if value:
            self.at_start = (self._slew_target, self._slew_busy_seen)
        self.__dict__["slewing"] = value


def test_the_goto_values_are_ready_when_the_slew_flag_goes_up():
    shared_state = Mock(spec=SharedStateObj)
    shared_state.location.return_value = None
    shared_state.datetime.return_value = None
    mount = SlewProbe(
        Queue(), Queue(), shared_state, None, MountSettings(True, "SAL-33", "usb")
    )
    mount.client = FakeClient({})
    mount.client.set_number = Mock(return_value=True)
    mount.device = "Mount"
    # The values of the goto before this one.
    mount._slew_target = (1.0, 2.0)
    mount._slew_busy_seen = True
    mount.current_time = 1000.0
    assert mount._goto(84.0, 22.0)
    assert mount.at_start == ((84.0, 22.0), False)
    # A goto is not a position report.
    assert mount.current_time == 1000.0


@pytest.mark.parametrize(
    "command",
    [
        {"type": "goto_target", "ra": 1.0, "dec": 2.0},
        {"type": "sync", "ra": 1.0, "dec": 2.0},
    ],
)
def test_a_command_for_a_mount_without_connection_fails_at_once(command):
    mount = _mount(MotionClient(MOTION_DRIVER), "usb")
    mount.mount_connected = Mock(return_value=False)
    mount.move_mount_to_target = Mock(return_value=False)
    mount.sync_mount = Mock(return_value=False)
    mount.state = MountControlPhases.MOUNT_TRACKING
    steps = sum(1 for _step in mount._process_command(command, 3, 5.0))
    # No retries and no wait between them.
    assert steps == 0
    mount.move_mount_to_target.assert_not_called()
    mount.sync_mount.assert_not_called()
    assert ["WARNING", "Mount not connected"] in list(mount.console_queue.queue)


def test_location_waits_while_the_mount_slews():
    mount = _mount(FakeClient({}), "usb")
    mount.sync_mount_location_and_time = Mock()
    mount._slewing = True
    mount._slew_start = time.monotonic()
    mount.periodic_mount_task()
    mount.sync_mount_location_and_time.assert_not_called()
    mount._slewing = False
    mount.current_time = 0.0
    mount.periodic_mount_task()
    mount.sync_mount_location_and_time.assert_called_once()


def test_no_new_site_during_a_follow():
    """A new location during a follow would move the reported RA under the
    pointing offset of the follow. It waits until the follow ends."""
    mount = _mount(FakeClient({}), "usb")
    mount.sync_mount_location_and_time = Mock()
    mount._follow = Mock()
    mount.update_site()
    mount.last_periodic_update = 0.0
    mount.periodic_mount_task()
    mount.sync_mount_location_and_time.assert_not_called()
    mount._follow = None
    mount.update_site()
    mount.sync_mount_location_and_time.assert_called_once()


def test_time_is_sent_again_when_the_pifinder_clock_changes():
    """A GPS fix corrects the clock of PiFinder: the mount gets the new
    time, and the base class hears of the frame change."""
    client = FakeClient({"TIME_UTC": {"UTC": "", "OFFSET": ""}})
    mount = _mount(client, "usb")
    offset = [0.0]
    mount.shared_state.datetime.side_effect = lambda: datetime.datetime.now(
        datetime.timezone.utc
    ) + datetime.timedelta(seconds=offset[0])
    mount.mount_site_changed = Mock()
    assert mount.sync_mount_location_and_time()
    assert not mount.sync_mount_location_and_time()
    assert len(client.sent) == 1
    offset[0] = 60.0
    assert mount.sync_mount_location_and_time()
    assert len(client.sent) == 2
    shift = mount.mount_site_changed.call_args.args[0]
    assert shift == pytest.approx(60.0 * 360.98564736629 / 86400.0, rel=0.01)


def test_a_jump_of_the_system_clock_is_not_a_new_site(monkeypatch):
    """The time of PiFinder stays correct, so the mount keeps its frame."""
    clock = {"time": 1.8e9, "monotonic": 1000.0}
    monkeypatch.setattr(time, "time", lambda: clock["time"])
    monkeypatch.setattr(time, "monotonic", lambda: clock["monotonic"])
    client = FakeClient({"TIME_UTC": {"UTC": "", "OFFSET": ""}})
    mount = _mount(client, "usb")
    gps = datetime.datetime(2026, 12, 25, tzinfo=datetime.timezone.utc)
    mount.shared_state.datetime.return_value = gps
    assert mount.sync_mount_location_and_time()
    mount.mount_site_changed = Mock()
    clock["time"] += 86400.0 + 1.0
    clock["monotonic"] += 1.0
    mount.shared_state.datetime.return_value = gps + datetime.timedelta(seconds=1)
    assert not mount.sync_mount_location_and_time()
    mount.mount_site_changed.assert_not_called()


MOTION_DRIVER = {
    "TELESCOPE_MOTION_NS": {"MOTION_NORTH": False, "MOTION_SOUTH": False},
    "TELESCOPE_MOTION_WE": {"MOTION_WEST": False, "MOTION_EAST": False},
    "TELESCOPE_SLEW_RATE": {"1x": True, "2x": False, "3x": False, "4x": False},
}


class MotionClient(FakeClient):
    def set_switch_off(self, device, name):
        self.sent.append(("off", name))
        return True


def test_continuous_move_uses_the_motion_switches():
    client = MotionClient(MOTION_DRIVER)
    mount = _mount(client, "usb")
    mount.available_slew_rates = list(MOTION_DRIVER["TELESCOPE_SLEW_RATE"])
    assert mount.start_motion(1.0, 0.0)
    assert ("switch", "TELESCOPE_MOTION_NS", "MOTION_NORTH") in client.sent
    assert ("switch", "TELESCOPE_SLEW_RATE", "3x") in client.sent
    assert not any(c[1] == "TELESCOPE_MOTION_WE" for c in client.sent)
    client.sent.clear()
    # A diagonal moves both axes.
    assert mount.start_motion(-0.7, -0.7)
    assert ("switch", "TELESCOPE_MOTION_NS", "MOTION_SOUTH") in client.sent
    assert ("switch", "TELESCOPE_MOTION_WE", "MOTION_WEST") in client.sent
    client.sent.clear()
    assert mount.stop_motion()
    assert client.sent == [
        ("off", "TELESCOPE_MOTION_NS"),
        ("off", "TELESCOPE_MOTION_WE"),
    ]


@pytest.mark.parametrize(
    "rate, element",
    [(None, "3x"), (0.0, "1x"), (1 / 3, "2x"), (2 / 3, "3x"), (1.0, "4x")],
)
def test_continuous_move_uses_the_client_slew_rate(rate, element):
    """A client rate selects over the driver rates. Without one (the
    PiFinder keys), the rate of the step: 1° selects 3x."""
    client = MotionClient(MOTION_DRIVER)
    mount = _mount(client, "usb")
    mount.available_slew_rates = list(MOTION_DRIVER["TELESCOPE_SLEW_RATE"])
    mount.step_size = 1.0
    assert mount.start_motion(1.0, 0.0, rate)
    assert ("switch", "TELESCOPE_SLEW_RATE", element) in client.sent


class PeriodClient(MotionClient):
    """A driver with a report period. It outlives PiFinder. With ``answers``
    False, it does not get what PiFinder sends."""

    def __init__(self, period):
        super().__init__({**MOTION_DRIVER, "POLLING_PERIOD": {"PERIOD_MS": period}})
        self.answers = True

    @property
    def period(self):
        return self.props["POLLING_PERIOD"].elements["PERIOD_MS"]

    def set_number(self, device, name, values):
        self.sent.append(("number", name, values))
        if self.answers:
            self.props[name].elements.update(values)
        return self.answers

    def is_connected(self):
        return True

    def disconnect(self):
        self.answers = False


FAST = mountcontrol_indi.FAST_PERIOD_MS


@pytest.fixture
def clock(monkeypatch):
    now = Mock(return_value=1000.0)
    monkeypatch.setattr(mountcontrol_indi, "time", Mock(wraps=time, monotonic=now))
    return now


def _near_limit(period=1000.0):
    """A mount with a held arrow near an altitude limit."""
    client = PeriodClient(period)
    mount = _mount(client, "usb")
    mount._motion_started = 1000.0
    mount._near_limit = True
    mount.check_report_period()
    return client, mount


@pytest.mark.parametrize("period", [1000.0, 4000.0])
def test_the_mount_reports_faster_only_near_an_altitude_limit(clock, period):
    client, mount = _near_limit(period)
    assert client.period == FAST
    mount._stop_motion()
    mount.check_altitude_ahead()
    mount.check_report_period()
    assert client.period == period
    sent = len(client.sent)
    mount.check_report_period()
    assert len(client.sent) == sent


def test_a_driver_that_reports_faster_keeps_its_period(clock):
    client, _mount_control = _near_limit(200.0)
    assert client.period == 200.0
    assert client.sent == []


def test_a_driver_without_a_report_period(clock):
    client = MotionClient(MOTION_DRIVER)
    mount = _mount(client, "usb")
    mount._near_limit = True
    mount.check_report_period()
    assert client.sent == []


def test_a_normal_report_period_that_the_driver_did_not_get_is_sent_again(clock):
    client, mount = _near_limit()
    mount._near_limit = False
    client.answers = False
    for clock.return_value in (1001.0, 1001.1, 1003.1):
        mount.check_report_period()
    assert client.period == FAST
    assert len(client.sent) == 3
    client.answers = True
    clock.return_value = 1006.0
    mount.check_report_period()
    assert client.period == 1000.0


@pytest.mark.parametrize("end", ["close", "disconnect_mount", "shutdown"])
@pytest.mark.parametrize("reported", [True, False])
def test_the_end_of_pifinder_sets_the_normal_report_period(clock, end, reported):
    """Also when the driver did not report the fast period yet."""
    client, mount = _near_limit()
    if not reported:
        client.props["POLLING_PERIOD"].elements["PERIOD_MS"] = 1000.0
    getattr(mount, end)()
    periods = [c[2]["PERIOD_MS"] for c in client.sent if c[1] == "POLLING_PERIOD"]
    assert periods == [FAST, 1000.0]


def test_a_new_start_after_a_crash_sets_the_normal_report_period(clock):
    client, _crashed = _near_limit()
    assert client.period == FAST
    mount = _mount(client, "usb")
    mount.check_report_period()
    assert client.period == 1000.0
    # The fast period is not taken for the normal one.
    mount._near_limit = True
    mount.check_report_period()
    mount._near_limit = False
    mount.check_report_period()
    assert client.period == 1000.0


def test_a_lost_connection_during_the_fast_reports(clock):
    client, mount = _near_limit(4000.0)
    mount._connection_lost = True
    mount.state = MountControlPhases.MOUNT_TRACKING
    mount.check_connection()
    # The driver kept the fast period, and PiFinder connects again.
    client.answers = True
    mount.device = "Mount"
    mount.check_altitude_ahead()
    mount.check_report_period()
    assert client.period == 4000.0


def _run(mount, command):
    for _step in mount._process_command(command, 1, 0.0):
        pass


def test_motion_commands_stop_and_time_out():
    mount = _mount(MotionClient(MOTION_DRIVER), "usb")
    mount.mount_connected = Mock(return_value=True)
    mount.start_motion = Mock(return_value=True)
    mount.stop_motion = Mock(return_value=True)
    _run(mount, {"type": "motion_start", "north": 1.0, "east": 0.0})
    assert mount.mount_status().text == "Moving"
    # Another command ends the move first.
    mount.move_mount_to_target = Mock(return_value=True)
    _run(mount, {"type": "goto_target", "ra": 1.0, "dec": 2.0})
    mount.stop_motion.assert_called_once()
    # A move whose release never comes stops after MAX_MOTION_S.
    _run(mount, {"type": "motion_start", "north": 0.0, "east": 1.0})
    mount.check_motion_timeout(time.monotonic() + MAX_MOTION_S + 1)
    assert mount.stop_motion.call_count == 2
    assert ["WARNING", "Move stopped"] in list(mount.console_queue.queue)


def test_mount_uses_the_rate_signs_of_its_pier_side():
    """The mount reads TELESCOPE_PIER_SIDE before it uses the rate signs.
    The drift compensation uses the same signs."""
    store = RateSignStore()
    store.save("SAL-33", "PIER_WEST", [-1.0, -1.0])
    mount = _mount(FakeClient({}), "usb")
    mount.rate_signs = RateSigns(store)
    mount.rate_signs.load("SAL-33")
    assert mount.pier_side() == ""
    mount._check_pier_side()
    assert (mount.rate_signs.ra.sign, mount.rate_signs.dec.sign) == (-1.0, 1.0)
    mount.client = FakeClient(
        {"TELESCOPE_PIER_SIDE": {"PIER_EAST": False, "PIER_WEST": True}}
    )
    assert mount.pier_side() == "PIER_WEST"
    mount._check_pier_side()
    assert mount.rate_signs.dec.sign == -1.0 and mount.rate_signs.dec.confirmed
    # East has no stored sign: the same sign, to learn.
    mount.client.props["TELESCOPE_PIER_SIDE"].elements.update(
        PIER_EAST=True, PIER_WEST=False
    )
    mount._check_pier_side()
    assert mount.rate_signs.dec.sign == -1.0 and not mount.rate_signs.dec.confirmed
    # The drift check turns the sign of the current side.
    mount._last_drift = (0.0, 0.0, 1e-4, 1e-6)
    mount._check_drift_directions(0.0, 0.0, 2e-4, 1e-6)
    assert mount.rate_signs.dec.sign == 1.0


def test_a_held_arrow_makes_one_step_on_an_alt_az_mount_without_a_location():
    """INDI moves an alt-az mount with the motion switches in altitude and
    azimuth. These directions need a location and a time."""
    mount_type = {"TELESCOPE_MOUNT_TYPE": {"ALTAZ": True, "EQ_GEM": False}}
    mount = _mount(MotionClient({**MOTION_DRIVER, **mount_type}), "wifi")
    mount.settings = replace(mount.settings, setup="altaz")
    mount.start_motion = Mock(return_value=True)
    mount.move_mount_offset = Mock(return_value=True)
    _run(mount, {"type": "motion_start", "north": 1.0, "east": 0.0})
    mount.start_motion.assert_not_called()
    mount.move_mount_offset.assert_called_once_with(1.0, 0.0, mount.step_size)
    assert mount._motion_started is None
    # The slew rate of a client sets the step: 1 arcminute to 5 degrees.
    mount.move_mount_offset.reset_mock()
    _run(mount, {"type": "motion_start", "north": 0.0, "east": 1.0, "rate": 0.0})
    mount.move_mount_offset.assert_called_once_with(0.0, 1.0, pytest.approx(1 / 60))
    mount.move_mount_offset.reset_mock()
    _run(mount, {"type": "motion_start", "north": 0.0, "east": 1.0, "rate": 1.0})
    mount.move_mount_offset.assert_called_once_with(0.0, 1.0, pytest.approx(5.0))


@pytest.mark.parametrize(
    "setup, reported, shown",
    [
        ("altaz", "EQ_GEM", "ALTAZ"),
        ("altaz", "ALTAZ", "ALTAZ"),
        ("equatorial", "ALTAZ", "EQ_GEM"),
        ("equatorial", "EQ_GEM", "EQ_GEM"),
        ("equatorial", "EQ_FORK", "EQ_FORK"),
        ("equatorial", None, "EQ_GEM"),
    ],
)
def test_the_setup_gives_the_mount_type(setup, reported, shown):
    """The driver only tells a fork from a German mount."""
    types = {name: name == reported for name in ("ALTAZ", "EQ_FORK", "EQ_GEM")}
    props = {**MOTION_DRIVER, "TELESCOPE_MOUNT_TYPE": types}
    if reported is None:
        del props["TELESCOPE_MOUNT_TYPE"]
    mount = _mount(MotionClient(props), "usb")
    mount.settings = replace(mount.settings, setup=setup)
    assert mount.is_altaz() is (setup == "altaz")
    assert mount.mount_type() == shown
    mount.device = None
    assert mount.mount_type() == ""


TRACK_DRIVER = {
    "TELESCOPE_ABORT_MOTION": {"ABORT": False},
    "TELESCOPE_TRACK_MODE": {"TRACK_SIDEREAL": False, "TRACK_CUSTOM": True},
}


def test_stop_and_manual_moves_end_the_custom_rates():
    client = MotionClient(TRACK_DRIVER)
    mount = _mount(client, "usb")
    mount._custom_tracking = True
    assert mount.stop_mount()
    assert ("switch", "TELESCOPE_TRACK_MODE", "TRACK_SIDEREAL") in client.sent
    client.sent.clear()
    assert mount.stop_mount()
    # Already sidereal: nothing more.
    assert ("switch", "TELESCOPE_TRACK_MODE", "TRACK_SIDEREAL") not in client.sent


def test_a_settings_change_stops_a_slew_first():
    mount = _mount(MotionClient(TRACK_DRIVER), "usb")
    mount._slewing = True
    mount._slew_start = time.monotonic()
    mount.stop_mount = Mock(return_value=True)
    mount.disconnect_mount = Mock(return_value=True)
    mount._load_settings = lambda: MountSettings(False, "SAL-33", "usb")
    indi_stop = indi_drivers.stop_driver
    indi_drivers.stop_driver = Mock()
    try:
        mount.reload_settings()
    finally:
        indi_drivers.stop_driver = indi_stop
    mount.stop_mount.assert_called_once()
    mount.disconnect_mount.assert_called_once()
    assert mount.state == MountControlPhases.MOUNT_UNKNOWN


def test_a_lost_connection_connects_again():
    mount = _mount(MotionClient({}), "usb")
    mount.client = Mock()
    mount.state = MountControlPhases.MOUNT_TRACKING
    mount._slewing = True
    mount._on_property("disconnected", "", None, None)
    mount.check_connection()
    assert mount.state == MountControlPhases.MOUNT_INIT_TELESCOPE
    assert mount.device is None
    assert not mount._slewing
    assert mount.console_queue.get_nowait() == ["WARNING", "Mount connection lost"]
    # Only once.
    mount.check_connection()
    assert mount.console_queue.empty()


def test_a_deleted_device_is_a_lost_connection():
    mount = _mount(MotionClient({}), "usb")
    mount.client = Mock()
    mount.state = MountControlPhases.MOUNT_STOPPED
    mount._on_property("del", "Other", None, None)
    mount.check_connection()
    assert mount.state == MountControlPhases.MOUNT_STOPPED
    mount._on_property("del", "Mount", None, None)
    mount.check_connection()
    assert mount.state == MountControlPhases.MOUNT_INIT_TELESCOPE


def test_a_driver_that_lost_the_mount_is_a_lost_connection():
    """A pulled cable or a mount without power: indiserver and the device
    stay, and the driver turns CONNECTION.CONNECT off."""
    client = MotionClient({"CONNECTION": {"CONNECT": True, "DISCONNECT": False}})
    client.is_connected = Mock(return_value=True)
    client.disconnect = Mock()
    mount = _mount(client, "usb")
    mount.state = MountControlPhases.MOUNT_TRACKING
    mount._slewing = True
    mount.check_connection()
    assert mount.state == MountControlPhases.MOUNT_TRACKING
    client.props["CONNECTION"].elements = {"CONNECT": False, "DISCONNECT": True}
    mount.check_connection()
    assert mount.state == MountControlPhases.MOUNT_INIT_TELESCOPE
    assert mount.device is None
    assert not mount._slewing
    assert mount._auto_reconnect
    assert mount.console_queue.get_nowait() == ["WARNING", "Mount connection lost"]
    # Only once.
    mount.check_connection()
    assert mount.console_queue.empty()


def test_a_driver_without_the_mount_is_no_lost_connection_before_a_connect():
    client = MotionClient({"CONNECTION": {"CONNECT": False, "DISCONNECT": True}})
    client.is_connected = Mock(return_value=True)
    client.disconnect = Mock()
    mount = _mount(client, "usb")
    for state in (
        MountControlPhases.MOUNT_UNKNOWN,
        MountControlPhases.MOUNT_INIT_TELESCOPE,
    ):
        mount.state = state
        mount.check_connection()
        assert mount.state == state
    client.disconnect.assert_not_called()
    assert mount.console_queue.empty()


def test_an_own_disconnect_is_not_a_lost_connection():
    mount = _mount(MotionClient({}), "usb")
    client = Mock()
    client.is_connected.return_value = False
    client.disconnect.side_effect = lambda: mount._on_property(
        "disconnected", "", None, None
    )
    mount.client = client
    mount.state = MountControlPhases.MOUNT_TRACKING
    mount.disconnect_mount()
    mount.check_connection()
    assert mount.state == MountControlPhases.MOUNT_TRACKING


def test_a_stop_ends_a_slow_connect():
    """The connect waits in slices and ends when a STOP waits. The INIT
    phase then makes no new attempt."""
    client = MotionClient({})
    client.wait_for = Mock(return_value=False)
    mount = _mount(client, "usb")
    mount.mount_queue.put({"type": "stop_movement"})
    with pytest.raises(mountcontrol_indi.InitInterrupted):
        mount._wait(lambda: False, 10.0)
    assert client.wait_for.call_count == 1

    mount._init_mount = Mock(side_effect=mountcontrol_indi.InitInterrupted)
    mount.state = MountControlPhases.MOUNT_INIT_TELESCOPE
    for _step in mount._process_phase(retry_count=3, delay=0.0):
        pass
    mount._init_mount.assert_called_once()
    assert mount.state == MountControlPhases.MOUNT_UNKNOWN
    # The STOP still waits for the loop.
    assert mount._next_command() == {"type": "stop_movement"}


def test_a_live_settings_change_during_a_connect_connects_again():
    """A settings change ends the connect. A change of only live settings
    keeps the INIT phase, so the next phase run connects again."""
    mount = _mount(MotionClient({}), "usb")
    mount._init_mount = Mock(side_effect=mountcontrol_indi.InitInterrupted)
    mount.mount_queue.put({"type": "reload_config"})
    mount.interrupt_requested()
    mount.state = MountControlPhases.MOUNT_INIT_TELESCOPE
    for _step in mount._process_phase(retry_count=3, delay=0.0):
        pass
    assert mount.state == MountControlPhases.MOUNT_INIT_TELESCOPE
    mount._load_settings = Mock(
        return_value=replace(mount.settings, tracking=not mount.settings.tracking)
    )
    for _step in mount._process_command(mount._next_command(), 1, 0.0):
        pass
    assert mount.state == MountControlPhases.MOUNT_INIT_TELESCOPE
    mount._init_mount = Mock(return_value=True)
    for _step in mount._process_phase(retry_count=3, delay=0.0):
        pass
    mount._init_mount.assert_called_once()


def test_a_stop_and_a_settings_change_during_a_connect_end_it():
    mount = _mount(MotionClient({}), "usb")
    mount._init_mount = Mock(side_effect=mountcontrol_indi.InitInterrupted)
    mount.mount_queue.put({"type": "reload_config"})
    mount.mount_queue.put({"type": "stop_movement"})
    mount.interrupt_requested()
    mount.state = MountControlPhases.MOUNT_INIT_TELESCOPE
    for _step in mount._process_phase(retry_count=3, delay=0.0):
        pass
    assert mount.state == MountControlPhases.MOUNT_UNKNOWN


def test_the_wait_ends_at_its_timeout():
    client = MotionClient({})
    client.wait_for = Mock(return_value=False)
    mount = _mount(client, "usb")
    assert not mount._wait(lambda: False, 0.6)
    assert client.wait_for.call_count >= 2


def test_port_choices_have_the_by_id_links(tmp_path):
    (tmp_path / "usb-Silicon_Labs_CP2102_0001-if00-port0").touch()
    (tmp_path / "bad name; rm").touch()
    choices = mount_settings.usb_port_choices(str(tmp_path))
    # Auto first, then the usual ports, then the links.
    ports = len(mount_settings.USB_PORTS)
    assert choices[0] == mount_settings.AUTO_PORT
    assert choices[1 : ports + 1] == list(mount_settings.USB_PORTS)
    assert choices[ports + 1 :] == [
        "/dev/serial/by-id/usb-Silicon_Labs_CP2102_0001-if00-port0"
    ]


def _connecting_mount(monkeypatch, state, connected=False):
    """A mount whose CONNECTION has ``state`` before the connect, and
    short waits."""
    client = MotionClient(
        {"CONNECTION": {"CONNECT": connected, "DISCONNECT": not connected}}
    )
    client.props["CONNECTION"].state = state
    monkeypatch.setattr(mountcontrol_indi, "CONNECT_TIMEOUT_S", 0.1)
    monkeypatch.setattr(mountcontrol_indi, "WAIT_SLICE_S", 0.02)
    monkeypatch.setattr(mountcontrol_indi, "CONNECTION_MODE_WAIT_S", 0.0)
    monkeypatch.setattr(mountcontrol_indi, "PORT_PROPERTY_WAIT_S", 0.0)
    monkeypatch.setattr(mountcontrol_indi, "CONNECT_ALERT_GRACE_S", 0.1)
    return _mount(client, "usb"), client


def _driver_replies(client, replies):
    """After the CONNECT, each wait of the client gets the next (state,
    CONNECT) message of the driver for CONNECTION."""
    replies = iter(replies)
    client.sent.clear()

    def wait_for(predicate, _timeout):
        if predicate():
            return True
        if ("switch", "CONNECTION", "CONNECT") not in client.sent:
            return False
        reply = next(replies, None)
        if reply is None:
            return False
        state, connected = reply
        prop = client.props["CONNECTION"]
        prop.state = state
        prop.elements["CONNECT"] = connected
        prop.elements["DISCONNECT"] = not connected
        prop.updates += 1
        return predicate()

    client.wait_for = wait_for


def test_connect_waits_past_stale_ok_disconnect(monkeypatch):
    """After a clean DISCONNECT, CONNECTION is state=Ok with CONNECT=False.
    _connect_driver must not accept that stale Ok as connected."""
    mount, client = _connecting_mount(monkeypatch, "Ok")

    # Stays disconnected (state=Ok, CONNECT=False): must fail, not pass.
    assert not mount._connect_driver()

    # Transitions from stale Ok+DISCONNECT -> Busy -> Ok+CONNECT: must pass.
    _driver_replies(client, [("Busy", False), ("Ok", True)])
    assert mount._connect_driver()


def test_connect_waits_past_a_stale_alert_without_a_busy_state(monkeypatch):
    """A driver that opens the port without a Busy state leaves the Alert
    of the last attempt until its reply. That Alert is no reply."""
    mount, client = _connecting_mount(monkeypatch, "Alert")
    # No message of the driver: the wait runs to its timeout.
    assert not mount._connect_driver()
    # The reply comes with no Busy state before it.
    _driver_replies(client, [("Ok", True)])
    assert mount._connect_driver()


def test_connect_fails_at_a_new_alert_without_an_ok(monkeypatch, caplog):
    """An Alert that the driver sends after the CONNECT, and no Ok after
    it, fails the connect, also when CONNECTION was Alert before. The log
    has the last message of the driver."""
    mount, client = _connecting_mount(monkeypatch, "Alert")
    client.driver_messages = ["2026-12-21T04:03:57: Failed to connect to port"]
    _driver_replies(client, [("Alert", False)])
    assert not mount._connect_driver()
    assert client.props["CONNECTION"].state == "Alert"
    assert ["WARNING", "Mount not found"] in list(mount.console_queue.queue)
    assert "Failed to connect to port" in caplog.text


def test_an_ok_after_a_new_alert_connects(monkeypatch):
    """An Alert that is the late reply to an earlier command, then the Ok
    of this CONNECT: the connect waits for the Ok."""
    mount, client = _connecting_mount(monkeypatch, "Alert")
    _driver_replies(client, [("Alert", False), ("Ok", True)])
    assert mount._connect_driver()


BUSY = "2026-12-21T05:13:03: Port /dev/ttyUSB0 is already used by another driver or process."


def _reply_per_connect(client, replies):
    """Each CONNECT gets the next (state, CONNECT, message) reply of the
    driver for CONNECTION, once."""
    replies = iter(replies)
    client.sent.clear()
    answered = [0]

    def wait_for(predicate, _timeout):
        connects = client.sent.count(("switch", "CONNECTION", "CONNECT"))
        if connects > answered[0]:
            answered[0] = connects
            reply = next(replies, None)
            if reply is not None:
                state, connected, message = reply
                prop = client.props["CONNECTION"]
                prop.state = state
                prop.elements["CONNECT"] = connected
                prop.elements["DISCONNECT"] = not connected
                prop.updates += 1
                client.driver_messages.append(message)
        return predicate()

    client.wait_for = wait_for


def test_a_busy_port_connects_at_a_later_attempt(monkeypatch, caplog):
    """The driver says that another process has the port: the connect
    sends CONNECT again, and the log names the users of the port."""
    mount, client = _connecting_mount(monkeypatch, "Idle")
    monkeypatch.setattr(mountcontrol_indi, "PORT_BUSY_RETRY_S", 0.0)
    monkeypatch.setattr(mountcontrol_indi, "port_users", lambda port: "USERS")
    _reply_per_connect(
        client, [("Alert", False, BUSY), ("Alert", False, BUSY), ("Ok", True, "Ok")]
    )
    assert mount._connect_driver()
    assert client.sent.count(("switch", "CONNECTION", "CONNECT")) == 3
    assert caplog.text.count("is busy") == 1
    assert "USERS" in caplog.text
    assert "was busy, connected after" in caplog.text
    assert not mount.init_final


def test_a_busy_port_fails_after_the_busy_wait(monkeypatch, caplog):
    mount, client = _connecting_mount(monkeypatch, "Idle")
    mount.port_busy_wait_s = 0.0
    _reply_per_connect(client, [("Alert", False, BUSY), ("Ok", True, "Ok")])
    monkeypatch.setattr(mountcontrol_indi, "port_users", lambda port: "USERS")
    assert not mount._connect_driver()
    assert client.sent.count(("switch", "CONNECTION", "CONNECT")) == 1
    assert "already used by another driver" in caplog.text
    assert "still busy after" in caplog.text
    assert "USERS" in caplog.text
    # More attempts of the connect cannot help.
    assert mount.init_final
    assert ["WARNING", "Mount not found"] in list(mount.console_queue.queue)


def test_an_other_failure_is_not_tried_again(monkeypatch):
    mount, client = _connecting_mount(monkeypatch, "Idle")
    monkeypatch.setattr(mountcontrol_indi, "PORT_BUSY_RETRY_S", 0.0)
    _reply_per_connect(
        client,
        [("Alert", False, "Failed to communicate with the mount"), ("Ok", True, "")],
    )
    assert not mount._connect_driver()
    assert client.sent.count(("switch", "CONNECTION", "CONNECT")) == 1
    assert not mount.init_final


def test_a_failed_connect_logs_each_message_of_the_driver(monkeypatch, caplog):
    mount, client = _connecting_mount(monkeypatch, "Idle")
    client.driver_messages = ["old message"]
    mount.port_busy_wait_s = 0.0
    _reply_per_connect(client, [("Alert", False, BUSY)])
    assert not mount._connect_driver()
    assert "Driver message: old message" not in caplog.text
    assert f"Driver message: {BUSY}" in caplog.text


@pytest.mark.parametrize(
    "before, after, new",
    [
        ([], ["a"], ["a"]),
        (["a", "b"], ["a", "b", "c"], ["c"]),
        (["a", "b"], ["a", "b"], []),
        # The client keeps the last messages: "a" is gone.
        (["a", "b", "c"], ["b", "c", "d"], ["d"]),
        (["a", "b"], ["x", "y"], ["x", "y"]),
    ],
)
def test_new_messages(before, after, new):
    assert mountcontrol_indi.new_messages(before, after) == new


def test_port_users_names_the_holders_and_the_drivers(tmp_path):
    def process(pid, command, fds=()):
        pid_dir = tmp_path / str(pid)
        (pid_dir / "fd").mkdir(parents=True)
        (pid_dir / "cmdline").write_bytes(command.replace(" ", "\0").encode() + b"\0")
        for number, target in enumerate(fds):
            (pid_dir / "fd" / str(number)).symlink_to(target)

    process(10, "/nix/store/x/bin/indiserver -p 7625")
    process(11, "indi_lx200_OnStep -n LX200_OnStep", ["/dev/null", "/dev/ttyUSB0"])
    process(12, "python -m PiFinder.main", ["/dev/ttyUSB1"])
    process(13, "/nix/store/y/sbin/gpsd -n")
    users = mountcontrol_indi.port_users("/dev/ttyUSB0", proc=tmp_path)
    assert users == (
        "Port open in: 11 indi_lx200_OnStep -n LX200_OnStep. INDI and gpsd "
        "processes: 10 /nix/store/x/bin/indiserver -p 7625; "
        "13 /nix/store/y/sbin/gpsd -n."
    )


def test_port_users_with_no_process(tmp_path):
    assert mountcontrol_indi.port_users("/dev/ttyUSB0", proc=tmp_path) == (
        "Port open in: no process that PiFinder can see. "
        "INDI and gpsd processes: none."
    )


def test_a_port_that_is_not_the_mount_now_can_go_to_gpsd(monkeypatch):
    mount = _mount(MotionClient({}), "usb")
    mount.device = None
    mount.client = Mock(is_connected=Mock(return_value=False))
    mount.settings = MountSettings(True, "SAL-33", "usb", "/dev/ttyUSB0")
    mount._load_settings = lambda: MountSettings(False, "SAL-33", "usb", "/dev/ttyUSB0")
    mount.port_search = Mock()
    monkeypatch.setattr(
        mountcontrol_indi.mount_service, "apply", lambda *_a, **_k: {"/dev/ttyUSB0"}
    )
    monkeypatch.setattr(indi_drivers, "stop_driver", Mock())

    mount.reload_settings()

    mount.port_search.give_back.assert_called_once_with({"/dev/ttyUSB0"})
    assert mount.console_queue.get_nowait() == ["MOUNT", "Mount control off"]


def test_interrupted_init_clears_unconnected_device():
    """Interrupting init_mount before CONNECTION.CONNECT is On must not leave
    self.device set or mount_connected() returning True."""
    client = MotionClient({"CONNECTION": {"CONNECT": False, "DISCONNECT": True}})
    client.is_connected = Mock(return_value=True)
    mount = _mount(client, "usb")

    def interrupt(_ra, _dec):
        mount.device = "Mount"
        raise mountcontrol_indi.InitInterrupted

    mount._init_mount = interrupt
    assert not mount.init_mount()
    assert mount.init_interrupted
    assert mount.device is None
    assert not mount.mount_connected()


def test_auto_reconnect_does_not_unpark_or_start_tracking(monkeypatch):
    """Automatic reconnect after a lost connection reconnects to the driver
    without turning tracking on. No init unparks: a manual init of a parked
    mount leaves it parked with no tracking, and starts tracking only on an
    unparked mount."""
    client = MotionClient(
        {
            "CONNECTION": {"CONNECT": True, "DISCONNECT": False},
            "EQUATORIAL_EOD_COORD": {"RA": 0.0, "DEC": 0.0},
            "GEOGRAPHIC_COORD": {"LAT": 0.0, "LONG": 0.0, "ELEV": 0.0},
            "TIME_UTC": {"UTC": "", "OFFSET": "0"},
            "TELESCOPE_PARK": {"PARK": True, "UNPARK": False},
            "TELESCOPE_TRACK_MODE": {"TRACK_SIDEREAL": False},
            "TELESCOPE_TRACK_STATE": {"TRACK_ON": False, "TRACK_OFF": True},
        }
    )
    client.is_connected = Mock(return_value=True)
    client.devices = Mock(return_value=["Mount"])
    client.device_interface = Mock(return_value=1)
    client.disconnect = Mock()
    mount = _mount(client, "usb")
    mount.settings = MountSettings(
        True, "Telescope Simulator", "usb", setup="equatorial"
    )
    mount.state = MountControlPhases.MOUNT_STOPPED
    monkeypatch.setattr(
        indi_drivers,
        "find_model",
        lambda _label: indi_drivers.MountModel(
            "Sim", "Telescope Simulator", "drv", "Mount"
        ),
    )
    monkeypatch.setattr(indi_drivers, "start_driver", lambda _m: True)

    mount._on_property("disconnected", "", None, None)
    mount.check_connection()
    assert mount._auto_reconnect
    assert mount.init_mount()
    assert ("switch", "TELESCOPE_PARK", "UNPARK") not in client.sent
    assert ("switch", "TELESCOPE_TRACK_STATE", "TRACK_ON") not in client.sent

    # A manual init of a parked mount: still parked, no tracking.
    client.sent.clear()
    mount.on_manual_init()
    assert mount.init_mount()
    assert ("switch", "TELESCOPE_PARK", "UNPARK") not in client.sent
    assert ("switch", "TELESCOPE_TRACK_STATE", "TRACK_ON") not in client.sent
    assert mount.mount_parked()

    # A manual init of an unparked mount turns tracking on.
    client.props["TELESCOPE_PARK"].elements = {"PARK": False, "UNPARK": True}
    client.sent.clear()
    mount.on_manual_init()
    assert mount.init_mount()
    assert ("switch", "TELESCOPE_PARK", "UNPARK") not in client.sent
    assert ("switch", "TELESCOPE_TRACK_STATE", "TRACK_ON") in client.sent


def test_the_connect_waits_for_the_first_position(monkeypatch):
    """The driver has read the mount type then."""
    client = MotionClient(
        {
            "CONNECTION": {"CONNECT": False, "DISCONNECT": True},
            "EQUATORIAL_EOD_COORD": {"RA": 0.0, "DEC": 0.0},
            "GEOGRAPHIC_COORD": {"LAT": 0.0, "LONG": 0.0, "ELEV": 0.0},
            "TIME_UTC": {"UTC": "", "OFFSET": "0"},
            "TELESCOPE_PARK": {"PARK": True, "UNPARK": False},
            "TELESCOPE_MOUNT_TYPE": {"ALTAZ": False, "EQ_GEM": True},
        }
    )
    client.is_connected = Mock(return_value=True)
    client.devices = Mock(return_value=["Mount"])
    client.device_interface = Mock(return_value=1)
    mount = _mount(client, "usb")
    mount.settings = MountSettings(True, "LX200 OnStep", "usb", setup="equatorial")
    mount._connect_driver = lambda: True
    model = indi_drivers.MountModel("OnStep", "LX200 OnStep", "driver", "Mount")
    monkeypatch.setattr(indi_drivers, "find_model", lambda _label: model)
    monkeypatch.setattr(indi_drivers, "start_driver", lambda _m: True)

    def wait_for(predicate, _timeout):
        if predicate():
            return True
        client.props["TELESCOPE_MOUNT_TYPE"].elements = {
            "EQ_FORK": True,
            "EQ_GEM": False,
        }
        client.props["EQUATORIAL_EOD_COORD"].updates += 1
        return predicate()

    client.wait_for = wait_for
    assert mount.init_mount()
    assert mount.mount_type() == "EQ_FORK"


def test_simulator_and_empty_model_do_not_claim_usb_port():
    assert (
        MountSettings(True, "Telescope Simulator", "usb", "/dev/ttyUSB0").usb_port
        is None
    )
    assert MountSettings(True, "", "usb", "/dev/ttyUSB0").usb_port is None
    assert MountSettings(True, "SAL-33", "wifi", "/dev/ttyUSB0").usb_port is None
    assert (
        MountSettings(True, "SAL-33", "usb", "/dev/ttyUSB0").usb_port == "/dev/ttyUSB0"
    )


# The USB port "auto"


def _devices(tmp_path, by_id=(), ttys=()):
    """A by-id directory with links, and tty files. Each link names a tty
    as "link-name>ttyUSB0"."""
    by_id_dir = tmp_path / "by-id"
    by_id_dir.mkdir()
    dev = tmp_path / "dev"
    dev.mkdir()
    for tty in ttys:
        (dev / tty).touch()
    for entry in by_id:
        name, _sep, tty = entry.partition(">")
        (by_id_dir / name).symlink_to(dev / tty)
    globs = (str(dev / "ttyUSB*"), str(dev / "ttyACM*"))
    return str(by_id_dir), globs


def test_the_candidates_skip_a_gps_name(tmp_path):
    by_id, globs = _devices(
        tmp_path,
        by_id=[
            "usb-u-blox_AG_-_www.u-blox.com_u-blox_GNSS_receiver-if00>ttyACM0",
            "usb-Prolific_GPS_Mouse-if00>ttyUSB1",
            "usb-Silicon_Labs_CP2102_0001-if00-port0>ttyUSB0",
        ],
        ttys=["ttyACM0", "ttyUSB0", "ttyUSB1"],
    )
    ports = mount_settings.auto_port_candidates(by_id, globs)
    assert ports == [f"{by_id}/usb-Silicon_Labs_CP2102_0001-if00-port0"]


def test_the_candidates_have_two_adapters_of_the_same_name(tmp_path):
    """The two adapters share one by-id link."""
    link = "usb-Silicon_Labs_CP2102_0001-if00-port0"
    by_id, globs = _devices(
        tmp_path, by_id=[f"{link}>ttyUSB0"], ttys=["ttyUSB0", "ttyUSB1"]
    )
    ports = mount_settings.auto_port_candidates(by_id, globs)
    assert ports == [f"{by_id}/{link}", str(tmp_path / "dev" / "ttyUSB1")]


def test_the_candidates_without_links(tmp_path):
    by_id, globs = _devices(tmp_path)
    assert mount_settings.auto_port_candidates(by_id, globs) == []
    (tmp_path / "dev" / "ttyACM0").touch()
    ports = mount_settings.auto_port_candidates(by_id, globs)
    assert ports == [str(tmp_path / "dev" / "ttyACM0")]


def _search_finds(mount, monkeypatch, *ports):
    """The search finds these ports. Returns the ports that gpsd closes."""
    released = []
    mount.port_search = Mock(find=Mock(return_value=list(ports)))
    monkeypatch.setattr(
        mountcontrol_indi.mount_service, "release_from_gpsd", released.append
    )
    return released


def _set_ports(client):
    return [c[2]["PORT"] for c in client.sent if c[1] == "DEVICE_PORT"]


def test_connect_uses_the_port_of_the_search(monkeypatch):
    client = FakeClient(TCP_DRIVER)
    mount = _mount(client, "usb", port="auto")
    mount.port_wait_s = 0.0
    released = _search_finds(mount, monkeypatch, "/dev/ttyUSB1")
    assert mount._configure_connection()
    assert _set_ports(client) == ["/dev/ttyUSB1"]
    assert released == ["/dev/ttyUSB1"]


@pytest.mark.parametrize("selected", ["/dev/ttyUSB0", DEVICE_LINK])
def test_a_selected_port_is_the_only_port(monkeypatch, selected):
    """No search, no remembered device and no other port, also when the
    mount does not reply."""
    client = FakeClient(TCP_DRIVER)
    mount = _mount(client, "usb", port=selected)
    _search_finds(mount, monkeypatch, "/dev/ttyUSB1")
    mount.known_ports.save("SAL-33", KnownPort(by_id="/dev/serial/by-id/usb-B"))
    mount._connect_port = lambda: False
    assert not mount._connect_driver()
    assert _set_ports(client) == [selected]
    mount.port_search.find.assert_not_called()


def test_connect_tries_the_other_ports_after_the_known_port(monkeypatch, tmp_path):
    """The user connected the mount to another USB adapter."""
    known = tmp_path / "ttyUSB0"
    known.touch()
    client = FakeClient(TCP_DRIVER)
    client.get_value = lambda *_a: str(known)
    mount = _mount(client, "usb", port="auto")
    mount._known_port = lambda: KnownPort(by_id=str(known))
    _search_finds(mount, monkeypatch, str(known), "/dev/ttyUSB1")
    mount._connect_port = lambda: _set_ports(client)[-1] == "/dev/ttyUSB1"
    assert mount._connect_driver()
    assert _set_ports(client) == [str(known), "/dev/ttyUSB1"]


def test_connect_without_a_port_fails(monkeypatch):
    client = FakeClient(TCP_DRIVER)
    mount = _mount(client, "usb", port="auto")
    mount.port_wait_s = 0.0
    _search_finds(mount, monkeypatch)
    assert not mount._configure_connection()
    assert mount.console_queue.get_nowait() == ["WARNING", "Mount not found"]
    assert _set_ports(client) == []


@pytest.mark.parametrize("mount_port", ["/dev/ttyUSB1", None])
def test_connect_tries_each_port(monkeypatch, mount_port):
    client = FakeClient(TCP_DRIVER)
    mount = _mount(client, "usb", port="auto")
    mount.port_wait_s = 0.0
    released = _search_finds(mount, monkeypatch, "/dev/ttyUSB0", "/dev/ttyUSB1")
    mount._connect_port = lambda: _set_ports(client)[-1] == mount_port
    assert mount._connect_driver() is (mount_port is not None)
    assert _set_ports(client) == ["/dev/ttyUSB0", "/dev/ttyUSB1"]
    assert released == ["/dev/ttyUSB0", "/dev/ttyUSB1"]
    assert mount.console_queue.empty() is (mount_port is not None)


def test_connect_waits_for_a_late_port(monkeypatch):
    """A USB adapter that is ready only after PiFinder starts: the connect
    waits for its port, then sets it."""
    client = FakeClient(TCP_DRIVER)
    mount = _mount(client, "usb", port="/dev/ttyUSB0")
    mount.port_wait_s = 2.0
    checks = []

    def ready(path, mode):
        checks.append(path)
        return len(checks) >= 3

    monkeypatch.setattr(mountcontrol_indi.os, "access", ready)
    monkeypatch.setattr(mountcontrol_indi, "WAIT_SLICE_S", 0.01)
    assert mount._configure_connection()
    assert len(checks) == 3
    assert ("text", "DEVICE_PORT", {"PORT": "/dev/ttyUSB0"}) in client.sent


def test_a_stop_ends_the_wait_for_the_port(monkeypatch):
    client = FakeClient(TCP_DRIVER)
    mount = _mount(client, "usb", port="/dev/ttyUSB0")
    mount.port_wait_s = 5.0
    monkeypatch.setattr(mountcontrol_indi.os, "access", lambda path, mode: False)
    monkeypatch.setattr(mountcontrol_indi, "WAIT_SLICE_S", 0.01)
    mount.interrupt_requested = Mock(return_value=True)
    with pytest.raises(mountcontrol_indi.InitInterrupted):
        mount._configure_connection()
    assert not any(c[1] == "DEVICE_PORT" for c in client.sent)


def test_auto_is_the_default_port():
    assert MountSettings().port == "auto"
    assert Preset("x", "SAL-33", "usb").port == "auto"
    assert mount_settings.find_preset(FakeConfig(), "OnStep USB").port == "auto"
    assert MountSettings(True, "SAL-33", "usb").usb_port == "auto"


# The altitude limit settings


def test_form_limit_fields(drivers):
    # No limit fields: the defaults, 0° and no override.
    settings = mount_settings.settings_from_form(_form())
    assert (settings.min_alt, settings.limit_override) == (0, False)
    settings = mount_settings.settings_from_form(
        _form(min_alt="15", limit_override="on")
    )
    assert (settings.min_alt, settings.limit_override) == (15, True)
    off = mount_settings.settings_from_form(_form(min_alt=""))
    assert (off.min_alt, off.limit_override) == (mount_settings.MIN_ALT_OFF, False)
    assert mount_settings.settings_from_form(_form(port="auto")).port == "auto"
    assert mount_settings.settings_from_form(_form(port="")).port == "auto"


@pytest.mark.parametrize("value", ["-30", "91", "45.5", "high"])
def test_form_limit_errors(drivers, value):
    with pytest.raises(ValueError):
        mount_settings.settings_from_form(_form(min_alt=value))
    with pytest.raises(ValueError):
        mount_settings.settings_from_form(_form(max_alt=value))


def test_the_form_has_the_maximum_altitude(drivers):
    assert mount_settings.settings_from_form(_form()).max_alt == 90
    assert mount_settings.settings_from_form(_form(max_alt=" 67 ")).max_alt == 67
    off = mount_settings.settings_from_form(_form(max_alt=""))
    assert off.max_alt == mount_settings.MAX_ALT_OFF
    assert MountSettings(max_alt=70).options()["mount_control_max_alt"] == 70


def test_the_minimum_must_be_below_the_maximum(drivers):
    with pytest.raises(ValueError):
        mount_settings.settings_from_form(_form(min_alt="40", max_alt="40"))
    settings = mount_settings.settings_from_form(_form(min_alt="39", max_alt="40"))
    assert (settings.min_alt, settings.max_alt) == (39, 40)


def test_limit_defaults_and_config_options():
    settings = MountSettings()
    assert (settings.min_alt, settings.limit_override) == (0, False)
    options = MountSettings(min_alt=10, limit_override=True).options()
    assert options["mount_control_min_alt"] == 10
    assert options["mount_control_limit_override"] is True


class LimitClient(MotionClient):
    """A client whose number sends are recorded with their values."""

    def __init__(self, props, numbers):
        super().__init__(props)
        for name, elements in numbers.items():
            self.props[name] = IndiProperty(
                "Mount", name, "number", elements=dict(elements)
            )

    def set_number(self, device, name, values):
        self.sent.append(("number", name, values))
        return True


@pytest.mark.parametrize(
    "numbers, switches, min_alt, expected",
    [
        # OnStep: -30..30.
        (
            {"Slew elevation Limit": {"minAlt": -10.0, "maxAlt": 89.0}},
            {},
            10,
            [("number", "Slew elevation Limit", {"minAlt": 10.0})],
        ),
        (
            {"Slew elevation Limit": {"minAlt": -10.0, "maxAlt": 89.0}},
            {},
            0,
            [("number", "Slew elevation Limit", {"minAlt": 0.0})],
        ),
        # LX200 classic: MAX_ALT 0 is not above the new minimum.
        (
            {"TELESCOPE_ELEVATION_SLEW_LIMIT": {"MIN_ALT": 0.0, "MAX_ALT": 0.0}},
            {},
            15,
            [
                (
                    "number",
                    "TELESCOPE_ELEVATION_SLEW_LIMIT",
                    {"MIN_ALT": 15.0, "MAX_ALT": 90.0},
                )
            ],
        ),
        (
            {"TELESCOPE_ELEVATION_SLEW_LIMIT": {"MIN_ALT": 0.0, "MAX_ALT": 85.0}},
            {},
            15,
            [("number", "TELESCOPE_ELEVATION_SLEW_LIMIT", {"MIN_ALT": 15.0})],
        ),
        # ZWO AM5: 0..30, and the limit control goes on first.
        (
            {"ALTITUDE_LOWER_LIMIT": {"LOWER_LIMIT": 0.0}},
            {"ALTITUDE_LIMIT_CONTROL": {"ENABLE": False, "DISABLE": True}},
            30,
            [
                ("switch", "ALTITUDE_LIMIT_CONTROL", "ENABLE"),
                ("number", "ALTITUDE_LOWER_LIMIT", {"LOWER_LIMIT": 30.0}),
            ],
        ),
        # Pegasus NYX-101: -30..0, so 20° is clamped to 0°.
        (
            {
                "ELEVATION_LIMIT": {
                    "ELEVATION_OVERHEAD": 90.0,
                    "ELEVATION_HORIZON": -5.0,
                }
            },
            {},
            20,
            [("number", "ELEVATION_LIMIT", {"ELEVATION_HORIZON": 0.0})],
        ),
        # A driver without a limit property gets nothing.
        ({"TELESCOPE_TRACK_RATE": {"TRACK_RATE_RA": 15.0}}, {}, 10, []),
    ],
)
def test_the_limit_goes_to_the_driver(numbers, switches, min_alt, expected):
    client = LimitClient(switches, numbers)
    mount = _mount(client, "usb")
    mount.settings = MountSettings(
        True, "SAL-33", "usb", min_alt=min_alt, limit_override=True
    )
    assert mount.write_altitude_limit() == bool(expected)
    assert client.sent == expected


@pytest.mark.parametrize(
    "min_alt, override", [(10, False), (mount_settings.MIN_ALT_OFF, True)]
)
def test_no_limit_to_the_driver_without_override_or_limit(min_alt, override):
    client = LimitClient({}, {"Slew elevation Limit": {"minAlt": 0.0, "maxAlt": 89.0}})
    mount = _mount(client, "usb")
    mount.settings = MountSettings(
        True, "SAL-33", "usb", min_alt=min_alt, limit_override=override
    )
    assert not mount.write_altitude_limit()
    assert client.sent == []


def test_the_indi_altitude_limit_follows_the_settings():
    mount = _mount(FakeClient({}), "usb")
    mount.settings = MountSettings(True, "SAL-33", "usb", min_alt=15)
    assert mount.altitude_limit() == 15.0
    mount.settings = MountSettings(
        True, "SAL-33", "usb", min_alt=mount_settings.MIN_ALT_OFF
    )
    assert mount.altitude_limit() is None
    mount.settings = MountSettings(False, "SAL-33", "usb", min_alt=15)
    assert mount.altitude_limit() is None


def test_a_change_of_only_the_limit_keeps_the_connection():
    client = LimitClient(
        {"CONNECTION": {"CONNECT": True, "DISCONNECT": False}},
        {"Slew elevation Limit": {"minAlt": 0.0, "maxAlt": 89.0}},
    )
    client.is_connected = Mock(return_value=True)
    mount = _mount(client, "usb")
    mount.settings = MountSettings(True, "SAL-33", "usb", "/dev/ttyUSB0")
    mount.state = MountControlPhases.MOUNT_TRACKING
    mount.disconnect_mount = Mock()
    new = MountSettings(
        True, "SAL-33", "usb", "/dev/ttyUSB0", min_alt=20, limit_override=True
    )
    mount._load_settings = lambda: new
    mount.reload_settings()
    mount.disconnect_mount.assert_not_called()
    assert mount.settings == new
    assert mount.state == MountControlPhases.MOUNT_TRACKING
    assert client.sent == [("number", "Slew elevation Limit", {"minAlt": 20.0})]
    assert mount.console_queue.empty()


def test_a_change_of_the_port_still_reconnects(monkeypatch):
    mount = _mount(MotionClient({}), "usb")
    mount.settings = MountSettings(True, "SAL-33", "usb", "/dev/ttyUSB0")
    mount.disconnect_mount = Mock(return_value=True)
    mount.client = Mock(is_connected=Mock(return_value=True))
    monkeypatch.setattr(
        mountcontrol_indi.mount_service, "apply", lambda *_a, **_k: set()
    )
    monkeypatch.setattr(mountcontrol_indi, "IndiClient", Mock())
    mount._load_settings = lambda: MountSettings(
        True, "SAL-33", "usb", "/dev/ttyUSB1", min_alt=20
    )
    mount.reload_settings()
    mount.disconnect_mount.assert_called_once()
    assert mount.state == MountControlPhases.MOUNT_INIT_TELESCOPE


def test_only_live_fields_differ():
    base = MountSettings(True, "SAL-33")
    assert base.only_live_fields_differ(MountSettings(True, "SAL-33", min_alt=20))
    assert base.only_live_fields_differ(MountSettings(True, "SAL-33", max_alt=70))
    assert base.only_live_fields_differ(
        MountSettings(True, "SAL-33", limit_override=True)
    )
    assert base.only_live_fields_differ(MountSettings(True, "SAL-33", recenter=True))
    assert not base.only_live_fields_differ(base)
    assert not base.only_live_fields_differ(MountSettings(True, "SAL-33", baud=19200))


def test_keep_centred_is_off_by_default():
    assert MountSettings().recenter is False
    defaults = json.loads((VIEWS.parent.parent / "default_config.json").read_text())
    assert defaults["mount_control_recenter"] is False
    assert MountSettings(recenter=True).options()["mount_control_recenter"] is True
    mount = _mount(MotionClient({}), "usb")
    assert not mount.recenter_enabled()
    mount.settings = MountSettings(True, "SAL-33", recenter=True)
    assert mount.recenter_enabled()


def test_form_keep_centred(drivers):
    assert not mount_settings.settings_from_form(_form()).recenter
    assert mount_settings.settings_from_form(_form(recenter="on")).recenter


def test_a_change_of_only_keep_centred_keeps_the_connection():
    client = LimitClient(
        {"CONNECTION": {"CONNECT": True, "DISCONNECT": False}},
        {"Slew elevation Limit": {"minAlt": 0.0, "maxAlt": 89.0}},
    )
    client.is_connected = Mock(return_value=True)
    mount = _mount(client, "usb")
    mount.settings = MountSettings(True, "SAL-33", "usb", "/dev/ttyUSB0")
    mount.state = MountControlPhases.MOUNT_DRIFT_COMPENSATION
    mount.disconnect_mount = Mock()
    new = MountSettings(True, "SAL-33", "usb", "/dev/ttyUSB0", recenter=True)
    mount._load_settings = lambda: new
    mount.reload_settings()
    mount.disconnect_mount.assert_not_called()
    assert mount.settings == new
    assert mount.recenter_enabled()
    assert mount.state == MountControlPhases.MOUNT_DRIFT_COMPENSATION
    # The altitude limit did not change: nothing goes to the driver.
    assert client.sent == []
    assert mount.console_queue.empty()


# The slew rate of a held arrow


def test_the_held_arrow_rate_follows_the_step():
    client = MotionClient(MOTION_DRIVER)
    mount = _mount(client, "usb")
    mount.available_slew_rates = ["1x", "2x", "3x", "4x"]
    expected = {
        1 / 3600: "1x",
        1 / 60: "1x",
        0.1: "2x",
        0.5: "3x",
        1.0: "3x",
        5.0: "4x",
        10.0: "4x",
    }
    for step, name in expected.items():
        mount.step_size = step
        assert mount.held_rate_element() == name, step
    # A smaller step never selects a faster rate.
    names = []
    step = 10.0
    while step > 1 / 3600:
        mount.step_size = step
        names.append(mount.available_slew_rates.index(mount.held_rate_element()))
        step /= 2
    assert names == sorted(names, reverse=True)


def test_a_held_arrow_uses_the_rate_of_the_step():
    client = MotionClient(MOTION_DRIVER)
    mount = _mount(client, "usb")
    mount.available_slew_rates = ["1x", "2x", "3x", "4x"]
    mount.step_size = 1 / 60
    assert mount.start_motion(1.0, 0.0)
    assert ("switch", "TELESCOPE_SLEW_RATE", "1x") in client.sent
    client.sent.clear()
    mount.step_size = 5.0
    assert mount.start_motion(1.0, 0.0)
    assert ("switch", "TELESCOPE_SLEW_RATE", "4x") in client.sent


def test_the_status_names_the_rate_by_its_label():
    client = MotionClient(MOTION_DRIVER)
    mount = _mount(client, "usb")
    mount.available_slew_rates = ["1x", "2x", "3x", "4x"]
    mount.slew_rate_labels = {"2x": "Centering"}
    mount.step_size = 0.1
    assert mount.mount_status().slew_rate == "Centering"
    mount.step_size = 1.0
    assert mount.mount_status().slew_rate == "3x"


def test_a_mount_without_slew_rates_keeps_the_rate():
    driver = {k: v for k, v in MOTION_DRIVER.items() if k != "TELESCOPE_SLEW_RATE"}
    client = MotionClient(driver)
    mount = _mount(client, "usb")
    assert mount.held_rate_element() is None
    assert mount.start_motion(1.0, 0.0)
    assert not any(c[1] == "TELESCOPE_SLEW_RATE" for c in client.sent)
    assert ("switch", "TELESCOPE_MOTION_NS", "MOTION_NORTH") in client.sent
    assert mount.mount_status().slew_rate == ""


def test_an_alt_az_mount_without_a_location_shows_no_rate():
    """A held arrow makes steps there: no slew rate."""
    client = MotionClient(
        {**MOTION_DRIVER, "TELESCOPE_MOUNT_TYPE": {"ALTAZ": True, "EQ_GEM": False}}
    )
    mount = _mount(client, "usb")
    mount.settings = replace(mount.settings, setup="altaz")
    mount.available_slew_rates = ["1x", "2x", "3x", "4x"]
    assert mount.mount_status().slew_rate == ""


# Park over INDI

PARK_DRIVER = {
    "CONNECTION": {"CONNECT": True, "DISCONNECT": False},
    "TELESCOPE_PARK": {"PARK": False, "UNPARK": True},
    "TELESCOPE_TRACK_MODE": {"TRACK_SIDEREAL": False},
    "TELESCOPE_TRACK_STATE": {"TRACK_ON": False, "TRACK_OFF": True},
    "TELESCOPE_ABORT_MOTION": {"ABORT": False},
}


def _park_mount():
    client = MotionClient(PARK_DRIVER)
    client.is_connected = Mock(return_value=True)
    mount = _mount(client, "usb")
    mount.state = MountControlPhases.MOUNT_TRACKING
    return mount, client


def test_park_and_unpark_use_telescope_park():
    mount, client = _park_mount()
    mount._slewing = True
    _run(mount, {"type": "park"})
    assert ("switch", "TELESCOPE_PARK", "PARK") in client.sent
    assert not mount._slewing
    assert mount.state == MountControlPhases.MOUNT_STOPPED
    client.sent.clear()
    _run(mount, {"type": "unpark"})
    # The driver does not show the sidereal mode: it gets it after TRACK_ON.
    assert client.sent == [
        ("switch", "TELESCOPE_PARK", "UNPARK"),
        ("switch", "TELESCOPE_TRACK_STATE", "TRACK_ON"),
        ("switch", "TELESCOPE_TRACK_MODE", "TRACK_SIDEREAL"),
    ]
    assert mount.state == MountControlPhases.MOUNT_TRACKING


def test_the_park_state_comes_from_the_driver():
    """A park from the hand controller shows too."""
    mount, client = _park_mount()
    assert not mount.mount_parked()
    client.props["TELESCOPE_PARK"].elements = {"PARK": True, "UNPARK": False}
    assert mount.mount_parked()
    assert mount.mount_status().parked
    assert mount.mount_status().text == "Parked"
    mount.move_mount_to_target = Mock(return_value=True)
    _run(mount, {"type": "goto_target", "ra": 1.0, "dec": 2.0})
    mount.move_mount_to_target.assert_not_called()
    assert ["WARNING", "Mount parked"] in list(mount.console_queue.queue)


def test_a_driver_without_park():
    client = MotionClient({"CONNECTION": {"CONNECT": True, "DISCONNECT": False}})
    client.is_connected = Mock(return_value=True)
    mount = _mount(client, "usb")
    _run(mount, {"type": "park"})
    assert client.sent == []
    assert mount.console_queue.get_nowait() == ["WARNING", "Mount has no park"]


def test_stop_during_the_park_sends_the_abort():
    mount, client = _park_mount()
    _run(mount, {"type": "park"})
    _run(mount, {"type": "stop_movement"})
    assert ("switch", "TELESCOPE_ABORT_MOTION", "ABORT") in client.sent


def test_reconnect_menu_entry_sends_init():
    from PiFinder.ui import callbacks

    ui_module = Mock()
    mount_queue = Queue()
    ui_module.command_queues = {"mountcontrol": mount_queue}
    # The Mount Type has an answer.
    options = {"mount_type": "EQ", "mount_type_answered": True}
    ui_module.config_object.get_option = lambda key, default=None: options.get(
        key, default
    )
    callbacks.mount_reconnect(ui_module)
    assert mount_queue.get_nowait() == {"type": "init"}
    ui_module.message.assert_called_once()


def test_reconnect_is_in_the_mount_settings_menu():
    from PiFinder.ui import callbacks, menu_structure

    items = menu_structure.mount_menu["items"]
    entry = next(i for i in items if i["name"] == "Reconnect")
    assert entry["callback"] is callbacks.mount_reconnect
    names = [i["name"] for i in items]
    assert names.index("Max altitude") == names.index("Min altitude") + 1
    assert "Min altitude" in names and "Set mount limit" in names
    port = next(i for i in items if i["name"] == "Port")
    assert port["items"][0]["value"] == "auto"


def test_the_simulator_keeps_its_port_with_auto(monkeypatch):
    client = FakeClient(TCP_DRIVER)
    mount = _mount(client, "usb", port="auto")
    mount.settings = MountSettings(True, indi_drivers.SIMULATOR, "usb")
    _search_finds(mount, monkeypatch)
    assert mount._configure_connection()
    assert not any(c[1] == "DEVICE_PORT" for c in client.sent)
