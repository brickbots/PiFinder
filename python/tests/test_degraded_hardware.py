"""
Unit tests for the warnings and the Status rows of a bad or absent I2C
device (issue brickbots#752): the startup check result becomes a warning
text that names the part, the BATT row, and the IMU row.
"""

import pytest
from PIL import Image, ImageDraw

# Installs the _() gettext builtin the UI modules rely on; must precede ui imports.
import PiFinder.i18n  # noqa: F401

from PiFinder import imu_pi
from PiFinder.displays import get_display
from PiFinder.app.handlers.console import degraded_message
from PiFinder.types.hardware import (
    CHECK_ABSENT,
    CHECK_FAULT,
    CHECK_OK,
    HardwareCapabilities,
)
from PiFinder.ui.status import _charger_row, UIStatus
from PiFinder.ui.ui_utils import SpaceCalculatorFixed

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "console_msg, text",
    [
        ("DEGRADED_OPS IMU", "IMU fault\nCheck Status"),
        ("DEGRADED_OPS BATT", "Battery fault\nCheck Status"),
        ("DEGRADED_OPS", "Degraded\nCheck Status"),
        ("DEGRADED_OPS GPS", "Degraded\nCheck Status"),
    ],
)
def test_the_warning_names_the_part(console_msg, text):
    assert degraded_message(console_msg) == text


@pytest.mark.parametrize(
    "check, row",
    [
        (CHECK_OK, "OK"),
        (CHECK_FAULT, "FAULT"),
        # rev3, or rev4 without a battery: no charger is normal.
        (CHECK_ABSENT, "--"),
        (None, "--"),
    ],
)
def test_batt_row(check, row):
    assert _charger_row(HardwareCapabilities(charger_check=check)) == row


def test_batt_row_without_capabilities():
    assert _charger_row(None) == "--"


@pytest.mark.parametrize("display_hardware", ["headless", "headless_176"])
@pytest.mark.parametrize("value", [CHECK_ABSENT, CHECK_FAULT])
def test_the_check_rows_fit_their_column(display_hardware, value):
    display = get_display(display_hardware)
    status = UIStatus.__new__(UIStatus)
    status.display_class = display
    status.colors = display.colors
    status.fonts = display.fonts
    status.draw = ImageDraw.Draw(Image.new("RGBA", display.resolution), mode="RGBA")
    status.spacecalc = SpaceCalculatorFixed(display.fonts.base.line_length)
    status.value_scrollers = {}
    for key in ("IMU", "BATT"):
        line = status._render_row(key, value)
        assert len(line) <= status.spacecalc.width
        assert key not in status.value_scrollers


class _StopLoop(Exception):
    pass


def test_imu_monitor_does_not_touch_a_bad_sensor(monkeypatch):
    """With use_sensor False the monitor never builds the real IMU and
    sends no second warning; main has sent it."""

    def no_sensor():
        raise AssertionError("the real IMU must not start")

    class Queue:
        def __init__(self):
            self.items = []

        def put(self, item):
            self.items.append(item)

    def stop(*args, **kwargs):
        raise _StopLoop

    console = Queue()
    monkeypatch.setattr(imu_pi, "Imu", no_sensor)
    monkeypatch.setattr(imu_pi.MultiprocLogging, "configurer", lambda q: None)
    monkeypatch.setattr(imu_pi.ImuFake, "update", stop)
    with pytest.raises(_StopLoop):
        imu_pi.imu_monitor(None, console, None, use_sensor=False)
    assert console.items == []


def test_imu_monitor_runtime_init_failure_updates_hardware_fault(monkeypatch):
    """If the startup I2C probe passed (CHECK_OK) but Imu() fails at runtime,
    imu_monitor updates hardware.imu_check to CHECK_FAULT so Status shows
    FAULT instead of '--'."""

    def broken_imu():
        raise RuntimeError("BNO055 mode switch failed")

    class FakeSharedState:
        def __init__(self, hw):
            self._hw = hw

        def hardware(self):
            return self._hw

        def set_hardware(self, hw):
            self._hw = hw

    class Queue:
        def __init__(self):
            self.items = []

        def put(self, item):
            self.items.append(item)

    def stop(*args, **kwargs):
        raise _StopLoop

    initial = HardwareCapabilities(
        has_bq25895=True,
        has_buzzer=True,
        is_rev4=True,
        imu_check=CHECK_OK,
        charger_check=CHECK_OK,
    )
    shared_state = FakeSharedState(initial)
    console = Queue()
    monkeypatch.setattr(imu_pi, "Imu", broken_imu)
    monkeypatch.setattr(imu_pi.MultiprocLogging, "configurer", lambda q: None)
    monkeypatch.setattr(imu_pi.ImuFake, "update", stop)

    with pytest.raises(_StopLoop):
        imu_pi.imu_monitor(shared_state, console, None, use_sensor=True)

    assert "DEGRADED_OPS IMU" in console.items
    updated = shared_state.hardware()
    assert updated.imu_check == CHECK_FAULT
    assert updated.imu_usable is False
    assert updated.charger_check == CHECK_OK
    assert updated.has_bq25895 is True
    assert updated.is_rev4 is True
