"""The Mount Type setting (Alt/Az or Equatorial) and the stop of a mount that
goes to wrong places."""

import re
from dataclasses import replace
from queue import Queue
from unittest.mock import Mock

import pytest

from PiFinder.mount_client import indi_drivers, settings
from PiFinder.mount_client import pointing_model as pm
from PiFinder.mount_client.control import MountControlPhases
from PiFinder.mount_client.control_indi import MountControlIndi
from PiFinder.mount_client.goto_guard import FAR, WORSE, GotoGuard
from PiFinder.mount_client.report import report_sections
from PiFinder.mount_client.settings import MountSettings
from PiFinder.state import SharedStateObj
from PiFinder.types.mount import BUILD_FAILED, MountInfo
from PiFinder.ui import callbacks
from tests.mount_client.test_pointing_model_build import (
    TRUTH,
    FakeMount,
    _build,
    _run,
    _sky,
    _warnings,
)

pytestmark = pytest.mark.unit

ALTAZ, EQUATORIAL = indi_drivers.SETUPS

DRIVERS_XML = """<driversList><devGroup group="Telescopes">
  <device label="LX200 OnStep" manufacturer="OnStep">
    <driver name="LX200 OnStep">indi_lx200_OnStep</driver></device>
  <device label="Skywatcher Alt-Az" manufacturer="SkyWatcher">
    <driver name="Skywatcher Alt-Az">indi_skywatcherAltAzMount</driver></device>
  <device label="AZ-GTi Alt-Az WiFi" manufacturer="SkyWatcher">
    <driver name="Skywatcher Alt-Az">indi_skywatcherAltAzMount</driver></device>
  <device label="AZ-GTi Equatorial WiFi" manufacturer="SkyWatcher">
    <driver name="AZ-GTi">indi_azgti_telescope</driver></device>
  <device label="EQMod Mount" manufacturer="SkyWatcher">
    <driver name="EQMod Mount">indi_eqmod_telescope</driver></device>
  <device label="Wave 150i" manufacturer="SkyWatcher">
    <driver name="EQMod Mount">indi_eqmod_telescope</driver></device>
</devGroup></driversList>
"""


@pytest.fixture
def drivers(tmp_path, monkeypatch):
    (tmp_path / "drivers.xml").write_text(DRIVERS_XML)
    monkeypatch.setenv("INDI_DATA_DIR", str(tmp_path))


# The driver


@pytest.mark.parametrize(
    "label, setup, driver, device",
    [
        ("Wave 150i", ALTAZ, "indi_skywatcherAltAzMount", "Skywatcher Alt-Az"),
        ("Wave 150i", EQUATORIAL, "indi_eqmod_telescope", "EQMod Mount"),
        ("AZ-GTi Alt-Az WiFi", ALTAZ, "indi_skywatcherAltAzMount", "Skywatcher Alt-Az"),
        ("AZ-GTi Alt-Az WiFi", EQUATORIAL, "indi_eqmod_telescope", "EQMod Mount"),
        ("AZ-GTi Equatorial WiFi", EQUATORIAL, "indi_azgti_telescope", "AZ-GTi"),
        (
            "AZ-GTi Equatorial WiFi",
            ALTAZ,
            "indi_skywatcherAltAzMount",
            "Skywatcher Alt-Az",
        ),
        ("LX200 OnStep", ALTAZ, "indi_lx200_OnStep", "LX200 OnStep"),
        ("LX200 OnStep", EQUATORIAL, "indi_lx200_OnStep", "LX200 OnStep"),
    ],
)
def test_the_setup_selects_the_driver(drivers, label, setup, driver, device):
    model = indi_drivers.find_model(label)
    used = indi_drivers.model_for_setup(model, setup)
    assert (used.label, used.driver, used.device_name) == (label, driver, device)


def test_no_installed_driver_for_the_setup(tmp_path, monkeypatch):
    lines = DRIVERS_XML.replace("indi_skywatcherAltAzMount", "indi_other")
    (tmp_path / "drivers.xml").write_text(lines)
    monkeypatch.setenv("INDI_DATA_DIR", str(tmp_path))
    model = indi_drivers.find_model("Wave 150i")
    assert indi_drivers.model_for_setup(model, ALTAZ) is None
    assert indi_drivers.model_for_setup(model, EQUATORIAL) == model


# The connect


def _indi(model, setup) -> MountControlIndi:
    state = Mock(spec=SharedStateObj)
    state.location.return_value = state.datetime.return_value = None
    mount_settings = MountSettings(True, model, setup=setup)
    return MountControlIndi(Queue(), Queue(), state, None, mount_settings)


