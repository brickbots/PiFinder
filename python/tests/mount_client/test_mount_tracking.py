"""The tracking setting (mount_control_tracking): the INDI switches at a
connect, an unpark, a sync, the end of a slew and a live change, and the
mount phases while tracking is off."""

import datetime
import json
import time
from pathlib import Path
from queue import Queue
from unittest.mock import Mock

import pytest

from PiFinder.mount_client import track_rates

from PiFinder.mount_client import indi_drivers

from PiFinder.mount_client import settings as mount_settings
from PiFinder.mount_client.indi_client import IndiProperty
from PiFinder.mount_client.rate_signs import RateSigns, RateSignStore
from PiFinder.mount_client.settings import MountSettings
from PiFinder.mount_client import control_indi
from PiFinder.mount_client.control_indi import (
    SIDEREAL_RATE_ARCSEC_S,
    MountControlIndi,
)
from PiFinder.mount_client.control import (
    MountControlBase,
    MountControlPhases,
    MountDirectionsEquatorial,
)
from PiFinder.state import Location, SharedStateObj
from PiFinder.ui import callbacks

pytestmark = pytest.mark.unit

ROOT = Path(__file__).parents[3]

TRACK_ON = ("switch", "TELESCOPE_TRACK_STATE", "TRACK_ON")
TRACK_OFF = ("switch", "TELESCOPE_TRACK_STATE", "TRACK_OFF")
SIDEREAL = ("switch", "TELESCOPE_TRACK_MODE", "TRACK_SIDEREAL")
LUNAR = ("switch", "TELESCOPE_TRACK_MODE", "TRACK_LUNAR")
CUSTOM = ("switch", "TELESCOPE_TRACK_MODE", "TRACK_CUSTOM")
LUNAR_MODE = {"TRACK_SIDEREAL": False, "TRACK_LUNAR": True, "TRACK_CUSTOM": False}

DRIVER = {
    "CONNECTION": {"CONNECT": True, "DISCONNECT": False},
    "EQUATORIAL_EOD_COORD": {"RA": 0.0, "DEC": 0.0},
    "GEOGRAPHIC_COORD": {"LAT": 0.0, "LONG": 0.0, "ELEV": 0.0},
    "TIME_UTC": {"UTC": "", "OFFSET": "0"},
    "ON_COORD_SET": {"TRACK": True, "SLEW": False, "SYNC": False},
    "TELESCOPE_PARK": {"PARK": False, "UNPARK": True},
    "TELESCOPE_TRACK_MODE": {"TRACK_SIDEREAL": True, "TRACK_CUSTOM": False},
    "TELESCOPE_TRACK_STATE": {"TRACK_ON": True, "TRACK_OFF": False},
}


class Client:
    """The part of IndiClient that the mount process uses, with the sends
    recorded."""

    def __init__(self, props: dict[str, dict]):
        self.props = {
            name: IndiProperty("Mount", name, "switch", elements=dict(elements))
            for name, elements in props.items()
        }
        self.sent: list[tuple] = []

    def is_connected(self):
        return True

    def devices(self):
        return ["Mount"]

    def device_interface(self, device):
        return 1

    def get_property(self, device, name):
        return self.props.get(name)

    def get_value(self, device, name, element):
        prop = self.props.get(name)
        return None if prop is None else prop.elements.get(element)

    def messages(self, device=""):
        return []

    def wait_for(self, predicate, timeout):
        return predicate()

    def set_switch(self, device, name, element, on=True):
        """Record the send. The driver sets a one-of-many switch at once."""
        self.sent.append(("switch", name, element))
        prop = self.props.get(name)
        if prop is not None and element in prop.elements:
            prop.elements = {e: e == element for e in prop.elements}
        return True

    def set_switch_off(self, device, name):
        self.sent.append(("off", name))
        return True

    def set_number(self, device, name, values):
        self.sent.append(("number", name, values))
        return True

    def set_text(self, device, name, values):
        self.sent.append(("text", name, values))
        return True

    def disconnect(self):
        pass


def _mount(tracking: bool = True, driver=None) -> MountControlIndi:
    shared_state = Mock(spec=SharedStateObj)
    shared_state.location.return_value = None
    shared_state.datetime.return_value = None
    settings = MountSettings(
        True, "Telescope Simulator", tracking=tracking, setup="equatorial"
    )
    mount = MountControlIndi(Queue(), Queue(), shared_state, None, settings)
    mount.client = Client(DRIVER if driver is None else driver)
    mount.device = "Mount"
    return mount


def _messages(mount) -> list:
    return list(mount.console_queue.queue)


def _track_state_sends(mount) -> list:
    return [c for c in mount.client.sent if c[1] == "TELESCOPE_TRACK_STATE"]


def _reload(mount, **changes) -> None:
    new = MountSettings(**{**mount.settings.as_dict(), **changes})
    mount._load_settings = lambda: new
    mount.reload_settings()


@pytest.fixture
def simulator(monkeypatch):
    monkeypatch.setattr(
        indi_drivers,
        "find_model",
        lambda _label: indi_drivers.MountModel(
            "Sim", "Telescope Simulator", "drv", "Mount"
        ),
    )
    monkeypatch.setattr(indi_drivers, "start_driver", lambda _m: True)


# The setting


