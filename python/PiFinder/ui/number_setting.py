"""The entry screen of a setting with a whole number."""

from typing import Any, Optional, TYPE_CHECKING

from PIL import Image, ImageDraw

from PiFinder.ui.base import UIModule
from PiFinder.ui.numeric_entry import EntryLegend, LegendItem

if TYPE_CHECKING:

    def _(a) -> Any:
        return a


class UINumberEntry(UIModule):
    """Changes the number of ``config_option``. An empty number is Off.

    Keys of ``item_definition``: ``range`` (lowest and highest number, the
    lowest is 0), ``off_value`` (what the config holds for Off), ``unit``,
    ``check_callback`` (tells why a number is not possible, or "") and
    ``post_callback``.
    """

    typed_input = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.option = self.item_definition["config_option"]
        self.lowest, self.highest = self.item_definition["range"]
        self.off_value = self.item_definition["off_value"]
        self.width = self.display_class.resX
        self.height = self.display_class.resY
        self.screen = Image.new("RGB", (self.width, self.height), "black")
        self.draw = ImageDraw.Draw(self.screen)
        self.number: Optional[int] = None
        self._typing = False

    def active(self):
        super().active()
        stored = self.config_object.get_option(self.option)
        self.number = None if stored == self.off_value else stored
        # The first digit replaces the stored number.
        self._typing = False

    def key_number(self, number):
        typed = number
        if self._typing and self.number is not None:
            typed += 10 * self.number
        if typed <= self.highest:
            self.number = typed
            self._typing = True

    def key_minus(self):
        """Delete the last digit."""
        self.number = (self.number or 0) // 10 or None
        self._typing = True

    def _step(self, step: int) -> None:
        values = sorted({*range(self.lowest, self.highest + 1), self.off_value})
        now = self.off_value if self.number is None else self.number
        index = min(max(values.index(now) + step, 0), len(values) - 1)
        self.number = None if values[index] == self.off_value else values[index]
        self._typing = False

    def key_up(self):
        self._step(1)

    def key_down(self):
        self._step(-1)

    def key_right(self):
        """Save the number and close the screen."""
        value = self.off_value if self.number is None else self.number
        if fault := self.item_definition["check_callback"](self, self.option, value):
            self.message(fault, 2)
            return
        self.config_object.set_option(self.option, value)
        self.item_definition["post_callback"](self)
        self.remove_from_stack()

    key_square = key_right

    def update(self, force=False):
        self.draw.rectangle((0, 0, self.width, self.height), fill=self.colors.get(0))
        text = (
            _("Off")
            if self.number is None
            else f"{self.number}{self.item_definition['unit']}"
        )
        self.draw.text(
            (self.width // 2, round(self.height * 0.42)),
            text,
            font=self.fonts.huge.font,
            fill=self.colors.get(255),
            anchor="mm",
        )
        font = self.fonts.base
        EntryLegend(
            [
                LegendItem("", _("Save")),
                LegendItem("", _("Cancel")),
                LegendItem("\U000f0374", _("Delete")),
                LegendItem("\U000f0e79", "±1"),
            ]
        ).draw(
            self.draw,
            self.width,
            self.height,
            font.font,
            font.height,
            self.colors.get(128),
            self.colors.get(255),
        )
        if self.shared_state:
            self.publish_screen(self.shared_state, self.screen)
        return self.screen_update()