@pytest.mark.parametrize("setup", ["", "sideways"])
def test_the_mount_does_not_connect_without_a_setup(drivers, monkeypatch, setup):
    start = Mock()
    monkeypatch.setattr(indi_drivers, "start_driver", start)
    mount = _indi("Wave 150i", setup)
    mount.state = MountControlPhases.MOUNT_INIT_TELESCOPE
    mount.disconnect_mount = Mock(return_value=True)
    _run(mount._process_phase(retry_count=3, delay=0.0))
    start.assert_not_called()
    # One warning, and no more tries.
    assert _warnings(mount) == ["Select\nMount Type"]
    assert mount.state == MountControlPhases.MOUNT_UNKNOWN


def test_the_connect_starts_the_driver_of_the_setup(drivers, monkeypatch):
    start = Mock(return_value=False)
    monkeypatch.setattr(indi_drivers, "start_driver", start)
    assert not _indi("Wave 150i", ALTAZ).init_mount()
    assert start.call_args.args[0].driver == "indi_skywatcherAltAzMount"


def test_another_setup_stops_the_driver_and_connects_again(monkeypatch):
    stop = Mock()
    monkeypatch.setattr(indi_drivers, "stop_driver", stop)
    mount = _indi("Wave 150i", EQUATORIAL)
    mount.disconnect_mount = Mock(return_value=True)
    mount._load_settings = lambda: replace(mount.settings, setup=ALTAZ)
    key = mount.model_key()
    mount.reload_settings()
    stop.assert_called_once()
    assert mount.is_altaz()
    assert mount.state == MountControlPhases.MOUNT_INIT_TELESCOPE
    # Each setup has its own stored model and directions.
    assert mount.model_key() != key


# The settings


def test_a_preset_keeps_the_setup_only_for_the_same_mount():
    mine = MountSettings(True, "Wave 150i", setup=ALTAZ)
    assert settings.Preset("A", "Wave 150i", "wifi").apply(mine).setup == ALTAZ
    assert settings.Preset("B", "LX200 OnStep", "wifi").apply(mine).setup == ""
    own = settings.Preset("C", "LX200 OnStep", "wifi", setup=EQUATORIAL)
    assert own.apply(mine).setup == EQUATORIAL


class Config(dict):
    def get_option(self, option, default=None):
        return self.get(option, default)

    def set_option(self, option, value):
        self[option] = value


def _module(answered=False, mount_type="Alt/Az", **options):
    config = Config({f"mount_control{k}": v for k, v in options.items()})
    config.update({"mount_type": mount_type, "mount_type_answered": answered})
    queue: Queue = Queue()
    return Mock(config_object=config, command_queues={"mountcontrol": queue}), queue


def test_a_new_mount_opens_the_question():
    module, queue = _module(True, **{"": True, "_model": "Wave 150i"})
    callbacks.mount_selected(module)
    assert MountSettings.from_config(module.config_object).type_missing
    module.jump_to_label.assert_called_once_with("mount_type")
    assert queue.get_nowait() == {"type": "reload_config"}


def test_a_nexus_uses_its_own_wifi():
    module, _queue = _module(**{"": True, "_model": indi_drivers.NEXUS})
    callbacks.mount_selected(module)
    assert module.config_object["mount_control_connection"] == "wifi"
    assert module.config_object["mount_control_address"] == "10.0.0.1:4060"


@pytest.mark.parametrize(
    "enabled, model, setup, asks",
    [
        (True, "Wave 150i", "", True),
        (True, "Wave 150i", ALTAZ, False),
        (True, "", "", False),
        (False, "Wave 150i", "", False),
    ],
)
def test_turning_on_and_reconnect_ask_for_a_missing_setup(enabled, model, setup, asks):
    options = {"": enabled, "_model": model}
    module, _queue = _module(bool(setup), **options)
    callbacks.mount_turned_on(module)
    assert module.jump_to_label.called is asks
    module, queue = _module(bool(setup), **options)
    callbacks.mount_reconnect(module)
    assert module.jump_to_label.called is asks
    assert queue.empty() is asks


@pytest.mark.parametrize("mount_type, setup", [("Alt/Az", ALTAZ), ("EQ", EQUATORIAL)])
def test_the_answer_connects_the_mount(mount_type, setup):
    module, queue = _module(mount_type=mount_type, **{"": True, "_model": "Wave 150i"})
    assert MountSettings.from_config(module.config_object).setup == ""
    callbacks.mount_type_selected(module)
    assert MountSettings.from_config(module.config_object).setup == setup
    assert queue.get_nowait() == {"type": "reload_config"}