def test_tracking_is_on_by_default():
    assert MountSettings().tracking is True
    defaults = json.loads((ROOT / "default_config.json").read_text())
    assert defaults["mount_control_tracking"] is True
    options = MountSettings(tracking=False).options()
    assert options["mount_control_tracking"] is False
    assert _mount().tracking_enabled()
    assert not _mount(tracking=False).tracking_enabled()
    assert MountControlBase(Queue(), Queue(), Mock()).tracking_enabled()


def test_tracking_is_a_live_field():
    base = MountSettings(True, "SAL-33")
    assert base.only_live_fields_differ(MountSettings(True, "SAL-33", tracking=False))


def test_the_web_form_checkbox():
    form = {"connection": "usb", "baud": "9600"}
    assert not mount_settings.settings_from_form(form).tracking
    assert mount_settings.settings_from_form({**form, "tracking": "on"}).tracking


def test_the_menu_item():
    from PiFinder.ui import callbacks, menu_structure

    items = menu_structure._mount_control_menu["items"]
    entry = next(i for i in items if i["name"] == "Tracking")
    assert entry["config_option"] == "mount_control_tracking"
    assert entry["post_callback"] is callbacks.mount_settings_changed
    assert [(i["name"], i["value"]) for i in entry["items"]] == [
        ("Off", False),
        ("On", True),
    ]


# Connect, unpark and sync


def test_connect_tracks_with_the_setting_on(simulator):
    mount = _mount()
    assert mount.init_mount()
    # The mount reports the sidereal track mode: no mode send.
    assert mount.client.sent == [TRACK_ON]


def test_connect_sets_the_sidereal_mode_that_the_mount_does_not_report(simulator):
    mount = _mount(driver={**DRIVER, "TELESCOPE_TRACK_MODE": LUNAR_MODE})
    assert mount.init_mount()
    assert mount.client.sent == [TRACK_ON, SIDEREAL]


def test_connect_stops_tracking_with_the_setting_off(simulator):
    mount = _mount(tracking=False)
    # The sync to the solve at the connect keeps the tracking off.
    assert mount.init_mount(10.0, 20.0)
    assert ("switch", "ON_COORD_SET", "SYNC") in mount.client.sent
    assert TRACK_ON not in mount.client.sent
    assert TRACK_OFF in mount.client.sent


def test_a_parked_mount_gets_no_tracking_switch_at_the_connect(simulator):
    mount = _mount(tracking=False)
    mount.client.props["TELESCOPE_PARK"].elements = {"PARK": True, "UNPARK": False}
    assert mount.init_mount()
    assert _track_state_sends(mount) == []


@pytest.mark.parametrize("tracking, expected", [(True, TRACK_ON), (False, TRACK_OFF)])
def test_unpark_applies_the_setting(tracking, expected):
    mount = _mount(tracking=tracking)
    assert mount.unpark_mount()
    assert mount.client.sent[0] == ("switch", "TELESCOPE_PARK", "UNPARK")
    assert _track_state_sends(mount) == [expected]


def test_a_sync_keeps_tracking_off():
    mount = _mount(tracking=False)
    assert mount.sync_mount(10.0, 20.0)
    assert _track_state_sends(mount) == [TRACK_OFF]


def test_a_sync_does_not_start_tracking():
    """With the tracking setting on, a sync sends no tracking switch: a
    mount that a STOP or an automatic reconnect left without tracking does
    not start."""
    mount = _mount(tracking=True)
    assert mount.sync_mount(10.0, 20.0)
    assert _track_state_sends(mount) == []


# The end of a slew


def _slew(mount) -> None:
    """A goto that the driver ends at its target."""
    assert mount.move_mount_to_target(84.0, 22.0)
    mount.check_tracking()
    mount._slew_busy_seen = True
    mount._mount_current_position(84.0, 22.0, "Ok")


def test_tracking_stops_again_at_the_end_of_a_goto():
    mount = _mount(tracking=False)
    _slew(mount)
    assert _track_state_sends(mount) == []
    mount.check_tracking()
    assert _track_state_sends(mount) == [TRACK_OFF]
    # Once per slew.
    mount.check_tracking()
    assert _track_state_sends(mount) == [TRACK_OFF]


def test_a_goto_with_tracking_on_sends_no_track_switch():
    mount = _mount()
    _slew(mount)
    mount.check_tracking()
    assert _track_state_sends(mount) == []


def test_a_park_slew_end_sends_no_track_switch():
    mount = _mount(tracking=False)
    mount._slewing = True
    mount._slew_start = time.monotonic()
    mount.check_tracking()
    mount._slewing = False
    mount.client.props["TELESCOPE_PARK"].elements = {"PARK": True, "UNPARK": False}
    mount.check_tracking()
    assert _track_state_sends(mount) == []


# A live change of the setting


def test_off_stops_tracking_at_once_without_a_reconnect():
    mount = _mount()
    mount.state = MountControlPhases.MOUNT_TRACKING
    mount.disconnect_mount = Mock()
    _reload(mount, tracking=False)
    mount.disconnect_mount.assert_not_called()
    assert mount.state == MountControlPhases.MOUNT_TRACKING
    assert not mount.settings.tracking
    assert _track_state_sends(mount) == [TRACK_OFF]
    assert _messages(mount) == [["MOUNT", "Tracking off"]]


