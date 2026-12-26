"""The low-battery warnings of the main loop (ADR 0021)."""

import logging
import time
from typing import TYPE_CHECKING, Any, Optional

import PiFinder.i18n  # noqa: F401
import PiFinder.sound as sound
from PiFinder.battery_bq25895 import (
    POLL_INTERVAL as BATTERY_POLL_INTERVAL,
    LowBatteryWarner,
)
from PiFinder.types.sound import Earcon

# Mypy i8n fix
if TYPE_CHECKING:

    def _(a) -> Any:
        return a


logger = logging.getLogger("main")


class BatteryWatch:
    """Advisory low-battery warnings (ADR 0021). UI-only: the shutdown
    trigger lives in the battery monitor and keys on ADC validity,
    never on this estimate.

    Watch the estimated state of charge fall through the advisory
    thresholds. Sampled at the battery monitor's own cadence — it can't
    change faster. Monotonic clock: a backwards GPS/NTP time step must not
    silence the watcher (same reason PlayEarcon stamps monotonic, see
    ADR 0008).
    """

    def __init__(
        self,
        shared_state: Any,
        console: Any,
        menu_manager: Any,
        sound_queue: Any,
        warner: Optional[LowBatteryWarner] = None,
    ) -> None:
        self.shared_state = shared_state
        self.console = console
        self.menu_manager = menu_manager
        self.sound_queue = sound_queue
        self.warner = warner if warner is not None else LowBatteryWarner()
        self.last_watch = 0.0

    def tick(self) -> None:
        if time.monotonic() - self.last_watch < BATTERY_POLL_INTERVAL:
            return
        self.last_watch = time.monotonic()
        battery_state = self.shared_state.battery()
        if battery_state is None:
            return
        warn_pct = self.warner.update(
            battery_state.state_of_charge_pct,
            battery_state.on_external_power,
        )
        if warn_pct is None:
            return
        logger.warning("Low battery: %d%% runtime remaining", warn_pct)
        self.console.write(f"Low battery: {warn_pct}%")
        # NB: keep "%" at the end of the msgid — babel
        # parses "% l"-like sequences as python-format
        # placeholders and then rejects the catalogs.
        self.menu_manager.message(_("Low battery\nat {pct}%").format(pct=warn_pct), 3)
        sound.request(self.sound_queue, Earcon.LOW_BATTERY)
