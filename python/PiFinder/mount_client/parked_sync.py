"""A correction of the altitude of a mount with the SkyWatcher alt-az driver
of INDI.

This driver takes the place of the telescope at power on as azimuth 0 and
altitude 0. A normal sync gives the driver an alignment point. One point turns
the sky map, so it can correct the azimuth only. Most telescopes are not level
at power on, and with a wrong altitude the driver calculates wrong track rates.

A sync of a parked mount is different. The driver then makes no point. It
calculates the zero point of each motor again:

    new zero point = start position of the motor - angle of the sync

The mount does not move for this: its present place is the park position for a
moment.

The parked sync is not for the azimuth. The driver uses 0 to 360 degrees there,
and with some zero points it turns the long way around in the next goto."""

import logging
import math
from typing import Callable, Optional

from PiFinder.mount_client.indi_client import IndiClient

logger = logging.getLogger("MountControl.Indi")

POSITION = "EQUATORIAL_EOD_COORD"
PARK = "TELESCOPE_PARK"
PARK_OPTION = "TELESCOPE_PARK_OPTION"
PARK_POSITION = "TELESCOPE_PARK_POSITION"
ENCODER = "AXIS2_ENCODER_VALUES"
# The start position of the motor in the driver. A motor that has another one
# shows it after the first sync.
MOTOR_START = float(0x800000)
# The largest error of the new zero point.
ZERO_ERROR_DEG = 0.05
# The azimuth of the sync. Near 0, a small clock error of the driver changes
# it to 360.
SYNC_AZ_DEG = 5.0
# The sync angle is at most this. At the zenith, a small clock error of the
# driver gives any azimuth.
MAX_ALT_DEG = 89.8
# A larger angle than MAX_ALT_DEG by up to this uses MAX_ALT_DEG. The rest
# stays as an error of the altitude. The SynScan app sets its zero 90 degrees
# from the one of the driver, so the angle can be 90 degrees and a little more.
OVER_ALT_DEG = 1.2
# Time for the driver to do one step. It reads the mount each second.
STEP_WAIT_S = 5.0

ToRaDec = Callable[[float, float], tuple[float, float]]


class ParkedSync:
    """The parked sync of one mount."""

    def __init__(self, client: IndiClient, device: str):
        self._client = client
        self._device = device

    def available(self) -> bool:
        """True when the driver has all that this sync needs."""
        return self._zero() is not None and all(
            self._client.get_property(self._device, name) is not None
            for name in (PARK, PARK_OPTION, PARK_POSITION)
        )

    def raise_altitude(self, by_deg: float, to_radec: ToRaDec) -> bool:
        """Add this angle to the altitude that the mount reports. The azimuth
        gets another zero point too. ``to_radec`` gives the RA and Dec (JNow
        degrees) of an azimuth and an altitude at this time. The mount must
        stand still. It does not track after this."""
        park_position = self._client.get_property(self._device, PARK_POSITION)
        try:
            return self._park_here() and self._move_zero(by_deg, to_radec)
        finally:
            # The driver writes the park position to its file at UNPARK.
            if park_position is not None:
                self._client.set_number(
                    self._device,
                    PARK_POSITION,
                    {k: float(v) for k, v in park_position.elements.items()},
                )
            self._unpark()

    def _park_here(self) -> bool:
        return self._command(PARK_OPTION, "PARK_CURRENT") and self._command(
            PARK, "PARK"
        )

    def _unpark(self) -> None:
        if not self._command(PARK, "UNPARK", ("Ok", "Idle")):
            logger.error("The mount stays parked after the sync")

    def _command(
        self, name: str, element: str, good: tuple[str, ...] = ("Ok",)
    ) -> bool:
        """Set a switch and wait for the end of the command."""

        def state() -> tuple[int, str]:
            prop = self._client.get_property(self._device, name)
            return (prop.updates, prop.state) if prop is not None else (0, "")

        before = state()[0]

        def ended() -> bool:
            updates, now = state()
            return updates != before and now != "Busy"

        if (
            self._client.set_switch(self._device, name, element)
            and self._client.wait_for(ended, STEP_WAIT_S)
            and state()[1] in good
        ):
            return True
        logger.warning("The mount did not do %s", element)
        return False

    def _move_zero(self, by_deg: float, to_radec: ToRaDec) -> bool:
        first = self._zero()
        assert first is not None
        start = 0.0
        goal = first - by_deg

        def error() -> float:
            zero = self._zero()
            return math.inf if zero is None else zero - goal

        for _try in range(2):
            exact = start - (first - by_deg)
            alt = max(-MAX_ALT_DEG, min(MAX_ALT_DEG, exact))
            if abs(exact - alt) > OVER_ALT_DEG:
                logger.warning("The altitude is %.1f degrees off: no sync", by_deg)
                return False
            goal = start - alt
            if not self._sync(*to_radec(SYNC_AZ_DEG, alt)):
                return False
            if self._client.wait_for(
                lambda: abs(error()) < ZERO_ERROR_DEG, STEP_WAIT_S
            ):
                return True
            if self._zero() in (None, first):
                break
            start += error()
        logger.warning("The altitude of the mount is not correct after the sync")
        return False

    def _sync(self, ra_deg: float, dec_deg: float) -> bool:
        client, device = self._client, self._device
        if not client.set_switch(device, "ON_COORD_SET", "SYNC"):
            return False
        sent = client.set_number(
            device, POSITION, {"RA": ra_deg / 15.0, "DEC": dec_deg}
        )
        # Back to goto-and-track for the next coordinate send.
        return client.set_switch(device, "ON_COORD_SET", "TRACK") and sent

    def _zero(self) -> Optional[float]:
        """The zero point of the altitude motor, in degrees from MOTOR_START."""
        prop = self._client.get_property(self._device, ENCODER)
        if prop is None:
            return None
        raw, offset, steps = (
            prop.elements.get(name)
            for name in (
                "RAW_MICROSTEPS",
                "OFFSET_FROM_INITIAL",
                "MICROSTEPS_PER_ARCSEC",
            )
        )
        if (
            not isinstance(raw, float)
            or not isinstance(offset, float)
            or not isinstance(steps, float)
            or steps <= 0.0
        ):
            return None
        return (raw - offset - MOTOR_START) / (steps * 3600.0)
