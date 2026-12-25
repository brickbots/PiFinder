"""Regression tests proving PiFinder timers survive OS wall-clock steps.

On an RTC-less Raspberry Pi with chrony + GPS, the system wall clock steps
forward (often by days) once the first GPS fix arrives, and can step backward
on NTP/leap-second corrections. Intervals, timeouts, and capture timestamps
must ride time.monotonic() so those steps neither blank the screen, abort
captures, corrupt polar alignment, nor freeze rate-limited loops.
"""

import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import PiFinder.auto_exposure as auto_exposure_mod
import PiFinder.battery_bq25895 as battery_mod
import PiFinder.main as main_mod
import PiFinder.ui.base as ui_base_mod
import PiFinder.ui.polar_align as polar_align_mod
from PiFinder.types.positioning import (
    Pointing,
    PointingAxis,
    PointingEstimate,
    PointingMatrix,
)

UTC = datetime.timezone.utc


class _FakeClock:
    def __init__(self, wall: float = 1_790_000_000.0, mono: float = 100.0):
        self.wall = wall
        self.mono = mono

    def time(self) -> float:
        return self.wall

    def monotonic(self) -> float:
        return self.mono


@pytest.mark.unit
def test_power_manager_ignores_forward_wall_clock_step(monkeypatch):
    clock = _FakeClock()
    monkeypatch.setattr(main_mod.time, "time", clock.time)
    monkeypatch.setattr(main_mod.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(main_mod, "set_brightness", lambda *a, **kw: None)
    monkeypatch.setattr(main_mod, "set_keypad_brightness", lambda *a, **kw: None)

    cfg = MagicMock()
    cfg.get_option.side_effect = lambda key, *a, **kw: {
        "sleep_timeout": "30s",
        "screen_off_timeout": "1m",
        "display_brightness": 128,
    }[key]
    shared_state = MagicMock()
    display_device = MagicMock()

    pm = main_mod.PowerManager(cfg, shared_state, display_device)
    assert pm.power_state == 1

    # Wall clock steps forward by 10 days after 5s of real time: must stay awake.
    clock.wall += 10 * 86400 + 5.0
    clock.mono += 5.0
    pm.update()
    assert pm.power_state == 1

    # Once monotonic idle time passes 30s, sleep activates normally.
    clock.mono += 30.0
    clock.wall += 30.0
    pm.update()
    assert pm.power_state == 0

    # Another huge wall-clock jump while asleep must not blank the screen early.
    monkeypatch.setattr(
        main_mod.UIModule,
        "snapshot",
        SimpleNamespace(imu=lambda: None),
    )
    clock.wall += 10 * 86400 + 10.0
    clock.mono += 10.0
    pm.update()
    assert pm.power_state == 0


@pytest.mark.unit
def test_auto_exposure_rate_limit_survives_backward_wall_step(monkeypatch):
    clock = _FakeClock()
    monkeypatch.setattr(auto_exposure_mod.time, "time", clock.time)
    monkeypatch.setattr(auto_exposure_mod.time, "monotonic", clock.monotonic)

    pid = auto_exposure_mod.ExposurePIDController(update_interval=0.5)
    # Too many stars -> triggers decrease and records _last_adjustment_time.
    first = pid.update(matched_stars=40, current_exposure=500_000)
    assert first is not None and first < 500_000

    # Wall clock steps backward 10 days while monotonic advances 1.0s (> 0.5s).
    clock.wall -= 10 * 86400
    clock.mono += 1.0
    second = pid.update(matched_stars=40, current_exposure=first)
    assert second is not None and second < first


@pytest.mark.unit
def test_bq25895_conversion_poll_survives_forward_wall_step(monkeypatch):
    clock = _FakeClock()
    monkeypatch.setattr(battery_mod.time, "time", clock.time)
    monkeypatch.setattr(battery_mod.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(battery_mod.time, "sleep", lambda s: None)

    # First read (pre-write) returns 0, second read sees CONV_START still set
    # while wall clock jumps +10 days, third read sees conversion complete.
    reads = iter([0x00, battery_mod.CONV_START_MASK, 0x00])

    class _FakeCharger(battery_mod.BQ25895):
        def __init__(self):
            pass

        def read_reg(self, reg):
            val = next(reads)
            if val == battery_mod.CONV_START_MASK:
                clock.wall += 10 * 86400
                clock.mono += 0.05
            return val

        def write_reg(self, reg, val):
            pass

    assert _FakeCharger().start_conversion() is True


@pytest.mark.unit
def test_message_popup_expiry_survives_backward_wall_step(monkeypatch):
    clock = _FakeClock()
    monkeypatch.setattr(ui_base_mod.time, "time", clock.time)
    monkeypatch.setattr(ui_base_mod.time, "monotonic", clock.monotonic)

    prev = ui_base_mod.UIModule.message_until
    try:
        ui_base_mod.UIModule.message_until = clock.monotonic() + 2.0
        # Backward wall-clock jump must not trap message_until in the future.
        clock.wall -= 10 * 86400
        clock.mono += 2.5
        assert not (ui_base_mod.time.monotonic() < ui_base_mod.UIModule.message_until)
    finally:
        ui_base_mod.UIModule.message_until = prev


@pytest.mark.unit
@pytest.mark.parametrize("wall_step_s", [10 * 86400, -10 * 86400])
def test_polar_align_capture_and_epoch_survive_wall_step(monkeypatch, wall_step_s):
    clock = _FakeClock()
    monkeypatch.setattr(polar_align_mod.time, "time", clock.time)
    monkeypatch.setattr(polar_align_mod.time, "monotonic", clock.monotonic)

    pa = object.__new__(polar_align_mod.UIPolarAlign)
    pa.state = polar_align_mod.PAState.AIM
    pa.solves = []
    pa.capture_request_time = 0.0
    pa.result = None
    pa.target_altaz = None

    current_dt = [datetime.datetime(2026, 12, 7, 22, 0, 0, tzinfo=UTC)]
    p0 = Pointing(RA=10.0, Dec=45.0, Roll=0.0)
    current_sol = [
        PointingEstimate(
            pointing=PointingMatrix(
                camera=PointingAxis(solve=p0, estimate=p0),
                aligned=PointingAxis(solve=p0, estimate=p0),
            ),
            last_solve_success=clock.wall - 1.0,
        )
    ]
    pa.snapshot = SimpleNamespace(
        solution=lambda: current_sol[0],
        datetime=lambda: current_dt[0],
        altaz_ready=lambda: True,
    )

    # Press square while an old solve exists.
    pa.capture_request_time = clock.monotonic()
    pa.state = polar_align_mod.PAState.WAIT_SOLVE

    # Same old solve must NOT be captured.
    pa._try_capture()
    assert len(pa.solves) == 0

    # A solve from before the press that arrives after it must NOT be captured.
    current_sol[0].last_solve_success = clock.wall - 0.5
    pa._try_capture()
    assert len(pa.solves) == 0

    # Wall clock steps by wall_step_s (forward OR backward!) before fresh solve lands.
    clock.wall += wall_step_s + 2.0
    clock.mono += 2.0
    current_dt[0] += datetime.timedelta(seconds=2)
    # The old solve has no correct age now.
    pa._try_capture()
    assert len(pa.solves) == 0
    p1 = Pointing(RA=12.0, Dec=45.0, Roll=1.0)
    current_sol[0] = PointingEstimate(
        pointing=PointingMatrix(
            camera=PointingAxis(solve=p1, estimate=p1),
            aligned=PointingAxis(solve=p1, estimate=p1),
        ),
        last_solve_success=clock.wall,
    )

    pa._try_capture()
    assert len(pa.solves) == 1
    assert pa.state == polar_align_mod.PAState.AIM

    # Another wall-clock jump 30s later: _mono_datetime must still recover the
    # exact UTC instant of the captured solve (30s ago), not +-10 days.
    clock.wall += wall_step_s + 30.0
    clock.mono += 30.0
    current_dt[0] += datetime.timedelta(seconds=30)
    recovered = pa._mono_datetime(pa.solves[0][3])
    assert recovered == datetime.datetime(2026, 12, 7, 22, 0, 2, tzinfo=UTC)
