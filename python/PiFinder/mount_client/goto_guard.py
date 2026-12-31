"""Find a mount that does not go where PiFinder sends it.

The usual cause is a wrong Mount setup setting. The driver then turns the axes
to other places than PiFinder expects, and a refine round can make it worse."""

from typing import Optional

# A slew that ends farther from its target than this went wrong (degrees).
FAR_DEG = 10.0
# A refine round must not move the mount away from the target by more than this.
# A touch of the eyepiece moves the telescope by less, and the next round
# corrects it.
WORSE_DEG = 1.0

# What went wrong.
FAR = "far"
WORSE = "worse"


class GotoGuard:
    """The distance from the target after each slew."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        """The zero points of the mount are not known, for example after a
        connect. The first slew can then end far from the target."""
        self._first_slew = True
        self._last: Optional[float] = None

    def new_target(self) -> None:
        self._last = None

    def fault(self, distance: float) -> str:
        """FAR or WORSE when the last slew ended at a wrong place, else "".
        ``distance`` is the angle between the plate solve and the target
        (degrees). The next goto then starts as after a connect: the user can
        also have moved the telescope by hand."""
        far = distance > FAR_DEG and not self._first_slew
        worse = self._last is not None and distance > self._last + WORSE_DEG
        if far or worse:
            self.reset()
            return WORSE if worse else FAR
        self._first_slew = False
        self._last = distance
        return ""