def test_on_tracks_sidereal_at_once_without_a_reconnect():
    mount = _mount(tracking=False)
    mount.state = MountControlPhases.MOUNT_TRACKING
    mount._custom_tracking = True
    mount.disconnect_mount = Mock()
    _reload(mount, tracking=True)
    mount.disconnect_mount.assert_not_called()
    # The custom rates go back to sidereal first.
    assert mount.client.sent[0][1] == "TELESCOPE_TRACK_RATE"
    assert mount.client.sent[-2:] == [SIDEREAL, TRACK_ON]
    assert not mount._custom_tracking
    assert _messages(mount) == [["MOUNT", "Tracking on"]]


def test_a_parked_mount_gets_the_setting_at_its_unpark():
    mount = _mount()
    mount.state = MountControlPhases.MOUNT_STOPPED
    mount.client.props["TELESCOPE_PARK"].elements = {"PARK": True, "UNPARK": False}
    _reload(mount, tracking=False)
    assert mount.client.sent == []
    assert _messages(mount) == []
    for _step in mount._process_command({"type": "unpark"}):
        pass
    assert _track_state_sends(mount) == [TRACK_OFF]


def test_a_mount_that_is_not_connected_gets_nothing():
    mount = _mount()
    mount.state = MountControlPhases.MOUNT_UNKNOWN
    mount.device = None
    _reload(mount, tracking=False)
    assert mount.client.sent == []
    assert _messages(mount) == []
    assert not mount.settings.tracking


# A driver without TELESCOPE_TRACK_STATE


NO_TRACK_STATE = {k: v for k, v in DRIVER.items() if k != "TELESCOPE_TRACK_STATE"}


def test_a_driver_without_track_state_keeps_its_tracking(simulator):
    mount = _mount(tracking=False, driver=NO_TRACK_STATE)
    assert mount.init_mount(10.0, 20.0)
    assert _track_state_sends(mount) == []
    assert not mount.tracking_off()
    mount.state = MountControlPhases.MOUNT_TRACKING
    assert mount.status_text() == "Tracking"
    _slew(mount)
    mount.check_tracking()
    _reload(mount, tracking=True)
    _reload(mount, tracking=False)
    assert _track_state_sends(mount) == []
    assert _messages(mount) == []


# The phases while tracking is off

TARGET = (10.0, 20.0)
OFF = (10.0, 20.5)
T0 = time.monotonic() + 3600.0


def _phase(mount) -> None:
    for _step in mount._process_phase(retry_count=1, delay=0.0):
        pass


def _base(tracking: bool = False, can_set: bool = True) -> MountControlBase:
    """A mount on target in DRIFT_COMPENSATION after a goto, with keep
    centred on and the tracking setting as given."""
    mount = MountControlBase(Queue(), Queue(), Mock(spec=SharedStateObj))
    mount.notify = Mock()
    mount.sync_mount = Mock(return_value=True)
    mount.move_mount_to_target = Mock(return_value=True)
    mount.is_mount_moving = Mock(return_value=False)
    mount.adjust_mount_drift_rates = Mock(return_value=True)
    mount.recenter_enabled = Mock(return_value=True)
    mount.tracking_enabled = Mock(return_value=tracking)
    mount.can_set_tracking = Mock(return_value=can_set)
    mount.apply_tracking = Mock(return_value=can_set)
    mount.set_tracking = Mock(return_value=can_set)
    mount.target_ra, mount.target_dec = TARGET
    mount.latest_solve = Mock(return_value=(*TARGET, T0))
    mount.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE
    mount._refine_after = 0.0
    _phase(mount)
    assert mount.state == MountControlPhases.MOUNT_DRIFT_COMPENSATION
    return mount


def _drifting_solves(mount, count: int = 12) -> None:
    """Solves that drift 1 arcsecond per second in Dec, one per second."""
    for i in range(count):
        mount.latest_solve.return_value = (TARGET[0], TARGET[1] + i / 3600, T0 + i)
        _phase(mount)


def test_no_drift_compensation_while_tracking_is_off():
    mount = _base()
    _drifting_solves(mount)
    mount.adjust_mount_drift_rates.assert_not_called()
    assert mount.drift_solve_times == []
    # With tracking on, the same solves give a correction.
    mount = _base(tracking=True)
    _drifting_solves(mount)
    mount.adjust_mount_drift_rates.assert_called()


def test_no_keep_centred_while_tracking_is_off():
    mount = _base()
    assert not mount._recenter_armed
    for i in range(1, 4):
        mount.latest_solve.return_value = (*OFF, T0 + i)
        _phase(mount)
    assert mount.state == MountControlPhases.MOUNT_DRIFT_COMPENSATION
    # Tracking on after the goto does not arm it: the target moved away.
    mount.tracking_enabled.return_value = True
    for i in range(4, 7):
        mount.latest_solve.return_value = (*OFF, T0 + i)
        _phase(mount)
    mount.move_mount_to_target.assert_not_called()


