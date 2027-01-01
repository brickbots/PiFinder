from dataclasses import dataclass, field
from dataclasses_json import dataclass_json
from operator import attrgetter
from typing import NamedTuple, Optional, Union


class Limits(NamedTuple):
    """The inclusive range a user-entered measurement may take."""

    minimum: float
    maximum: float


# Every measurement below is a float: real optics are fractional (a 11"
# SCT is 279.4mm of aperture, a focal reducer turns 2032mm into 1280.2mm,
# a Nagler is 3.5mm) and an int field made those values unenterable — or,
# once written to config as a string, unbootable (#291).  See
# docs/adr/0033-equipment-measurements-are-validated-floats.md.
#
# These limits are the single source of the validation rules: the edit
# forms render them into their inputs and their client-side check, and the
# API handlers re-check them before anything reaches config.  Documented
# in prose in docs/ax/equipment/CONTEXT.md.
TELESCOPE_LIMITS = {
    "aperture_mm": Limits(1, 2000),
    "focal_length_mm": Limits(1, 20000),
    "obstruction_perc": Limits(0, 100),
}

EYEPIECE_LIMITS = {
    "focal_length_mm": Limits(0.1, 100),
    "afov": Limits(1, 180),
    "field_stop": Limits(0, 100),
}

# The ``mount_type`` of a new telescope record.  Nothing uses this field: the
# Mount Type is one setting for the whole PiFinder (the ``mount_type``
# option).  The field stays because a PiFinder on an older version cannot load
# a telescope without it.
DEFAULT_MOUNT_TYPE = "alt/az"

# Names longer than this overflow the on-device menu and the web tables.
NAME_MAX_LENGTH = 64


def format_measurement(value) -> str:
    """Render a measurement for display, dropping a meaningless ``.0``.

    Focal lengths and apertures are stored as floats but are usually whole
    millimetres; ``1000.0mm`` reads worse than ``1000mm``.
    """
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number == int(number):
        return str(int(number))
    return str(number)


@dataclass
class Eyepiece:
    make: str
    name: str
    focal_length_mm: float
    afov: float
    field_stop: float = 0

    def __str__(self):
        return f"{format_measurement(self.focal_length_mm)}mm {self.name}"


@dataclass
class Telescope:
    make: str
    name: str
    aperture_mm: float
    focal_length_mm: float
    obstruction_perc: float
    mount_type: str
    flip_image: bool
    flop_image: bool
    reverse_arrow_a: bool
    reverse_arrow_b: bool
    # This telescope's alignment point: the (Y, X) pixel in the 512x512
    # camera image that sits at the centre of its eyepiece.  None until the
    # telescope is aligned; Config.active_target_pixel() then falls back to
    # the global ``target_pixel``.  Excluded from equality because records
    # are looked up by value (set_active_telescope, the DeepskyLog import's
    # duplicate check, the device menu's selected item), and those lookups
    # must still find a telescope after it has been aligned.  See
    # docs/adr/0047-alignment-point-belongs-to-the-telescope.md.
    target_pixel: Optional[list[float]] = field(default=None, compare=False)


