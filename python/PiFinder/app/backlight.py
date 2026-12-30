"""The display brightness and the keypad backlight."""

import logging
from typing import Any, Callable, Optional

logger = logging.getLogger("main")

# The keypad backlight PWM: channel 1 of rpi_hardware_pwm.
KEYPAD_PWM_CHANNEL = 1
KEYPAD_PWM_HZ = 120

# The keypad option "keypad_brightness" -> factor on the display level.
KEYPAD_OFFSETS = {
    "+3": 2,
    "+2": 1.6,
    "+1": 1.3,
    "0": 1,
    "-1": 0.75,
    "-2": 0.5,
    "-3": 0.25,
    "-4": 0.13,
    "Off": 0,
}

MAX_LEVEL = 255


class Backlight:
    """The display device, the keypad PWM and the brightness level.

    `level` is the display brightness that the user set (0-255). The power
    manager dims the display below it while the PiFinder sleeps, and does
    not change it.
    """

    def __init__(
        self,
        display_device: Any,
        keypad_pwm_class: Optional[Callable[..., Any]] = None,
    ) -> None:
        """`keypad_pwm_class` is HardwarePWM on a Pi, and None on fake
        hardware. With None there is no keypad PWM."""
        self.display_device = display_device
        self.level: int = 0
        self.keypad_pwm: Optional[Any] = None
        if keypad_pwm_class is not None:
            self.keypad_pwm = keypad_pwm_class(
                pwm_channel=KEYPAD_PWM_CHANNEL, hz=KEYPAD_PWM_HZ
            )
            self.keypad_pwm.start(0)

    def set_keypad_brightness(self, percentage: float) -> None:
        """Keypad brightness between 0-100. The effective range seems 0-12."""
        if percentage < 0 or percentage > 100:
            logger.error("Invalid percentage for keypad brightness")
            percentage = max(0, min(100, percentage))
        if self.keypad_pwm:
            self.keypad_pwm.change_duty_cycle(percentage)

    def set_brightness(self, level: int, cfg: Any) -> None:
        """Sets the display brightness (0-255) and the keypad brightness
        that goes with it. `level` does not become the user level."""
        self.display_device.set_brightness(level)

        if self.keypad_pwm:
            keypad_brightness = cfg.get_option("keypad_brightness")
            self.set_keypad_brightness(level * 0.05 * KEYPAD_OFFSETS[keypad_brightness])

    def apply(self, cfg: Any) -> None:
        """Sets the display and the keypad to the user level."""
        self.set_brightness(self.level, cfg)

    @staticmethod
    def step(level: int, up: bool) -> int:
        """The next user level for the ALT_PLUS (up) or ALT_MINUS key: up
        by 20% (at least 2), down by 10% (at least 1), in 0-255."""
        if up:
            adjust = int(level * 0.2)
            if adjust < 2:
                adjust = 2
            level += adjust
            if level > MAX_LEVEL:
                level = MAX_LEVEL
        else:
            adjust = int(level * 0.1)
            if adjust < 1:
                adjust = 1
            level -= adjust
            if level < 0:
                level = 0
        return level
