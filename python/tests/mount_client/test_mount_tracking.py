"""The tracking setting (mount_control_tracking): the INDI switches at a
connect, an unpark, a sync, the end of a slew and a live change, and the
mount phases while tracking is off."""

import json
import time
from pathlib import Path
from queue import Queue
from unittest.mock import Mock

import pytest

from PiFinder.mount_client import indi_drivers

from PiFinder.mount_client import settings as mount_settings
from PiFinder.mount_client.indi_client import IndiProperty
from PiFinder.mount_client.settings import MountSettings
from PiFinder.mount_client.control_indi import MountControlIndi
from PiFinder.mount_client.control import MountControlBase, MountControlPhases
from PiFinder.state import SharedStateObj

pytestmark = pytest.mark.unit

ROOT = Path(__file__).parents[3]

TRACK_ON = ("switch", "TELESCOPE_TRACK_STATE", "TRACK_ON")
TRACK_OFF = ("switch", "TELESCOPE_TRACK_STATE", "TRACK_OFF")
SIDEREAL = ("switch", "TELESCOPE_TRACK_MODE", "TRACK_SIDEREAL")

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

    def wait_for(self, predicate, timeout):
        return predicate()

    def set_switch(self, device, name, element, on=True):
        self.sent.append(("switch", name, element))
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
    settings = MountSettings(True, "Telescope Simulator", tracking=tracking)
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
    assert SIDEREAL in mount.client.sent
    assert _track_state_sends(mount) == [TRACK_ON]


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
    assert mount.client.sent == [SIDEREAL, TRACK_ON]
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
T0 = time.time() + 3600.0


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
