#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
This module contains all the UI Module classes

"""

from dataclasses import replace
from typing import TYPE_CHECKING, Any, Optional, Union
from PiFinder.ui import menu_marks
from PiFinder.ui.layout import carousel_layout
from PiFinder.ui.list_wrap import ListWrap
from PiFinder.ui.ui_utils import draw_text_cached
from PiFinder.ui.marking_menus import MarkingMenuOption, MarkingMenu

if TYPE_CHECKING:

    def _(a) -> Any:
        return a


class UITextMenu(ListWrap):
    """
    General module for displaying a scrolling
    text list

    """

    __help_name__ = "menu"
    # The values of the settings with a value_callback, by the name of the line
    # (menu_marks.has_live_value). None: not read yet.
    _live_values: Optional[dict[str, Any]] = None

    def __init__(
        self,
        *args,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self._current_item_index = self.item_definition.get("start_index", 0)
        self._menu_items = [x["name"] for x in self.item_definition["items"]]
        self._menu_type = self.item_definition["select"]

        # Marking menu definition
        self.marking_menu = MarkingMenu(
            left=MarkingMenuOption(),
            down=MarkingMenuOption(
                label="Shutdown",
                menu_jump="shutdown",
            ),
            right=MarkingMenuOption(),
        )

        # What the first line of a multi menu does: "Select All" or "Select
        # None". The text of the line depends on the language.
        self._first_line_selects_all = False
        self._selected_values = []
        if self.item_definition.get("value_callback"):
            self._selected_values = self.item_definition.get("value_callback")(self)
            # Set current item index based on selection
            for i, _item in enumerate(self.item_definition["items"]):
                if _item["value"] == self._selected_values[0]:
                    self._current_item_index = i

        if config_option := self.item_definition.get("config_option"):
            if self._menu_type == "multi":
                self._selected_values = self.config_object.get_option(config_option)
                if self._selected_values is None:
                    # None means 'all selected' in many filter cases
                    # so select them all
                    self._selected_values = [
                        x["value"] for x in self.item_definition["items"]
                    ]
                self._menu_items = [
                    _("Select None")
                ] + self._menu_items  # TRANSLATORS: catalog filter deselect all
            else:
                self._sync_single_selection(config_option)

        # A multi menu with "values_callback" and "toggle_callback" stores its
        # values through these callbacks, not in the config file. It has no
        # "Select None" item.
        if self._uses_value_callbacks():
            self._selected_values = list(self.item_definition["values_callback"](self))

    def _uses_value_callbacks(self) -> bool:
        return self._menu_type == "multi" and bool(
            self.item_definition.get("values_callback")
        )

    def _sync_single_selection(self, config_option):
        """Match the highlight/checkmark to the stored config value."""
        stored_value = self.config_object.get_option(config_option)
        if stored_value is None and self.item_definition.get("value_callback"):
            # Hardware-dependent menus calculate their default through the
            # callback; preserve that value until the option is explicitly set.
            stored_value = self._selected_values[0] if self._selected_values else None
        self._selected_values = [stored_value]
        if self._selected_values == [None]:
            # default to the first option... just in case
            self._selected_values = [self.item_definition["items"][0]["value"]]

        # Set current item index based on selection
        for i, _item in enumerate(self.item_definition["items"]):
            if _item.get("value") == self._selected_values[0]:
                self._current_item_index = i
        if menu_marks.is_unanswered(self.item_definition, self):
            self._selected_values = []

    def active(self):
        super().active()
        # A setting can have another value after its menu closed.
        self._live_values = None
        # Re-read config so the highlight tracks values changed while a
        # submenu was open (e.g. returning from Fallback/Custom shape pickers).
        config_option = self.item_definition.get("config_option")
        if config_option and self._menu_type != "multi":
            self._sync_single_selection(config_option)
        if self._uses_value_callbacks():
            self._selected_values = list(self.item_definition["values_callback"](self))

    def _read_live_values(self) -> dict[str, Any]:
        values = {}
        for item in self.item_definition["items"]:
            if menu_marks.has_live_value(item):
                found = item["value_callback"](self)
                values[item["name"]] = found[0] if found else None
        return values

    def _mark(self, item: Optional[dict]) -> Optional[menu_marks.Mark]:
        if item is None:
            return None
        if self._live_values is None:
            self._live_values = self._read_live_values()
        return menu_marks.mark_of(item, self, self._live_values.get(item["name"]))

    def _half_icon(self) -> int:
        """Half the size of the checkbox and of the select icon."""
        return round(self.fonts.base.height * 0.36)

    def _mark_width(self, mark: menu_marks.Mark) -> int:
        font = self.fonts.base
        if mark.kind is menu_marks.Kind.VALUE:
            return round(font.font.getlength(menu_marks.shown_text(mark)))
        if mark.kind is menu_marks.Kind.ACTION:
            return round(font.font.getlength(self._ACTION))
        return 2 * self._half_icon() + 1

    def _draw_mark(self, mark: menu_marks.Mark, middle: int, brightness: int) -> None:
        """Draw the mark at the right edge, with its middle at y = middle."""
        font = self.fonts.base
        color = self.colors.get(brightness)
        dim = self.colors.get(brightness * 3 // 4)
        right = self.display_class.resX - 2
        left = right - self._mark_width(mark) + 1
        text_y = middle - font.height // 2
        half = self._half_icon()
        if mark.kind is menu_marks.Kind.VALUE:
            draw_text_cached(
                self.screen, (left, text_y), menu_marks.shown_text(mark), font.font, dim
            )
        elif mark.kind is menu_marks.Kind.ACTION:
            draw_text_cached(self.screen, (left, text_y), self._ACTION, font.font, dim)
        elif mark.kind is menu_marks.Kind.CHECKBOX:
            top = middle - half
            self.draw.rectangle((left, top, right, top + 2 * half), outline=color)
            if mark.checked:
                inset = max(2, half // 2)
                self.draw.line(
                    (
                        (left + inset, middle),
                        (left + half - 1, top + 2 * half - inset),
                        (right - inset, top + inset),
                    ),
                    fill=color,
                    width=max(1, half // 3),
                )
        elif mark.kind is menu_marks.Kind.NOT_USED:
            self.draw.line(
                (left, middle, right, middle), fill=color, width=max(1, half // 3)
            )
        else:
            # Two triangles: up and down.
            centre = left + half
            for sign in (-1, 1):
                self.draw.polygon(
                    (
                        (centre - half + 1, middle + sign),
                        (centre + half - 1, middle + sign),
                        (centre, middle + sign * (half + 1)),
                    ),
                    fill=color,
                )

    def _fits(self, text: str, font, mark: menu_marks.Mark) -> bool:
        """True when the text and the mark fit beside each other."""
        left = carousel_layout(self.display_class).text_x
        room = self.display_class.resX - 2 - self._mark_width(mark) - 3
        return left + font.font.getlength(text) <= room

    def _mark_beside(self, text: str, mark: menu_marks.Mark) -> menu_marks.Mark:
        """The mark, or the select icon for a value that does not fit beside
        the text. The smallest font decides, so that a line has the same mark
        with and without the focus."""
        if mark.kind is menu_marks.Kind.VALUE and not (
            menu_marks.is_short(mark) and self._fits(text, self.fonts.base, mark)
        ):
            return menu_marks.SELECT
        return mark

    def _font_beside(self, text: str, row, mark: menu_marks.Mark):
        """The font of the row, or a smaller one when the text would run into
        the mark."""
        for font in (row.font, self.fonts.large, self.fonts.bold):
            if font.height <= row.font.height and self._fits(text, font, mark):
                return font
        return self.fonts.base

    def update(self, force=False):
        # An "update_callback" runs on each frame, for example to show a
        # message that a background thread made.
        if self.item_definition.get("update_callback"):
            self.item_definition["update_callback"](self)
        # The stored values can change outside this menu (for example on the
        # web page), so the check marks follow the store on each frame.
        if self._uses_value_callbacks():
            self._selected_values = list(self.item_definition["values_callback"](self))

        # clear screen
        self.clear_screen()

        # Resolution-flexible carousel layout: row positions, per-row font and
        # brightness, and the focus-line selection box all derive from the
        # display's resolution, title-bar height and font metrics.
        layout = carousel_layout(self.display_class)
        half = layout.center_index

        # Draw current selection hint around the focus (centre) line
        self.draw.rectangle(layout.selection_box, outline=self.colors.get(128), width=1)

        for slot, row in enumerate(layout.rows):
            i = self._current_item_index - half + slot
            if i < 0 or i >= self.get_nr_of_menu_items():
                continue

            # figure out line text
            item_text = str(self._menu_items[i])

            item_def = self.get_item(item_text)
            text = self._line_text(i)
            mark = self._mark(item_def)
            if mark == menu_marks.NOT_USED:
                row = replace(row, brightness=row.brightness // 2)
            font = row.font
            if mark is not None:
                mark = self._mark_beside(text, mark)
                font = self._font_beside(text, row, mark)
            self._draw_item_text(
                (layout.text_x, row.y + (row.font.height - font.height) // 2),
                text,
                row if font is row.font else replace(row, font=font),
                is_focus=slot == half,
            )
            if mark is not None:
                self._draw_mark(mark, row.y + row.font.height // 2, row.brightness)
            if (
                item_def is not None
                and item_def.get("value", "--") in self._selected_values
            ):
                draw_text_cached(
                    self.screen,
                    (layout.check_x, row.y),
                    self._CHECKMARK,
                    row.font.font,
                    self.colors.get(row.brightness),
                )

        self.draw_end_hint(
            self._current_item_index,
            self.get_nr_of_menu_items(),
            layout,
            self._line_text,
        )
        return self.screen_update()

    def _line_text(self, index: int) -> str:
        """The translated text of a line, with its suffix."""
        item_text = str(self._menu_items[index])
        # Check if this item has a name_suffix_callback for dynamic display
        item_def = self.get_item(item_text)
        suffix = ""
        if item_def and item_def.get("name_suffix_callback"):
            try:
                suffix = item_def["name_suffix_callback"](self)
            except Exception:
                suffix = ""
        return _(item_text) + suffix

    def _draw_item_text(self, pos, text: str, row, is_focus: bool) -> None:
        """Draw one item's text on its carousel row.

        Subclasses override this to change how an item is drawn (for example,
        to scroll the selected item when it is too long) and keep the shared
        carousel layout.
        """
        # Cached glyphs: the menu draws the same lines on every frame.
        draw_text_cached(
            self.screen,
            pos,
            text,
            row.font.font,
            self.colors.get(row.brightness),
        )

    def menu_scroll(self, direction: int):
        self._current_item_index += direction
        if self._current_item_index >= self.get_nr_of_menu_items():
            self._current_item_index = self.get_nr_of_menu_items() - 1

        # Last, so the index of an empty menu is 0 and not -1.
        if self._current_item_index < 0:
            self._current_item_index = 0

    def get_item(self, item_name: str) -> Union[dict, None]:
        """
        Takes an item name and returns the actual item dict
        """
        for item in self.item_definition["items"]:
            if item["name"] == item_name:
                return item

        return None

    def get_nr_of_menu_items(self):
        return len(self._menu_items)

    def key_right(self):
        """
        This is the main selection function responsible
        for either adjusting configurations, or
        passing in a new UI module definition to add to
        the stack
        """
        selected_item = self._menu_items[self._current_item_index]
        selected_item_definition = self.get_item(selected_item)

        if reason := menu_marks.not_used_reason(selected_item_definition, self):
            self.message(reason, 2)
            return

        # Is there a callback?
        if selected_item_definition is not None and selected_item_definition.get(
            "callback"
        ):
            # All ui callback functions take the current UI module
            # as an argument, so call it with self here
            return selected_item_definition["callback"](self)

        # If the item has a class, always invoke that class
        if selected_item_definition is not None and selected_item_definition.get(
            "class"
        ):
            # Check for pre_callback before adding to stack
            if selected_item_definition.get("pre_callback"):
                selected_item_definition["pre_callback"](self)
            self.add_to_stack(selected_item_definition)
            return

        # Is this a multi menu that stores its values through callbacks?
        if self._uses_value_callbacks() and selected_item_definition is not None:
            value = selected_item_definition.get("value")
            if value is not None:
                # Toggle the stored state, not the state of the last frame.
                self._selected_values = list(
                    self.item_definition["values_callback"](self)
                )
                selected = value not in self._selected_values
                if selected:
                    self._selected_values.append(value)
                else:
                    self._selected_values.remove(value)
                toggle_callback = self.item_definition.get("toggle_callback")
                if toggle_callback:
                    toggle_callback(self, value, selected)

        # Is this a configuration item menu?
        elif config_option := self.item_definition.get("config_option"):
            if self._menu_type == "single":
                config_value = selected_item_definition["value"]
                value_changed = config_value not in self._selected_values
                self._selected_values = [config_value]
                self.config_object.set_option(config_option, config_value)

                # is this a filter option?
                if config_option.startswith("filter."):
                    filter_attr = config_option.split(".")[-1]
                    setattr(self.catalogs.catalog_filter, filter_attr, config_value)
                    # Navigate back to parent menu when a different value is selected
                    if value_changed:
                        self.remove_from_stack()
                        return

            else:
                on_first_line = self._current_item_index == 0
                if on_first_line and self._first_line_selects_all:
                    # Only select items with a value key which represent
                    # configuration values
                    for item in self._menu_items[1:]:
                        item_value = self.get_item(item).get("value")
                        if item_value is not None:
                            self._selected_values.append(item_value)

                    # Uniqify selected values
                    self._selected_values = list(set(self._selected_values))
                    self._menu_items[0] = _("Select None")
                    self._first_line_selects_all = False

                elif on_first_line:
                    # We need to be selective here and ONLY remove
                    # items that are in THIS list/menu as this maybe
                    # a mulit-level selector like Catalogs
                    for item in self._menu_items[1:]:
                        item_value = self.get_item(item).get("value")
                        if (
                            item_value is not None
                            and item_value in self._selected_values
                        ):
                            self._selected_values.remove(item_value)
                    self._menu_items[0] = _(
                        "Select All"
                    )  # TRANSLATORS: catalog filter select all catalogs
                    self._first_line_selects_all = True

                elif (
                    self.get_item(selected_item).get("value", "--")
                    in self._selected_values
                ):
                    self._selected_values.remove(self.get_item(selected_item)["value"])
                else:
                    self._selected_values.append(self.get_item(selected_item)["value"])

                self.config_object.set_option(config_option, self._selected_values)
                # are we setting active catalogs
                if config_option == "filter.selected_catalogs":
                    self.catalogs.select_no_catalogs()
                    self.catalogs.select_catalogs(self._selected_values)
                    self.catalogs.catalog_filter.selected_catalogs = (
                        self._selected_values
                    )

                # is this a filter option?
                if config_option.startswith("filter."):
                    filter_attr = config_option.split(".")[-1]
                    setattr(
                        self.catalogs.catalog_filter, filter_attr, self._selected_values
                    )

        # Is there a post_callback for this current MENU
        if self.item_definition.get("post_callback"):
            # All ui callback functions take the current UI module
            # as an argument, so call it with self here
            return self.item_definition["post_callback"](self)

    def _step(self, direction: int) -> None:
        self._current_item_index = self.step_index(
            self._current_item_index, direction, self.get_nr_of_menu_items()
        )

    def key_up(self):
        self._step(-1)

    def key_down(self):
        self._step(1)

    def key_power(self):
        """
        On the shutdown confirmation screen the power button acts as a
        select (right key), so a second press confirms the highlighted
        option.  Every other text menu keeps the default behaviour of
        jumping to that confirmation screen.
        """
        if self.item_definition.get("label") == "shutdown":
            self.key_right()
        else:
            super().key_power()

    def serialize_ui_state(self) -> dict:
        """
        Serialize the current state of the text menu for inter-process communication
        """
        try:
            current_item = None
            if 0 <= self._current_item_index < len(self._menu_items):
                current_item = self._menu_items[self._current_item_index]

            # Convert selected_values to serializable format
            serializable_selected_values = []
            for value in self._selected_values:
                if hasattr(value, "display_name"):
                    # This is likely a CompositeObject or similar
                    serializable_selected_values.append(str(value.display_name))
                elif hasattr(value, "__str__"):
                    serializable_selected_values.append(str(value))
                else:
                    serializable_selected_values.append(repr(value))

            return {
                "current_index": self._current_item_index,
                "current_item": current_item,
                "total_items": len(self._menu_items),
                "menu_type": self._menu_type,
                "selected_values": serializable_selected_values,
            }
        except Exception as e:
            return {"error": f"Failed to serialize text menu state: {str(e)}"}