def test_tracking_off_ends_keep_centred_and_the_drift_window():
    mount = _base(tracking=True)
    assert mount._recenter_armed
    _drifting_solves(mount, 3)
    assert mount.drift_solve_times
    mount.tracking_enabled.return_value = False
    mount.tracking_setting_changed()
    assert not mount._recenter_armed
    assert mount.drift_solve_times == []
    mount.apply_tracking.assert_called_once()
    mount.notify.assert_called_with("Tracking off")
    mount.tracking_enabled.return_value = True
    mount.tracking_setting_changed()
    mount.notify.assert_called_with("Tracking on")


def test_tracking_on_with_drift_compensation_starts_a_new_window():
    mount = _base(tracking=True)
    _drifting_solves(mount, 3)
    mount.tracking_setting_changed()
    assert mount.drift_solve_times == []


@pytest.mark.parametrize(
    "state, text",
    [
        (MountControlPhases.MOUNT_TRACKING, "No tracking"),
        (MountControlPhases.MOUNT_DRIFT_COMPENSATION, "No tracking"),
        (MountControlPhases.MOUNT_STOPPED, "Stopped"),
        (MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE, "Slewing"),
    ],
)
def test_the_status_shows_that_tracking_is_off(state, text):
    mount = _base()
    mount.state = state
    assert mount.status_text() == text
    mount.tracking_enabled.return_value = True
    if text == "No tracking":
        assert mount.status_text() != text


def test_the_mount_status_tells_that_tracking_is_off():
    # The INDI device shows the tracking of the mount to its clients.
    assert _mount(tracking=False).mount_status().tracking_off
    assert not _mount(tracking=True).mount_status().tracking_off
    mount = _mount(tracking=False, driver=NO_TRACK_STATE)
    assert not mount.mount_status().tracking_off


def test_the_main_loop_stops_tracking_after_a_slew():
    mount = _base()
    mount.slew_active = Mock(return_value=True)
    mount.check_tracking()
    mount.set_tracking.assert_not_called()
    mount.slew_active.return_value = False
    mount.check_tracking()
    mount.set_tracking.assert_called_once_with(False)


# The track rate and the tracking setting

LUNAR_DRIVER = {
    **DRIVER,
    "TELESCOPE_TRACK_MODE": {
        "TRACK_SIDEREAL": True,
        "TRACK_LUNAR": False,
        "TRACK_CUSTOM": False,
    },
}


def _goto(mount, rate: str) -> None:
    """A goto_target command with this track rate."""
    mount._goto_track_rate = rate
    assert mount._goto_target(84.0, 22.0)


def _mode_sends(mount) -> list:
    return [
        c
        for c in mount.client.sent
        if c[1] in ("TELESCOPE_TRACK_MODE", "TELESCOPE_TRACK_RATE")
    ]


def test_tracking_on_sends_the_stored_rate_that_the_mount_does_not_report():
    """Goto the Moon, tracking off, goto a star, tracking on: the mount
    leaves the lunar mode."""
    mount = _mount(driver=LUNAR_DRIVER)
    mount.state = MountControlPhases.MOUNT_TRACKING
    _goto(mount, track_rates.LUNAR)
    assert _mode_sends(mount) == [LUNAR]
    _reload(mount, tracking=False)
    mount.state = MountControlPhases.MOUNT_TRACKING
    mount.client.sent.clear()
    _goto(mount, track_rates.SIDEREAL)
    assert _mode_sends(mount) == []
    assert mount.track_rate == track_rates.SIDEREAL
    mount.state = MountControlPhases.MOUNT_TRACKING
    mount.client.sent.clear()
    _reload(mount, tracking=True)
    assert mount.client.sent == [TRACK_ON, SIDEREAL]
    assert mount.reported_track_rate() == track_rates.SIDEREAL


def test_a_mode_change_outside_pifinder_gets_the_rate_again():
    """A hand controller set the lunar mode: a sidereal goto sends the
    sidereal mode."""
    mount = _mount(driver=LUNAR_DRIVER)
    mount.state = MountControlPhases.MOUNT_TRACKING
    mount.client.props["TELESCOPE_TRACK_MODE"].elements = dict(LUNAR_MODE)
    assert mount.track_rate == track_rates.SIDEREAL
    _goto(mount, track_rates.SIDEREAL)
    assert _mode_sends(mount) == [SIDEREAL]
    # The mount shows the rate now: no second send.
    _goto(mount, track_rates.SIDEREAL)
    assert _mode_sends(mount) == [SIDEREAL]


def test_custom_rates_of_the_body_count_as_its_rate():
    mount = _mount(driver=LUNAR_DRIVER)
    mount.client.props["TELESCOPE_TRACK_MODE"].elements = {
        "TRACK_SIDEREAL": False,
        "TRACK_CUSTOM": True,
    }
    assert mount.reported_track_rate() is None
    mount._body_custom_rate = track_rates.LUNAR
    assert mount.reported_track_rate() == track_rates.LUNAR
    mount.track_rate = track_rates.LUNAR
    mount.state = MountControlPhases.MOUNT_TRACKING
    _goto(mount, track_rates.LUNAR)
    assert _mode_sends(mount) == []


def test_a_mount_without_a_track_mode_always_gets_the_rate():
    mount = _mount(
        driver={k: v for k, v in DRIVER.items() if k != "TELESCOPE_TRACK_MODE"}
    )
    assert mount.reported_track_rate() is None
    mount.apply_track_rate = Mock(return_value=True)
    mount.state = MountControlPhases.MOUNT_TRACKING
    _goto(mount, track_rates.SIDEREAL)
    _goto(mount, track_rates.SIDEREAL)
    assert mount.apply_track_rate.call_count == 2


