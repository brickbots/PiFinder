"""
Dataclasses for the Battery (Power & Charging) context.

These types implement the canonical Battery vocabulary
(see ``docs/ax/battery/CONTEXT.md`` and
``docs/adr/0006-battery-read-only-telemetry.md``).

* **Battery voltage** is the canonical, *measured* single-cell terminal
  voltage. Everything else about charge is derived from it.
* **State of charge** (``state_of_charge_pct``) is a coarse 0-100%
  *estimate* off a voltage curve. UI-only, and ``None`` while charging
  (the charger pulls the terminal voltage up, so a percentage would lie).
* **Charge status** is the charger state-machine phase; **power source**
  (``on_external_power``) is whether input power is present. They are
  separate facts — you can be on external power and not charging.

The ``battery_`` prefix is deliberate: it keeps this telemetry clear of
the unrelated sleep/wake ``power_state`` / ``PowerManager`` concept.
"""

from dataclasses import dataclass
from enum import Enum
from typing import Optional


class ChargeStatus(Enum):
    """The charger's reported charge phase (BQ25895 REG0B ``CHRG_STAT``).

    Distinct from whether external power is present — see
    ``BatteryState.on_external_power``.
    """

    NOT_CHARGING = 0
    PRE_CHARGE = 1
    FAST_CHARGING = 2
    CHARGE_DONE = 3


@dataclass
class BatteryState:
    """Published battery telemetry, carried on ``SharedStateObj``
    (``shared_state.battery()`` / ``set_battery()``).

    Read-only for consumers. ``shared_state.battery()`` is ``None`` when
    no charger is present (rev3 hardware / monitor not running) — that
    is distinct from a real ``BatteryState`` with a low
    ``state_of_charge_pct`` (detected, nearly empty).

    Below the **ADC blind floor** (~3.5 V) the BQ25895's one-shot ADC
    conversions stop completing and the result registers read raw 0 —
    each field's *offset* (2.304 V for battery voltage), an artifact, not
    a measurement. Every ADC-derived field is ``None`` then, so no
    consumer can feed the decode artifact into the discharge curve (see
    ADR 0021 and CONTEXT.md "blind vs measured-low"). The status-derived
    fields (``charge_status``, ``on_external_power``) are plain register
    reads and stay trustworthy below the floor.
    """

    battery_voltage: Optional[float]  # V, canonical measured value (REG0E)
    charge_status: ChargeStatus  # from REG0B CHRG_STAT
    on_external_power: bool  # from REG0B PG_STAT (power-good)
    state_of_charge_pct: Optional[int]  # derived; None while charging or blind
    charge_current_ma: Optional[float]  # REG12
    vbus_voltage: Optional[float]  # REG11
    sys_voltage: Optional[float]  # REG0F
    timestamp: float

    @property
    def adc_blind(self) -> bool:
        """True when this poll's ADC conversion returned raw 0 for battery
        voltage — the battery is below the ADC blind floor and every
        ADC-derived field is ``None``. Distinct from *measured low*
        (~3.5 V, still a real reading)."""
        return self.battery_voltage is None


# The result of the startup check of one I2C device (hardware_detect).
CHECK_OK = "OK"  # the device answers with the expected ID
CHECK_ABSENT = "ABSENT"  # no device answers at the address
CHECK_FAULT = "FAULT"  # a bus error, a wrong ID, or no answer in the time limit


@dataclass
class HardwareCapabilities:
    """Startup-detected record of which optional hardware is present on
    this board. Built once by ``hardware_detect`` and published into
    ``SharedStateObj`` (``shared_state.hardware()`` / ``set_hardware()``)
    as the single source of truth for rev-dependent decisions.

    Distinct from ``hardware_platform`` (the ``"Pi"``/``"Fake"`` string).
    """

    has_bq25895: bool = False
    has_buzzer: bool = False  # rev4 passive piezo on PWM ch0 (see Sound context)
    # rev4 board: SSD1333 176x176 display and the buzzer. True when the
    # charger answers or the board is a Compute Module (rev4 is the only
    # PiFinder built on one), so it holds without a battery.
    is_rev4: bool = False
    # The startup check of the BNO055 IMU and the BQ25895 charger: CHECK_OK,
    # CHECK_ABSENT or CHECK_FAULT. None when there was no check (fake
    # hardware).
    imu_check: Optional[str] = None
    charger_check: Optional[str] = None
    # room to grow: other rev-dependent hardware facts go here

    @property
    def imu_usable(self) -> bool:
        """False when the check found no IMU or a bad one. The IMU process
        then does not read the sensor."""
        return self.imu_check in (None, CHECK_OK)

    def degraded_parts(self) -> list[str]:
        """The parts that get a warning after the start. Each PiFinder has
        an IMU, so an absent IMU is a fault. An absent charger is normal
        (rev3, or rev4 without a battery)."""
        parts = []
        if not self.imu_usable:
            parts.append("IMU")
        if self.charger_check == CHECK_FAULT:
            parts.append("BATT")
        return parts
