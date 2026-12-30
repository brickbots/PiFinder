"""The held move of an alt-az mount: sky directions as axis directions.

The INDI motion switches move an alt-az mount in altitude and azimuth.
``axis_directions`` gives the axes, and their speeds, that move the telescope
closest to a sky direction.

The drivers do not agree on the direction of the switches: the east switch
raises the azimuth of some mounts and lowers it on others, and the north
switch can lower the altitude. ``MotionSigns`` keeps one sign for each axis.
The mount learns the signs from the motion (see
MountControlIndi.check_motion_direction), and a confirmed sign goes to a
JSON file, for each mount model: {"<model>": {"ALTAZ": [alt, az]}}.
"""

import logging
import math
from typing import Iterable, Optional

from PiFinder.mount_client.pointing_model import Frame, wrap180
from PiFinder.mount_client.rate_signs import AxisSign, RateSignStore

logger = logging.getLogger("MountControl.MotionSigns")

FILE_NAME = "mount_motion_signs.json"
STORE_KEY = "ALTAZ"
# The sign of the north switch in altitude and of the east switch in
# azimuth. The OnStep, Celestron and simulator drivers lower the azimuth
# with the east switch.
DEFAULT_ALT_SIGN = 1.0
DEFAULT_AZ_SIGN = -1.0

# The altitude and azimuth directions that the two switches can make.
_DIRECTIONS = [(alt, az) for alt in (-1, 0, 1) for az in (-1, 0, 1) if alt or az]


def axis_offset(
    frame: Frame, start: tuple[float, float], end: tuple[float, float]
) -> tuple[float, float]:
    """The offset (altitude, azimuth) in degrees on the sky between two
    RA/Dec positions, both at the time of the frame. The turn of the sky is
    not in it."""
    az0, alt0 = frame.from_radec(*start)
    az1, alt1 = frame.from_radec(*end)
    return alt1 - alt0, wrap180(az1 - az0) * math.cos(math.radians(alt0))


def axis_directions(
    frame: Frame,
    start: tuple[float, float],
    end: tuple[float, float],
    parts: Iterable[float] = (),
) -> tuple[float, float]:
    """The speeds (altitude, azimuth) that move the telescope closest to the
    direction from start to end, as parts of the slew rate: -1, 0 or 1. An
    azimuth turn moves the telescope less at a high altitude. (0, 0) when
    start and end are the same.

    ``parts``: the lower speeds (between 0 and 1) that one of the two axes can
    have while the other one turns at the slew rate."""
    alt, az = axis_offset(frame, start, end)
    if not math.hypot(alt, az):
        return 0, 0
    cos_alt = max(1e-3, math.cos(math.radians(frame.from_radec(*start)[1])))

    directions: list[tuple[float, float]] = list(_DIRECTIONS)
    for part in parts:
        for d_alt, d_az in _DIRECTIONS:
            if d_alt and d_az:
                directions += [(d_alt * part, d_az), (d_alt, d_az * part)]

    def closeness(direction: tuple[float, float]) -> float:
        d_alt, d_az = direction[0], direction[1] * cos_alt
        return (alt * d_alt + az * d_az) / math.hypot(d_alt, d_az)

    return max(directions, key=closeness)


class MotionSigns:
    """The signs of the motion switches of one mount model."""

    def __init__(self, store: Optional[RateSignStore] = None):
        self.store = store or RateSignStore(keys=(STORE_KEY,))
        self.load("")

    def load(self, model: str) -> None:
        """Use the stored signs of the model, or the default signs."""
        self.model = model
        self.alt = AxisSign(DEFAULT_ALT_SIGN)
        self.az = AxisSign(DEFAULT_AZ_SIGN)
        stored = self.store.load(model).get(STORE_KEY)
        if stored is not None:
            self.alt.set(stored[0])
            self.az.set(stored[1])
            logger.info("Stored motion signs of %s: %s", model, stored)

    def measure(self, alt: int, az: int) -> bool:
        """Count one measurement of each axis: 1 for a motion in the
        requested direction, -1 for the opposite direction, 0 for no clear
        motion. True when a sign turned, so the mount moves the wrong
        way."""
        turned = store = False
        for name, axis, motion in (("alt", self.alt, alt), ("az", self.az, az)):
            if not motion:
                continue
            old = axis.sign
            store = axis.measure(motion) or store
            if axis.sign != old:
                turned = True
                logger.info(
                    "Motion sign of %s in %s: %+.0f", self.model, name, axis.sign
                )
        if store and self.model:
            signs = [
                axis.sign if axis.confirmed else None for axis in (self.alt, self.az)
            ]
            self.store.save(self.model, STORE_KEY, signs)
        return turned