def test_a_goto_with_tracking_off_stores_the_rate_for_tracking_on():
    mount = _mount(tracking=False, driver=LUNAR_DRIVER)
    mount.state = MountControlPhases.MOUNT_TRACKING
    _goto(mount, track_rates.LUNAR)
    assert _mode_sends(mount) == []
    assert _track_state_sends(mount) == []
    assert mount.track_rate == track_rates.LUNAR
    assert ["MOUNT", "Track rate Lunar"] not in _messages(mount)
    mount.state = MountControlPhases.MOUNT_TRACKING
    assert mount.status_text() == "No tracking Lunar"
    mount.client.sent.clear()
    _reload(mount, tracking=True)
    assert mount.client.sent == [TRACK_ON, LUNAR]
    assert mount.status_text() == "Tracking Lunar"


def test_the_status_has_the_rate_that_the_mount_uses():
    """The rate that the mount reports, else the stored rate. With tracking
    off the stored rate, which tracking on uses."""
    mount = _mount(driver=LUNAR_DRIVER)
    assert mount.mount_status().track_rate == track_rates.SIDEREAL
    # A hand controller set the lunar mode.
    mount.client.props["TELESCOPE_TRACK_MODE"].elements = dict(LUNAR_MODE)
    assert mount.mount_status().track_rate == track_rates.LUNAR
    mount = _mount(tracking=False, driver=LUNAR_DRIVER)
    mount.track_rate = track_rates.SOLAR
    assert mount.mount_status().track_rate == track_rates.SOLAR
    mount = _mount(
        driver={k: v for k, v in DRIVER.items() if k != "TELESCOPE_TRACK_MODE"}
    )
    mount.track_rate = track_rates.LUNAR
    assert mount.mount_status().track_rate == track_rates.LUNAR


def test_custom_rates_wait_for_tracking_on(monkeypatch):
    """A driver without TRACK_LUNAR gets the custom rates of the Moon at
    tracking on, computed at that moment."""
    rates = Mock(return_value=(0.0001, 0.0))
    monkeypatch.setattr(track_rates, "body_rates", rates)
    mount = _mount(tracking=False)
    mount.shared_state.location.return_value = Location(
        lat=50.0, lon=4.0, altitude=0.0, lock=True
    )
    mount.shared_state.datetime.return_value = datetime.datetime.now(
        datetime.timezone.utc
    )
    mount.state = MountControlPhases.MOUNT_TRACKING
    _goto(mount, track_rates.LUNAR)
    assert _mode_sends(mount) == []
    rates.assert_not_called()
    mount.client.sent.clear()
    _reload(mount, tracking=True)
    assert mount.client.sent[:2] == [TRACK_ON, CUSTOM]
    assert mount.client.sent[2][1] == "TELESCOPE_TRACK_RATE"
    assert mount._body_custom_rate == track_rates.LUNAR
    rates.assert_called_once()


def test_a_second_moon_goto_sends_the_custom_rates_again(monkeypatch):
    """The goto ends the custom rates with TRACK_SIDEREAL, but the driver
    replies later. Until then the mode still shows TRACK_CUSTOM, which must
    not count as the lunar rate of the next goto."""
    rates = Mock(return_value=(0.0001, 0.0))
    monkeypatch.setattr(track_rates, "body_rates", rates)
    mount = _mount()
    mount.shared_state.location.return_value = Location(
        lat=50.0, lon=4.0, altitude=0.0, lock=True
    )
    mount.shared_state.datetime.return_value = datetime.datetime.now(
        datetime.timezone.utc
    )
    mount.client.props["TELESCOPE_TRACK_MODE"].elements = {
        "TRACK_SIDEREAL": False,
        "TRACK_CUSTOM": True,
    }
    mount._body_custom_rate = track_rates.LUNAR
    mount._custom_tracking = True
    mount.track_rate = track_rates.LUNAR

    def late_reply(device, name, element, on=True):
        mount.client.sent.append(("switch", name, element))
        return True

    mount.client.set_switch = late_reply
    mount.state = MountControlPhases.MOUNT_TRACKING
    _goto(mount, track_rates.LUNAR)
    assert CUSTOM in mount.client.sent
    assert mount._body_custom_rate == track_rates.LUNAR


def test_no_custom_rate_updates_while_tracking_is_off():
    mount = _mount(tracking=False)
    mount._body_custom_rate = track_rates.LUNAR
    mount._body_rate_time = 0.0
    mount._body_rate_values = Mock(return_value={"TRACK_RATE_RA": 15.0})
    mount.refresh_track_rate()
    mount._body_rate_values.assert_not_called()
    assert mount.client.sent == []


# The fixed track rate: a parked mount, the end of a move, a connect

RATE = "TELESCOPE_TRACK_RATE"
RATE_DRIVER = {
    **DRIVER,
    RATE: {"TRACK_RATE_RA": SIDEREAL_RATE_ARCSEC_S, "TRACK_RATE_DE": 0.0},
    "TELESCOPE_PIER_SIDE": {"PIER_WEST": True, "PIER_EAST": False},
}
SITE = Location(lat=50.0, lon=4.0, altitude=0.0, lock=True)


