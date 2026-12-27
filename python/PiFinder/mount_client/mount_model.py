"""Build the pointing model that is inside a mount (point model "OnStep").

Each INDI driver controls the model of its mount in another way. An adapter
hides that: it finds out if the driver has the control, starts the model,
and reads how many points the mount has. A sync at each place gives a point.

An adapter for another mount needs the same methods as OnStepModel, and an
entry in ADAPTERS.
"""

import logging
import re
from typing import Optional

from PiFinder.mount_client.indi_client import IndiClient
from PiFinder.types.mount import (
    MODEL_NONE,
    MODEL_OPEN,
    MODEL_READY,
    MODEL_UNKNOWN,
    MountModelInfo,
)

logger = logging.getLogger("MountControl")


class OnStepModel:
    """The multi-star alignment of OnStep and OnStepX (lx200_OnStep.cpp).

    The start command of the firmware takes the present position as the home
    position, so the mount must be at home. During the alignment, each sync
    is a point and does not move the zero points, except the first one. The
    firmware calculates the model after the last point.
    """

    HOME = "TELESCOPE_HOME"
    COUNT = "AlignStars"
    ALIGN = "NewAlignStar"
    STORE = "NewAlignStar2"
    PROGRESS = "Align Process"
    STATUS = "OnStep Status"
    RESULTS = "Align OnStep results"
    NEEDS = (HOME, COUNT, ALIGN, STORE, PROGRESS)

    # The mount gets the store command this long after the last point: the
    # firmware calculates in the background and does not tell when it is
    # ready.
    store_delay_s = 60.0

    def __init__(self, client: IndiClient, device: str):
        self.client = client
        self.device = device

    def _number(self, element: str) -> Optional[int]:
        value = self.client.get_value(self.device, self.PROGRESS, element)
        # The driver writes ":" for 10.
        if value == ":":
            return 10
        return int(value) if isinstance(value, str) and value.isdigit() else None

    def max_points(self) -> int:
        """The most points that this firmware takes, 0 when not known."""
        return self._number("5") or 0

    def go_home(self) -> bool:
        return self.client.set_switch(self.device, self.HOME, "GO")

    def at_home(self) -> bool:
        prop = self.client.get_property(self.device, self.STATUS)
        return prop is not None and any(
            isinstance(value, str) and value.startswith("At Home")
            for value in prop.elements.values()
        )

    def start(self, points: int) -> bool:
        return self.client.set_switch(
            self.device, self.COUNT, str(points)
        ) and self.client.set_switch(self.device, self.ALIGN, "0")

    def accepted(self, points: int) -> Optional[int]:
        """How many points the mount has of a model with this many points, or
        None while no such model runs."""
        current, total = self._number("6"), self._number("7")
        if current is None or current < 1 or total != points:
            return None
        return current - 1

    def is_open(self) -> bool:
        """True while the mount waits for more points: it then takes each
        sync as a point. A stopped build leaves it so. The firmware has no
        command that ends the alignment without a reset at home."""
        current, total = self._number("6"), self._number("7")
        return current is not None and total is not None and 1 <= current <= total

    def _tilt_deg(self, element: str) -> Optional[float]:
        """A tilt of the model in use. The driver gives arcseconds and the
        same angle in degrees: "-120.000000'' /-0:02:00"."""
        value = self.client.get_value(self.device, self.RESULTS, element)
        match = re.match(r"\s*(-?\d+(\.\d+)?)''", str(value))
        return None if match is None else float(match[1]) / 3600.0

    def info(self) -> MountModelInfo:
        """The model in the mount now. The driver reads the tilt at each
        status poll, and it is zero without a model."""
        point, total = self._number("6") or 0, self._number("7") or 0
        alt, az = self._tilt_deg("0"), self._tilt_deg("1")
        if self.is_open():
            state = MODEL_OPEN
        elif alt is None or az is None:
            state = MODEL_UNKNOWN
        else:
            state = MODEL_READY if alt or az else MODEL_NONE
        return MountModelInfo(state, point, total, alt, az)

    def store(self) -> bool:
        """Write the model to the memory of the mount."""
        return self.client.set_switch(self.device, self.STORE, "0")


ADAPTERS = (OnStepModel,)


def find_adapter(client: IndiClient, device: Optional[str]) -> Optional[OnStepModel]:
    """The adapter for the connected driver, from the properties that it has,
    or None."""
    if device is None:
        return None
    for adapter in ADAPTERS:
        if all(client.get_property(device, name) for name in adapter.NEEDS):
            return adapter(client, device)
    return None
