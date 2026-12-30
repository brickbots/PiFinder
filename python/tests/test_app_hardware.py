"""The hardware selection from the command-line options
(PiFinder.app.hardware)."""

from argparse import Namespace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from PiFinder.app import hardware
from PiFinder.app.hardware import (
    KEYBOARD_CHOICES,
    HardwareSelectionError,
    select_hardware,
)
from PiFinder.types.hardware import HardwareCapabilities

pytestmark = pytest.mark.unit

# Modules that exist only on a Pi, or that probe the hardware.
HARDWARE_ONLY = {
    "PiFinder.camera_pi",
    "PiFinder.keyboard_pi",
    "PiFinder.imu_pi",
    "PiFinder.hardware_detect",
    "PiFinder.sys_utils",
    "rpi_hardware_pwm",
}


def options(**changes) -> Namespace:
    """The defaults of the PiFinder.main options, with `changes`."""
    values = dict(
        fakehardware=False,
        fakebattery=False,
        camera=None,
        gps="pi",
        keyboard="pi",
        display=None,
        record=None,
    )
    values.update(changes)
    return Namespace(**values)


class FakeImporter:
    """Stands in for importlib.import_module. Records each name and gives
    a fake module for it."""

    def __init__(self, capabilities=None, gpsd_changed=False) -> None:
        self.names: list = []
        self.capabilities = capabilities or HardwareCapabilities()
        self.sys_utils = SimpleNamespace(
            check_and_sync_gpsd_config=Mock(return_value=gpsd_changed)
        )
        self.pwm_class = Mock(name="HardwarePWM")

    def __call__(self, name: str):
        self.names.append(name)
        if name == "PiFinder.hardware_detect":
            return SimpleNamespace(detect_capabilities=lambda: self.capabilities)
        if name == "PiFinder.sys_utils":
            return self.sys_utils
        if name == "rpi_hardware_pwm":
            return SimpleNamespace(HardwarePWM=self.pwm_class)
        return SimpleNamespace(__name__=name)


class FakeConfig:
    def __init__(self, **options) -> None:
        self.options = options

    def get_option(self, name, default=None):
        return self.options.get(name, default)


def test_fake_hardware_loads_no_hardware_module():
    importer = FakeImporter()
    profile = select_hardware(
        options(fakehardware=True, keyboard="local"), import_module=importer
    )
    assert profile.platform == "Fake"
    assert profile.display_hardware == "pg_128"
    assert profile.imu.__name__ == "PiFinder.imu_fake"
    assert profile.integrator.__name__ == "PiFinder.integrator"
    assert profile.gps_monitor.__name__ == "PiFinder.gps_fake"
    assert profile.camera.__name__ == "PiFinder.camera_debug"
    # The pygame window reads the keys in the main loop.
    assert profile.keyboard.__name__ == "PiFinder.keyboard_none"
    assert profile.battery is None
    assert profile.keypad_pwm_class is None
    assert profile.capabilities == HardwareCapabilities(
        has_bq25895=False, has_buzzer=True, is_rev4=False
    )
    assert not HARDWARE_ONLY & set(importer.names)


def test_fake_hardware_reads_no_config(monkeypatch):
    monkeypatch.setattr(hardware.config, "Config", Mock(side_effect=AssertionError))
    select_hardware(options(fakehardware=True), import_module=FakeImporter())


def test_the_fake_battery_emulates_rev4():
    importer = FakeImporter()
    profile = select_hardware(
        options(fakehardware=True, fakebattery=True), import_module=importer
    )
    assert profile.battery.__name__ == "PiFinder.battery_fake"
    assert profile.capabilities.has_bq25895
    assert profile.capabilities.is_rev4


def test_the_modules_load_in_the_order_of_the_options():
    importer = FakeImporter()
    select_hardware(
        options(fakehardware=True, fakebattery=True, keyboard="none"),
        import_module=importer,
    )
    assert importer.names == [
        "PiFinder.imu_fake",
        "PiFinder.integrator",
        "PiFinder.gps_fake",
        "PiFinder.battery_fake",
        "PiFinder.camera_debug",
        "PiFinder.keyboard_none",
    ]


def test_a_rev4_pi():
    importer = FakeImporter(
        HardwareCapabilities(has_bq25895=True, has_buzzer=True, is_rev4=True)
    )
    cfg = FakeConfig(gps_type="ublox", gps_baud_rate=115200)
    profile = select_hardware(options(), cfg, import_module=importer)
    assert profile.platform == "Pi"
    assert profile.display_hardware == "ssd1333"
    assert profile.battery.__name__ == "PiFinder.battery_bq25895"
    assert profile.keypad_pwm_class is importer.pwm_class
    assert profile.imu.__name__ == "PiFinder.imu_pi"
    assert profile.gps_monitor.__name__ == "PiFinder.gps_ubx"
    assert profile.camera.__name__ == "PiFinder.camera_pi"
    assert profile.keyboard.__name__ == "PiFinder.keyboard_pi"
    importer.sys_utils.check_and_sync_gpsd_config.assert_called_once_with(115200)