def _rate_mount(driver=None) -> MountControlIndi:
    """A mount whose driver takes custom track rates."""
    mount = _mount(driver=RATE_DRIVER if driver is None else driver)
    mount.client.props[RATE].perm = "rw"
    mount.state = MountControlPhases.MOUNT_TRACKING
    return mount


def _rate_sends(mount) -> list:
    """The values of each TELESCOPE_TRACK_RATE send."""
    return [c[2] for c in mount.client.sent if c[1] == RATE]


def _command(mount, command: dict) -> None:
    for _step in mount._process_command(command, 1, 0.0):
        pass


def _to_pier(mount, side: str) -> None:
    mount.client.props["TELESCOPE_PIER_SIDE"].elements = {
        "PIER_WEST": side == "PIER_WEST",
        "PIER_EAST": side == "PIER_EAST",
    }


def test_a_fixed_rate_for_a_parked_mount_waits_for_the_unpark():
    mount = _mount(driver=LUNAR_DRIVER)
    mount.state = MountControlPhases.MOUNT_TRACKING
    mount.client.props["TELESCOPE_PARK"].elements = {"PARK": True, "UNPARK": False}
    _command(mount, {"type": "set_track_rate", "rate": track_rates.LUNAR})
    assert mount.client.sent == []
    assert mount.track_rate == track_rates.LUNAR
    # The unpark applies the tracking setting with the stored rate.
    mount.client.props["TELESCOPE_PARK"].elements = {"PARK": False, "UNPARK": True}
    mount.apply_tracking()
    assert LUNAR in mount.client.sent


def test_a_fixed_rate_applies_at_once():
    mount = _mount(driver=LUNAR_DRIVER)
    mount.state = MountControlPhases.MOUNT_TRACKING
    _command(mount, {"type": "set_track_rate", "rate": track_rates.LUNAR})
    assert _mode_sends(mount) == [LUNAR]
    assert mount.track_rate == track_rates.LUNAR


def _move_ends(mount) -> None:
    """The main loop sees the end of a move."""
    mount.slew_active = Mock(return_value=True)
    mount.check_tracking()
    mount.slew_active.return_value = False
    mount.check_tracking()


def test_the_end_of_a_move_sends_the_lunar_rate_again():
    """A driver that goes back to the sidereal mode at a goto gets the
    lunar mode again when the move ends."""
    mount = _mount(driver=LUNAR_DRIVER)
    mount.state = MountControlPhases.MOUNT_TRACKING
    mount.track_rate = track_rates.LUNAR
    _move_ends(mount)
    assert _mode_sends(mount) == [LUNAR]
    # The mount reports the lunar mode now: the next move end sends nothing.
    _move_ends(mount)
    assert _mode_sends(mount) == [LUNAR]


@pytest.mark.parametrize("case", ["sidereal", "tracking off", "parked", "follow"])
def test_the_end_of_a_move_sends_no_rate(case):
    mount = _mount(tracking=case != "tracking off", driver=LUNAR_DRIVER)
    mount.state = MountControlPhases.MOUNT_TRACKING
    mount.track_rate = track_rates.SIDEREAL if case == "sidereal" else track_rates.LUNAR
    if case == "parked":
        mount.client.props["TELESCOPE_PARK"].elements = {
            "PARK": True,
            "UNPARK": False,
        }
    if case == "follow":
        mount._follow = Mock()
    _move_ends(mount)
    assert _mode_sends(mount) == []


@pytest.mark.parametrize(
    "setting, rate",
    [
        (track_rates.LUNAR, track_rates.LUNAR),
        (track_rates.SOLAR, track_rates.SOLAR),
        (track_rates.AUTO, track_rates.SIDEREAL),
        ("unknown", track_rates.SIDEREAL),
    ],
)
def test_a_connect_tracks_at_the_fixed_rate_of_the_setting(setting, rate):
    mount = _mount(driver=LUNAR_DRIVER)
    mount._load_track_rate = lambda: setting
    assert mount.connect_track_rate() == rate
    mount.track_rate = track_rates.SOLAR if rate != track_rates.SOLAR else rate
    mount.init_mount = Mock(return_value=True)
    mount.state = MountControlPhases.MOUNT_INIT_TELESCOPE
    for _step in mount._process_phase(1, 0.0):
        pass
    assert mount.track_rate == rate


@pytest.mark.parametrize(
    "setting, rate",
    [
        (track_rates.LUNAR, track_rates.LUNAR),
        (track_rates.SIDEREAL, track_rates.SIDEREAL),
        (track_rates.AUTO, track_rates.SIDEREAL),
    ],
)
def test_the_track_rate_menu_sends_the_rate_at_once(setting, rate):
    """Auto tracks at the sidereal rate until a goto selects a rate."""
    ui_module = Mock()
    ui_module.config_object.get_option.return_value = setting
    mount_queue: Queue = Queue()
    ui_module.command_queues = {"mountcontrol": mount_queue}
    callbacks.mount_track_rate_changed(ui_module)
    assert mount_queue.get_nowait() == {"type": "set_track_rate", "rate": rate}
    assert mount_queue.empty()


# Custom rates of a body and the pier side


