"""Power management of the main process: sleep, wake and screen off."""

import time
from typing import Any, Callable, Optional

from PiFinder.app.backlight import Backlight
from PiFinder.types.mount import keeps_awake


def must_stay_awake(menu_manager: Any, snapshot: Any) -> bool:
    """True while the screen on top or a mount follow must keep the
    PiFinder awake. A key press that wakes the PiFinder does nothing else,
    so a sleep during a follow would lose the "I see it" press at the meet
    point."""
    return menu_manager.keep_awake() or keeps_awake(snapshot.mount_status())


class PowerManager:
    """Sleep, wake and screen off of the PiFinder.

    `read_imu` gives the IMU reading of the current frame (an object with
    `moving`), or None.
    """

    def __init__(
        self,
        cfg: Any,
        shared_state: Any,
        backlight: Backlight,
        read_imu: Callable[[], Any],
    ) -> None:
        self.cfg = cfg
        self.shared_state = shared_state
        self.backlight = backlight
        self.read_imu = read_imu
        self.last_activity = time.monotonic()
        self.sleep_start_time: Optional[float] = None
        self.screen_off_start_time: Optional[float] = None
        # This class is the only writer of the shared power state, so it
        # keeps the value itself and never reads it back.
        self.power_state = 1

    def register_activity(self):
        """
        Resets idle counter, wakes up systems if needed
        returns True if activity caused wakeup
        """
        self.last_activity = time.monotonic()

        # power states
        # -1 = Screen off
        #  0 = Sleep
        #  1 = Wake
        if self.power_state < 1:
            # wake up
            self.wake_up()
            return True

        return False

    def wake_up(self):
        """
        Do all the wakeup things
        """
        self.last_activity = time.monotonic()
        self.sleep_start_time = None
        self.screen_off_start_time = None
        self.power_state = 1
        self.shared_state.set_power_state(1)
        self.wake_screen()

    def go_to_sleep(self):
        """
        Do all the sleep things
        """
        self.power_state = 0
        self.shared_state.set_power_state(0)
        self.sleep_start_time = time.monotonic()
        self.sleep_screen()

    def update(self, keep_awake: bool = False):
        """
        Check IMU for activity
        go to sleep if needed
        if asleep, Introduce wait state

        keep_awake: the screen on top (e.g. upgrade progress) must not dim.
        """
        if keep_awake or self.get_sleep_timeout() <= 0:
            # Disabled, or held awake
            self.register_activity()
            return

        if self.power_state > 0:
            # We are awake, should we sleep?
            if time.monotonic() - self.last_activity > self.get_sleep_timeout():
                self.go_to_sleep()

        elif self.power_state == 0:
            # We are asleep, should we wake up or go to screen off?
            _imu = self.read_imu()
            if _imu:
                if _imu.moving:
                    self.wake_up()
                    return

            # Check if we should turn screen off
            screen_off_timeout = self.get_screen_off_timeout()
            if (
                screen_off_timeout > 0
                and self.sleep_start_time is not None
                and time.monotonic() - self.sleep_start_time > screen_off_timeout
            ):
                self.screen_off()

        # Screen off mode: LED heartbeat, longer sleep
        if self.power_state == -1:
            _imu = self.read_imu()
            if _imu and _imu.moving:
                self.wake_up()
                return
            self.update_heartbeat()
            time.sleep(1.0)
            return

        # should we pause execution for a bit?
        if self.power_state < 1:
            time.sleep(0.2)

    def get_sleep_timeout(self):
        """
        returns the sleep timeout amount
        """
        sleep_timeout_option = self.cfg.get_option("sleep_timeout")
        sleep_timeout = {
            "Off": -1,
            "10s": 10,
            "20s": 20,
            "30s": 30,
            "1m": 60,
            "2m": 120,
        }[sleep_timeout_option]
        return sleep_timeout

    def get_screen_off_timeout(self):
        """
        returns the screen off timeout amount
        """
        screen_off_option = self.cfg.get_option("screen_off_timeout")
        screen_off = {
            "Off": -1,
            "30s": 30,
            "1m": 60,
            "10m": 600,
            "30m": 1800,
        }[screen_off_option]
        return screen_off

    def wake_screen(self) -> None:
        screen_brightness = self.cfg.get_option("display_brightness")
        self.backlight.set_brightness(screen_brightness, self.cfg)
        self.backlight.display_device.device.show()

    def sleep_screen(self):
        screen_brightness = self.cfg.get_option("display_brightness")
        self.backlight.set_brightness(int(screen_brightness / 4), self.cfg)
        self.backlight.display_device.device.show()

    def screen_off(self):
        """Completely blank screen and turn off LEDs"""
        self.power_state = -1
        self.shared_state.set_power_state(-1)
        self.screen_off_start_time = time.monotonic()
        self.backlight.display_device.device.hide()
        self.backlight.set_keypad_brightness(0)

    def update_heartbeat(self):
        """Pulse all LEDs briefly every hour"""
        if self.screen_off_start_time is None:
            return
        seconds_into_hour = (time.monotonic() - self.screen_off_start_time) % 3600
        if seconds_into_hour < 0.5:
            self.backlight.set_keypad_brightness(2)
        else:
            self.backlight.set_keypad_brightness(0)