def test_a_rev3_pi_with_gpsd():
    importer = FakeImporter(HardwareCapabilities())
    profile = select_hardware(options(), FakeConfig(), import_module=importer)
    assert profile.display_hardware == "ssd1351"
    assert profile.battery is None
    assert profile.gps_monitor.__name__ == "PiFinder.gps_gpsd"
    importer.sys_utils.check_and_sync_gpsd_config.assert_called_once_with(9600)


def test_the_fake_gps_on_a_pi():
    importer = FakeImporter()
    profile = select_hardware(
        options(gps="fake"), FakeConfig(gps_type="ublox"), import_module=importer
    )
    assert profile.gps_monitor.__name__ == "PiFinder.gps_fake"


def test_a_pi_loads_the_config_when_it_gets_none(monkeypatch):
    cfg = FakeConfig(gps_type="ublox")
    monkeypatch.setattr(hardware.config, "Config", lambda: cfg)
    profile = select_hardware(options(), import_module=FakeImporter())
    assert profile.gps_monitor.__name__ == "PiFinder.gps_ubx"


def test_a_gpsd_sync_fault_only_logs_a_warning(caplog):
    importer = FakeImporter()
    importer.sys_utils.check_and_sync_gpsd_config.side_effect = OSError("no gpsd")
    profile = select_hardware(options(), FakeConfig(), import_module=importer)
    assert profile.gps_monitor.__name__ == "PiFinder.gps_gpsd"
    assert "Could not check/sync GPSD configuration: no gpsd" in caplog.text


def test_a_gpsd_change_is_logged(caplog):
    importer = FakeImporter(gpsd_changed=True)
    caplog.set_level("INFO")
    select_hardware(options(), FakeConfig(), import_module=importer)
    assert "GPSD configuration updated to 9600 baud" in caplog.text


def test_the_display_option_wins():
    profile = select_hardware(
        options(fakehardware=True, display="Headless_176", keyboard="local"),
        import_module=FakeImporter(),
    )
    assert profile.display_hardware == "headless_176"
    # No pygame window: the local keyboard process reads the keys.
    assert profile.keyboard.__name__ == "PiFinder.keyboard_local"


def test_record_needs_the_demo_display_before_a_camera_loads():
    importer = FakeImporter()
    with pytest.raises(HardwareSelectionError, match="--record needs"):
        select_hardware(
            options(fakehardware=True, record="x.mp4"), import_module=importer
        )
    assert "PiFinder.camera_debug" not in importer.names


def test_record_with_the_demo_display():
    profile = select_hardware(
        options(fakehardware=True, record="x.mp4", display="pg_demo_176"),
        import_module=FakeImporter(),
    )
    assert profile.display_hardware == "pg_demo_176"


@pytest.mark.parametrize(
    "camera, module",
    [
        ("pi", "PiFinder.camera_pi"),
        ("PI", "PiFinder.camera_pi"),
        ("debug", "PiFinder.camera_debug"),
        ("none", "PiFinder.camera_none"),
    ],
)
def test_the_camera_option(camera, module):
    profile = select_hardware(
        options(fakehardware=True, camera=camera), import_module=FakeImporter()
    )
    assert profile.camera.__name__ == module


@pytest.mark.parametrize("display", ["pg_128", "pg_320"])
def test_a_pygame_window_reads_the_keys_for_each_keyboard_option(display):
    for keyboard in KEYBOARD_CHOICES:
        profile = select_hardware(
            options(fakehardware=True, display=display, keyboard=keyboard),
            import_module=FakeImporter(),
        )
        assert profile.keyboard.__name__ == "PiFinder.keyboard_none"


@pytest.mark.parametrize("fakehardware", [True, False])
@pytest.mark.parametrize(
    "changes, name",
    [
        ({"camera": "asi"}, "camera"),
        ({"camera": "other"}, "camera"),
        ({"keyboard": "server"}, "keyboard"),
        ({"keyboard": "other"}, "keyboard"),
    ],
)
def test_an_unknown_camera_or_keyboard_fails_before_any_module_loads(
    fakehardware, changes, name
):
    importer = FakeImporter()
    with pytest.raises(HardwareSelectionError, match=f"--{name}"):
        select_hardware(
            options(fakehardware=fakehardware, **changes), import_module=importer
        )
    assert importer.names == []


def test_the_choices_have_a_module():
    assert hardware.CAMERA_CHOICES == ("pi", "debug", "none")
    assert hardware.KEYBOARD_CHOICES == ("pi", "local", "none")


def test_the_real_modules_of_a_development_computer():
    profile = select_hardware(
        options(fakehardware=True, camera="debug", keyboard="none", display="headless")
    )
    assert callable(profile.imu.imu_monitor)
    assert callable(profile.integrator.integrator)
    assert callable(profile.gps_monitor.gps_monitor)
    assert callable(profile.camera.get_images)
    assert callable(profile.keyboard.run_keyboard)