def _body_mount(monkeypatch, store=None) -> MountControlIndi:
    """A mount without TRACK_LUNAR: the Moon needs custom rates. The Moon
    moves 0.0001 degrees a second in RA and 0.0002 in Dec."""
    monkeypatch.setattr(track_rates, "body_rates", Mock(return_value=(1e-4, 2e-4)))
    mount = _rate_mount()
    mount.shared_state.location.return_value = SITE
    mount.shared_state.datetime.return_value = datetime.datetime.now(
        datetime.timezone.utc
    )
    if store is not None:
        mount.rate_signs = RateSigns(store)
        mount.rate_signs.load("Sim")
    return mount


def test_body_rates_use_the_signs_of_the_pier_side(monkeypatch):
    store = RateSignStore()
    store.save("Sim", "PIER_EAST", [1.0, -1.0])
    mount = _body_mount(monkeypatch, store)
    _to_pier(mount, "PIER_EAST")
    assert mount.apply_track_rate(track_rates.LUNAR)
    assert _rate_sends(mount) == [
        {
            "TRACK_RATE_RA": pytest.approx(SIDEREAL_RATE_ARCSEC_S + 0.36),
            "TRACK_RATE_DE": pytest.approx(-0.72),
        }
    ]


def test_a_new_pier_side_sends_the_body_rates_at_once(monkeypatch):
    store = RateSignStore()
    store.save("Sim", "PIER_EAST", [1.0, -1.0])
    mount = _body_mount(monkeypatch, store)
    assert mount.apply_track_rate(track_rates.LUNAR)
    assert _rate_sends(mount)[-1]["TRACK_RATE_DE"] == pytest.approx(0.72)
    mount.client.sent.clear()
    # The same side, and the minute is not over.
    mount.refresh_track_rate()
    assert _rate_sends(mount) == []
    _to_pier(mount, "PIER_EAST")
    mount.refresh_track_rate()
    assert _rate_sends(mount)[-1]["TRACK_RATE_DE"] == pytest.approx(-0.72)


def test_the_rates_of_the_model_replace_the_body_updates(monkeypatch):
    """The minute update of the plain body rate must not overwrite them."""
    mount = _body_mount(monkeypatch)
    assert mount.apply_track_rate(track_rates.LUNAR)
    assert mount.change_target_rates(2e-4, -1e-4, 1e-6)
    mount.client.sent.clear()
    mount._body_rate_time = 0.0
    mount.refresh_track_rate()
    assert _rate_sends(mount) == []
    # The lunar rate without the model updates again.
    assert mount.apply_track_rate(track_rates.LUNAR)
    mount.client.sent.clear()
    mount._body_rate_time = 0.0
    mount.refresh_track_rate()
    assert len(_rate_sends(mount)) == 1


def test_a_follow_step_reads_the_pier_side(monkeypatch):
    """The follow checks the rate signs at each step, also between its
    rate updates."""
    store = RateSignStore()
    store.save("Sim", "PIER_EAST", [1.0, -1.0])
    mount = _body_mount(monkeypatch, store)
    assert mount.set_track_rates(1e-4, 2e-4)
    assert mount.rate_signs.pier == "PIER_WEST"
    _to_pier(mount, "PIER_EAST")
    mount.check_track_rate_signs()
    assert mount.rate_signs.pier == "PIER_EAST"
    assert mount.rate_signs.dec.sign == -1.0
    # Without custom tracking there is nothing to check.
    mount._custom_tracking = False
    _to_pier(mount, "PIER_WEST")
    mount.check_track_rate_signs()
    assert mount.rate_signs.pier == "PIER_EAST"


# Track rates that the driver cannot take


def test_read_only_track_rates_are_refused():
    mount = _rate_mount()
    mount.client.props[RATE].perm = "ro"
    assert not mount.set_track_rates(1e-4, 0.0)
    assert _rate_sends(mount) == []


def test_track_rates_outside_the_driver_limits_are_refused():
    mount = _rate_mount()
    limits = mount.client.props[RATE].number_limits
    limits["TRACK_RATE_RA"] = (-16.0, 16.0, 0.0)
    # Min and max of Dec are the same: no limit.
    limits["TRACK_RATE_DE"] = (0.0, 0.0, 0.0)
    assert mount._set_track_rate_values(17.0, 0.0) is None
    assert _rate_sends(mount) == []
    assert mount._set_track_rate_values(15.5, 400.0) == set()
    assert _rate_sends(mount) == [{"TRACK_RATE_RA": 15.5, "TRACK_RATE_DE": 400.0}]


def test_an_alert_reply_to_the_track_rates_fails_the_next_call():
    mount = _rate_mount()
    rates = mount.client.props[RATE]
    # An Alert from before the first send says nothing about it.
    rates.state = "Alert"
    assert mount._set_track_rate_values(15.5, 0.0) == set()
    # The driver answers with an Alert.
    rates.updates += 1
    assert mount._set_track_rate_values(15.6, 0.0) is None
    assert len(_rate_sends(mount)) == 1
    # The refusal counts once: the next call sends again.
    assert mount._set_track_rate_values(15.6, 0.0) == set()
    assert len(_rate_sends(mount)) == 2
    # An Ok reply is no refusal.
    rates.state = "Ok"
    rates.updates += 1
    assert mount._set_track_rate_values(15.7, 0.0) == set()