@dataclass_json
@dataclass
class Equipment:
    telescopes: list[Telescope]
    eyepieces: list[Eyepiece]
    active_telescope_index: int = -1
    active_eyepiece_index: int = -1

    def set_active_telescope(self, telescope: Telescope):
        self.active_telescope_index = self.telescopes.index(telescope)

    def set_active_eyepiece(self, eyepiece: Eyepiece):
        self.active_eyepiece_index = self.eyepieces.index(eyepiece)

    @property
    def active_telescope(self):
        try:
            return self.telescopes[self.active_telescope_index]
        except (IndexError, TypeError):
            return None

    @property
    def active_eyepiece(self):
        try:
            return self.eyepieces[self.active_eyepiece_index]
        except (IndexError, TypeError):
            return None

    def active_telescope_image_orientation(self) -> tuple[bool, bool]:
        """
        Returns (flip_image, flop_image) for the active telescope.

        flip = top-to-bottom (vertical) mirror, flop = left-to-right
        (horizontal) mirror. When no telescope is active, returns
        (False, False) so the object image is shown unmirrored
        (the fixed baseline rotation alone). See ADR 0003.
        """
        telescope = self.active_telescope
        if telescope is None:
            return (False, False)
        return (telescope.flip_image, telescope.flop_image)

    def __post_init__(self):
        self.sort_eyepieces()

    def sort_eyepieces(self) -> None:
        active = self.active_eyepiece
        self.eyepieces.sort(key=attrgetter("focal_length_mm"))
        if active is not None:
            try:
                self.active_eyepiece_index = self.eyepieces.index(active)
            except ValueError:
                self.active_eyepiece_index = -1

    def add_eyepiece(self, eyepiece: Eyepiece) -> None:
        self.eyepieces.append(eyepiece)
        self.sort_eyepieces()

    def remove_eyepiece(self, index: int) -> Eyepiece:
        eyepiece = self.eyepieces.pop(index)
        self.sort_eyepieces()
        return eyepiece

    def remove_telescope(self, index: int) -> Telescope:
        """Delete the telescope at ``index``, keeping the active one active.

        The active telescope is stored as an index, so a bare ``pop`` of a
        telescope listed above it silently selects the next one -- and with
        it that telescope's flip/flop and alignment point.  When the active
        telescope itself is deleted, the first remaining one becomes active.
        Raises IndexError for a bad index.
        """
        active = self.active_telescope
        telescope = self.telescopes.pop(index)
        if active is None or active is telescope:
            self.active_telescope_index = 0 if self.telescopes else -1
        else:
            # Find the surviving record by identity: equality ignores the
            # alignment point, so two otherwise-identical telescopes would
            # compare equal and index() could pick the wrong one.
            self.active_telescope_index = next(
                i for i, t in enumerate(self.telescopes) if t is active
            )
        return telescope

    def update_eyepiece(self, index: int, eyepiece: Eyepiece) -> None:
        self.eyepieces[index] = eyepiece
        self.sort_eyepieces()

    def cycle_eyepieces(self, direction: int) -> Eyepiece:
        self.active_eyepiece_index += direction
        if self.active_eyepiece_index >= len(self.eyepieces):
            self.active_eyepiece_index = 0

        if self.active_eyepiece_index < 0:
            self.active_eyepiece_index = len(self.eyepieces) - 1

        return self.active_eyepiece

    def calc_magnification(
        self,
        telescope: Union[None, Telescope] = None,
        eyepiece: Union[None, Eyepiece] = None,
    ) -> float:
        """
        Returns calculated magnification for a specific telescope/eyepiece combination
        If no telescope or eyepiece are provided, use the current active selections

        returns -1 if unable to calculate
        """
        if telescope is None:
            telescope = self.active_telescope

        if eyepiece is None:
            eyepiece = self.active_eyepiece

        if eyepiece is None or telescope is None:
            return -1

        return telescope.focal_length_mm / eyepiece.focal_length_mm

    def calc_tfov(
        self,
        telescope: Union[None, Telescope] = None,
        eyepiece: Union[None, Eyepiece] = None,
    ) -> float:
        """
        Returns calculated true field of view for a specific telescope/eyepiece combination
        If no telescope or eyepiece are provided, use the current active selections

        returns -1 if unable to calculate
        """
        if telescope is None:
            telescope = self.active_telescope

        if eyepiece is None:
            eyepiece = self.active_eyepiece

        if eyepiece is None or telescope is None:
            return -1

        if eyepiece.field_stop == 0:
            return eyepiece.afov / self.calc_magnification(telescope, eyepiece)
        else:
            return eyepiece.field_stop / telescope.focal_length_mm * 57.2958
