from typing import TYPE_CHECKING, Any

from PiFinder.i18n import N_
from PiFinder.ui import callbacks
from PiFinder.ui.base import UIModule
from PiFinder import utils
from PiFinder.ui.marking_menus import MarkingMenuOption, MarkingMenu
from PiFinder.ui.layout import rows_below_titlebar

if TYPE_CHECKING:

    def _(a) -> Any:
        return a


sys_utils = utils.get_sys_utils()


class UIEquipment(UIModule):
    """
    The active telescope and eyepiece and the mount, with a line to open the
    menu of each.
    """

    __title__ = N_("Equipment")
    __help_name__ = "equipment"

    # The lines at the bottom, and the label of the menu that each one opens.
    OPTIONS = (
        (N_("Telescope..."), "select_telescope"),
        (N_("Eyepiece..."), "select_eyepiece"),
        (N_("Mount..."), "mount_settings"),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.menu_index = 0  # Telescope
        # Marking Menu - Just default help for now
        self.marking_menu = MarkingMenu(
            left=MarkingMenuOption(),
            right=MarkingMenuOption(),
            down=MarkingMenuOption(),
        )

    def _info_lines(self) -> list[str]:
        """The active telescope and eyepiece, what they give together, and the
        mount."""
        equipment = self.config_object.equipment
        telescope = equipment.active_telescope
        eyepiece = equipment.active_eyepiece
        lines = [
            _("No telescope selected") if telescope is None else telescope.name.strip(),
            _("No eyepiece selected")
            if eyepiece is None
            else f"{eyepiece.focal_length_mm}mm {eyepiece.name}",
        ]
        if telescope is not None and eyepiece is not None:
            magnification = equipment.calc_magnification()
            if magnification > 0:
                degrees, part = divmod(equipment.calc_tfov(), 1)
                lines.append(
                    f"{magnification:.0f}x  {degrees:.0f}°{int(part * 60):02d}'"
                )
        lines.append(self._mount_line())
        return lines

    def _mount_line(self) -> str:
        """The Mount Type, and if PiFinder drives the mount."""
        if callbacks.mount_type_missing(self):
            return _("Mount Type?")
        equatorial = self.config_object.get_option("mount_type") == "EQ"
        if callbacks.mount_control_is_off(self):
            return _("Equatorial") if equatorial else _("Alt/Az")
        mount_type = "EQ" if equatorial else _("Alt/Az")
        # TRANSLATORS: PiFinder drives the mount. {mount_type} is "Alt/Az" or
        # "EQ". At most 18 characters with "Alt/Az" (128 px).
        return _("{mount_type}, control on").format(mount_type=mount_type)

    def update(self, force=False):
        self.clear_screen()

        # The info lines are below the title bar. The options are at the
        # bottom of the screen.
        info = rows_below_titlebar(self.display_class, gap=2)
        for y, text in zip(info.rows, self._info_lines()):
            self.draw.text(
                (10, y), text, font=self.fonts.base.font, fill=self.colors.get(128)
            )

        font = self.fonts.bold
        pitch = font.height + 2
        y = self.display_class.resY - len(self.OPTIONS) * pitch - 2
        for index, (name, _label) in enumerate(self.OPTIONS):
            selected = index == self.menu_index
            self.draw.text(
                (12, y),
                _(name),
                font=font.font,
                fill=self.colors.get(255 if selected else 160),
            )
            if selected:
                self.draw_menu_pointer(y)
            y += pitch

        return self.screen_update()

    def key_down(self):
        self.menu_index = min(self.menu_index + 1, len(self.OPTIONS) - 1)

    def key_up(self):
        self.menu_index = max(self.menu_index - 1, 0)

    def key_right(self):
        self.jump_to_label(self.OPTIONS[self.menu_index][1])

    def draw_menu_pointer(self, horiz_position: int):
        self.draw.text(
            (2, horiz_position),
            self._RIGHT_ARROW,
            font=self.fonts.bold.font,
            fill=self.colors.get(255),
        )

    def active(self):
        """
        Called when a module becomes active
        i.e. foreground controlling display
        """