def test_a_rate_reversal_waits_for_the_zero_rate():
    """The rate with the opposite sign goes out after the driver took the
    zero rate, or after RATE_ZERO_WAIT_S."""
    mount = _rate_mount()
    rates = mount.client.props[RATE]
    rates.elements["TRACK_RATE_DE"] = 3.6
    waits = []

    def wait_for(predicate, timeout):
        waits.append((list(_rate_sends(mount)), timeout, predicate()))
        rates.updates += 1
        return predicate()

    mount.client.wait_for = wait_for
    assert mount._set_track_rate_values(15.0, -3.6) == {"TRACK_RATE_DE"}
    zero = {"TRACK_RATE_RA": 15.0, "TRACK_RATE_DE": 0.0}
    # The wait starts after the zero rate and ends at the reply to it.
    assert waits == [([zero], control_indi.RATE_ZERO_WAIT_S, False)]
    assert _rate_sends(mount) == [zero, {"TRACK_RATE_RA": 15.0, "TRACK_RATE_DE": -3.6}]


# Drift compensation: a send that fails, and an axis with no drift


def test_a_retry_of_a_drift_correction_does_not_turn_the_axis_back():
    mount = _rate_mount()
    mount.rate_signs.set_pier("PIER_WEST")
    mount._last_drift = (1e-4, 1e-6, 0.0, 0.0)
    sign = mount.rate_signs.ra.sign
    send = mount.client.set_number
    mount.client.set_number = Mock(return_value=False)
    # The drift grew: the RA direction turns, but the send fails.
    assert not mount.adjust_mount_drift_rates(2e-4, 0.0, ra_se=1e-6)
    assert mount.rate_signs.ra.sign == -sign
    mount.client.set_number = send
    assert mount.adjust_mount_drift_rates(2e-4, 0.0, ra_se=1e-6)
    assert mount.rate_signs.ra.sign == -sign


def test_a_retry_of_the_first_drift_correction_starts_from_sidereal():
    """The first send failed after the switch to TRACK_CUSTOM. The rates
    that the driver keeps are not the base of the retry."""
    mount = _rate_mount()
    mount.client.props[RATE].elements = {"TRACK_RATE_RA": 20.0, "TRACK_RATE_DE": 5.0}
    send = mount.client.set_number
    mount.client.set_number = Mock(return_value=False)
    assert not mount.adjust_mount_drift_rates(1e-4, 0.0)
    assert mount._custom_tracking
    mount.client.set_number = send
    assert mount.adjust_mount_drift_rates(1e-4, 0.0)
    sign = mount.rate_signs.ra.sign
    assert _rate_sends(mount)[-1] == {
        "TRACK_RATE_RA": pytest.approx(SIDEREAL_RATE_ARCSEC_S - sign * 0.36),
        "TRACK_RATE_DE": pytest.approx(0.0),
    }
    # The next correction is on top of the rates of the driver.
    mount.client.props[RATE].elements = {"TRACK_RATE_RA": 15.4, "TRACK_RATE_DE": 0.0}
    assert mount.adjust_mount_drift_rates(1e-5, 0.0)
    assert _rate_sends(mount)[-1]["TRACK_RATE_RA"] == pytest.approx(15.4 - sign * 0.036)


def test_an_axis_with_no_drift_keeps_the_drift_of_its_last_correction():
    mount = _rate_mount()
    mount._check_drift_directions(1e-4, 1e-6, 1e-4, 1e-6)
    ra_sign, dec_sign = mount.rate_signs.ra.sign, mount.rate_signs.dec.sign
    # Only Dec has a significant drift in the next window.
    mount._check_drift_directions(0.0, 0.0, 5e-5, 1e-6)
    assert mount._last_drift == (1e-4, 1e-6, 5e-5, 1e-6)
    # The RA drift after its last correction is larger: RA turns.
    mount._check_drift_directions(2e-4, 1e-6, 0.0, 0.0)
    assert mount.rate_signs.ra.sign == -ra_sign
    assert mount.rate_signs.dec.sign == dec_sign


# Steps and the site


@pytest.mark.parametrize("dec, ra_step", [(0.0, 1.0), (60.0, 2.0), (90.0, 1000.0)])
def test_a_step_east_is_an_angle_on_the_sky(dec, ra_step):
    mount = _rate_mount()
    mount.current_ra, mount.current_dec = 10.0, dec
    assert mount.move_mount_manual(MountDirectionsEquatorial.EAST, 1.0)
    target = [c[2] for c in mount.client.sent if c[1] == control_indi.POSITION][-1]
    assert target["RA"] * 15.0 == pytest.approx((10.0 + ra_step) % 360.0)
    assert target["DEC"] == dec


def test_a_longitude_that_rounds_to_360_goes_out_as_0():
    mount = _rate_mount()
    mount.shared_state.location.return_value = Location(
        lat=50.0, lon=-0.00001, altitude=0.0, lock=True
    )
    mount.sync_mount_location_and_time()
    site = [c[2] for c in mount.client.sent if c[1] == "GEOGRAPHIC_COORD"]
    assert site == [{"LAT": 50.0, "LONG": 0.0, "ELEV": 0}]