@pytest.mark.parametrize("setup, mount_type", [(ALTAZ, "Alt/Az"), (EQUATORIAL, "EQ")])
def test_the_options_hold_one_type(setup, mount_type):
    options = MountSettings(True, "Wave 150i", setup=setup).options()
    assert options["mount_type"] == mount_type
    assert MountSettings.from_config(Config(options)).setup == setup


def test_the_options_without_an_answer_keep_the_push_to_type():
    options = MountSettings(True, "Wave 150i").options()
    assert options["mount_type_answered"] is False
    assert "mount_type" not in options


# The stop


def test_the_first_slew_can_end_far_from_the_target():
    guard = GotoGuard()
    assert not guard.fault(40.0)
    assert not guard.fault(0.2)
    guard.new_target()
    assert not guard.fault(9.0)
    guard.new_target()
    assert guard.fault(11.0) == FAR
    # The next goto starts again.
    guard.new_target()
    assert not guard.fault(11.0)


def test_a_refine_round_must_not_make_it_worse():
    guard = GotoGuard()
    assert not guard.fault(2.0)
    assert guard.fault(3.1) == WORSE


def test_a_touch_of_the_eyepiece_does_not_stop_the_refine():
    guard = GotoGuard()
    assert not guard.fault(0.02)
    assert not guard.fault(0.25)
    assert not guard.fault(0.02)


def _goto(mount, az, alt, passes=12) -> None:
    ra, dec = _sky(mount, az, alt)
    _run(mount._process_command({"type": "goto_target", "ra": ra, "dec": dec}))
    for _i in range(passes):
        _run(mount._process_phase(retry_count=1, delay=0.0))


class AstrayMount(FakeMount):
    """After ``good`` gotos, each goto ends 40° of azimuth beside its place."""

    def __init__(self, good: int):
        super().__init__()
        self.good = good

    def move_mount_to_target(self, ra, dec):
        if len(self.gotos) >= self.good:
            self.truth = self.truth.shifted((40.0, 0.0))
        return super().move_mount_to_target(ra, dec)


def test_a_goto_to_a_wrong_place_stops():
    mount = AstrayMount(good=100)
    _goto(mount, 60.0, 30.0)
    assert _warnings(mount) == []
    mount.good = 0
    before = len(mount.gotos)
    _goto(mount, 150.0, 50.0)
    # No refine round after the first slew.
    assert len(mount.gotos) == before + 1
    (warning,) = _warnings(mount)
    assert re.fullmatch(r"Goto ended \d+°\noff target\nMount Type OK\?", warning)
    assert "Mount Type is Alt/Az. Is that correct?" in mount._fault_detail
    assert mount.state == MountControlPhases.MOUNT_TRACKING


def test_a_build_with_a_goto_to_a_wrong_place_stops():
    mount = AstrayMount(good=2)
    _build(mount)
    assert len(mount.gotos) == 3
    (warning,) = _warnings(mount)
    assert re.fullmatch(r"Goto ended \d+°\noff target\nMount Type OK\?", warning)
    assert mount._build_result == BUILD_FAILED
    assert mount._build_reason == "Mount Type OK?"
    assert mount.state == MountControlPhases.MOUNT_TRACKING


def test_the_correct_setup_gives_no_stop():
    for truth, kind in (
        (TRUTH, "ALTAZ"),
        (pm.PointingModel(False, 35.0, 2.0, 1.2, -0.7, 0.6), "EQ_FORK"),
    ):
        mount = FakeMount(truth, kind)
        mount.move_mount_to_target(*_sky(mount, 200.0, 40.0))
        for place in ((60.0, 30.0), (150.0, 65.0), (300.0, 45.0), (20.0, 40.0)):
            _goto(mount, *place)
        assert _warnings(mount) == []


def test_the_messages_show_the_distance_from_the_target():
    mount = FakeMount()
    mount._warn_wrong_place(WORSE, 2.94)
    mount._warn_wrong_place(FAR, 24.0)
    assert _warnings(mount) == [
        "Correction made\nit 2.9° worse\nMount Type OK?",
        "Goto ended 24°\noff target\nMount Type OK?",
    ]
    # Another fault has no longer text.
    assert mount._fault_detail
    mount.warn("Goto failed!")
    assert mount._fault_detail == ""


def test_the_status_page_explains_the_fault():
    mount = FakeMount()
    mount._warn_wrong_place(WORSE, 2.9)
    info = MountInfo(fault_detail=mount._fault_detail)
    (section,) = [
        s
        for s in report_sections(
            mount.mount_status(), info, MountSettings(True, "Wave 150i")
        )
        if s.header == "Faults"
    ]
    assert section.rows == [
        (
            "",
            "The correction made it 2.9° worse. PiFinder stopped its corrections. "
            "Mount Type is Alt/Az. Is that correct? If yes, check the clutches "
            "and start the goto again.",
        )
    ]
