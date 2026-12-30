from PIL import Image, ImageDraw
from PiFinder.composite_object import CompositeObject
from PiFinder.ui.base import UIModule
from PiFinder.db.objects_db import ObjectsDatabase
from PiFinder.ui.marking_menus import MarkingMenu, MarkingMenuOption
from PiFinder.ui.object_list import UIObjectList
from PiFinder.ui.ui_utils import format_number
import time
import threading
from typing import Any, List, TYPE_CHECKING
import logging

if TYPE_CHECKING:

    def _(a) -> Any:
        return a

# class CompositeObjectBuilder:
#
#     def build(self, object_ids: List[int]):
#         return CompositeObject()


class KeyPad:
    def __init__(self):
        self.base = {
            "7": ("7abc", "abc"),
            "8": ("8def", "def"),
            "9": ("9ghi", "ghi"),
            "4": ("4jkl", "jkl"),
            "5": ("5mno", "mno"),
            "6": ("6pqrs", "pqrs"),
            "1": ("1tuv", "tuv"),
            "2": ("2wxyz", "wxyz"),
            "3": ("3'-+/", "'-+/"),
            "+": ("", "Space"),
            "0": ("0", ""),
            "-": ("", "Del"),
        }
        self.symbols = {
            "7": ("7&()", "&()"),
            "8": ("8,.;", ",.;"),
            "9": ("9:=?", ":=?"),
            "4": ("4", ""),
            "5": ("5", ""),
            "6": ("6", ""),
            "1": ("1", ""),
            "2": ("2", ""),
            "3": ("3", ""),
            "+": ("", "Space"),
            "0": ("0", ""),
            "-": ("", "Del"),
        }
        self.keys = self.base

    def get_char(self, key, index):
        if key in self.keys:
            return self.keys[key][0][index % len(self.keys[key][0])]
        return None

    def get_display(self, key):
        if key in self.keys:
            return self.keys[key][1]
        return None

    def get_nr_entries(self, key):
        if key in self.keys:
            return len(self.keys[key][0])
        return 0

    def switch_keys(self):
        if self.keys == self.base:
            self.keys = self.symbols
        else:
            self.keys = self.base

    def __contains__(self, key):
        return key in self.keys

    def __iter__(self):
        for key, value in self.keys.items():
            yield key, value


class UITextEntry(UIModule):
    # Help is reached from the marking menu, which only search mode has.
    __help_name__ = "search"
    typed_input = True

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)

        # Get mode from item_definition
        self.text_entry_mode = self.item_definition.get("mode") == "text_entry"
        self.current_text = self.item_definition.get("initial_text", "")
        self.callback = self.item_definition.get("callback")

        self.width = self.display_class.resX
        self.height = self.display_class.resY
        self.red = self.colors.get(255)
        self.black = self.colors.get(0)
        self.half_red = self.colors.get(128)
        self.screen = Image.new("RGB", (self.width, self.height), "black")
        self.draw = ImageDraw.Draw(self.screen)
        self.bold = self.fonts.bold

        # Only initialize database if we're in search mode
        if not self.text_entry_mode:
            self.db: ObjectsDatabase = ObjectsDatabase()
            self.marking_menu = MarkingMenu(
                left=MarkingMenuOption(),
                down=MarkingMenuOption(),
                right=MarkingMenuOption(
                    # TRANSLATORS: Quick Menu label, at most 8 characters (a Chinese character counts as two)
                    label=_("Input"),
                    menu_jump="search_input_method",
                ),
            )

        self.last_key = None
        self.KEYPRESS_TIMEOUT = 1
        self.last_key_press_time = -self.KEYPRESS_TIMEOUT - 1.0
        self.char_index = 0
        self.search_results: List[CompositeObject] = []
        self.search_results_len_str = "0"
        self.show_keypad = True
        self.keys = KeyPad()
        self.cursor_width = self.fonts.bold.width
        self.cursor_height = self.fonts.bold.height
        self.text_x = 7
        self.text_x_end = self.width - self.text_x
        self.text_y = self.display_class.titlebar_height + 2

        # Async search state
        self._search_timer = None
        self._search_version = 0
        self._search_lock = threading.Lock()
        self._results_updated = False  # Flag to trigger UI refresh
        self.SEARCH_DEBOUNCE_MS = 250  # milliseconds

        # Input method the current text was typed with; if the user jumps
        # to the Search Input setting and changes it, the pending entry is
        # meaningless in the other system and gets cleared on return
        self._text_input_method = self.search_input_method

    @property
    def search_input_method(self) -> str:
        return str(self.config_object.get_option("search_input_method", "multi_tap"))

    def draw_text_entry(self):
        line_text_y = self.text_y + self.bold.height + 2
        self.draw.line(
            [(self.text_x, line_text_y), (self.text_x_end, line_text_y)],
            fill=self.half_red,
            width=1,
        )
        self.draw.text(
            (self.text_x, self.text_y),
            self.current_text,
            font=self.bold.font,
            fill=self.red,
        )
        # Calculate cursor position
        cursor_x = self.text_x + self.bold.font.getbbox(self.current_text)[2]
        cursor_y = self.text_y

        # Draw inverted block cursor
        if self.within_keypress_window(time.monotonic()) and self.current_text:
            char = self.current_text[-1]
            self.draw.rectangle(
                [
                    cursor_x - self.cursor_width,
                    cursor_y,
                    cursor_x,
                    cursor_y + self.cursor_height,
                ],
                fill=self.red,
            )
            self.draw.text(
                (cursor_x - self.cursor_width, cursor_y),
                char,
                font=self.bold.font,
                fill=self.black,
            )
        else:
            self.draw.rectangle(
                [
                    cursor_x,
                    cursor_y,
                    cursor_x + self.cursor_width,
                    cursor_y + self.cursor_height,
                ],
                fill=self.red,
            )

    def draw_keypad(self):
        # 3-column x 4-row T9 grid filling the width below the text line; key
        # size derives from the screen so it scales (38x23 on the 128 panel).
        start_x = self.text_x
        start_y = self.text_y + self.bold.height
        key_w = (self.width - 2 * self.text_x) // 3
        key_h = (self.height - start_y - 4) // 4
        letter_dy = self.fonts.base.height - 3

        for i, (num, letters) in enumerate(self.keys):
            x = start_x + (i % 3) * key_w
            y = start_y + (i // 3) * key_h
            self.draw.rectangle(
                [x, y, x + key_w, y + key_h], outline=self.half_red, width=1
            )
            self.draw.text(
                (x + 2, y), str(num), font=self.fonts.base.font, fill=self.half_red
            )
            self.draw.text(
                (x + 2, y + letter_dy),
                letters[1],
                font=self.fonts.bold.font,
                fill=self.colors.get(192),
            )

    def draw_results(self):
        # Thread-safe read of search results
        with self._search_lock:
            results = self.search_results.copy()

        item_definition = {
            "name": _("Results"),
            "class": UIObjectList,
            "objects": "custom",
            "object_list": results,
        }
        self.add_to_stack(item_definition)

    def draw_search_result_len(self):
        # Thread-safe read of search results length
        with self._search_lock:
            result_count = len(self.search_results)

        formatted_len = format_number(result_count, 4).strip()
        self.text_x_end = (
            self.width - 2 - self.text_x - self.bold.font.getbbox(formatted_len)[2]
        )
        self.draw.text(
            (self.text_x_end + 2, self.text_y),
            formatted_len,
            font=self.bold.font,
            fill=self.half_red,
        )

    def within_keypress_window(self, current_time) -> bool:
        result = (current_time - self.last_key_press_time) < self.KEYPRESS_TIMEOUT
        return result and self.keys.get_nr_entries(str(self.last_key)) > 1

    def update_search_results(self):
        """
        Debounced async search - waits 250ms after last keystroke before searching.
        Only updates search results in search mode.
        """
        logger = logging.getLogger("TextEntry")

        if self.text_entry_mode:
            logger.info("update_search_results: in text_entry_mode, returning")
            return

        logger.info(
            f"update_search_results: scheduling search for '{self.current_text}'"
        )

        # Cancel pending timer if exists
        if self._search_timer is not None:
            self._search_timer.cancel()
            logger.info("update_search_results: cancelled pending timer")

        # Increment search version to invalidate any in-flight searches
        with self._search_lock:
            self._search_version += 1
            current_version = self._search_version

        # Capture current search text (don't reference self.current_text in lambda)
        search_text = self.current_text

        # Schedule search after debounce delay
        self._search_timer = threading.Timer(
            self.SEARCH_DEBOUNCE_MS / 1000.0,
            lambda: self._perform_search(search_text, current_version),
        )
        self._search_timer.start()
        logger.info(
            f"update_search_results: timer started for 250ms, version={current_version}"
        )

    def _perform_search(self, search_text, search_version):
        """
        Perform the actual search in background thread.
        Only updates results if this search version is still current.
        """
        logger = logging.getLogger("TextEntry")

        try:
            logger.info(
                f"_perform_search called with text='{search_text}', version={search_version}"
            )

            # Search through whatever catalogs are loaded
            # Priority catalogs (NGC, IC, M) are loaded first, WDS loads in background
            # So search will work immediately with those, WDS results appear when loading completes
            logger.info(f"Starting search for '{search_text}'")
            if self.search_input_method == "t9":
                results = self.catalogs.search_by_t9(search_text)
            else:
                results = self.catalogs.search_by_text(search_text)
            logger.info(f"Search for '{search_text}' found {len(results)} results")

            # Only update if this search is still current (not superseded by newer search)
            with self._search_lock:
                if search_version == self._search_version:
                    self.search_results = results
                    self._results_updated = True  # Flag that we need UI refresh
                    logger.info("Search results updated, flagging UI refresh")
                else:
                    logger.info(
                        f"Search results discarded (version mismatch: {search_version} != {self._search_version})"
                    )
        except Exception as e:
            logger.error(f"Exception in _perform_search: {e}", exc_info=True)

    def add_char(self, char):
        if len(self.current_text) >= 12:
            return
        self.current_text += char
        self.update_search_results()

    def delete_last_char(self):
        self.current_text = self.current_text[:-1]
        self.update_search_results()

    def key_left(self):
        """Handle left key based on mode"""
        if self.text_entry_mode:
            # Pure text entry mode - confirm and return
            if self.callback:
                self.callback(self.current_text)
                return True
        else:
            # Search mode - if showing results, return to keypad view
            # Otherwise pop from stack
            if not self.show_keypad:
                self.show_keypad = True
                return False
            else:
                return True

    def key_right(self):
        """Handle right key based on mode"""
        if not self.text_entry_mode:
            # Search mode - show results
            self.draw_results()

    def key_square(self):
        self.keys.switch_keys()

    def key_plus(self):
        self.add_char(" ")

    def key_minus(self):
        self.delete_last_char()

    def key_long_minus(self):
        self.current_text = ""
        self.update_search_results()

    def key_number(self, number):
        current_time = time.monotonic()
        number_key = str(number)
        if not self.text_entry_mode and self.search_input_method == "t9":
            # In T9 mode we simply append the pressed digit
            self.last_key_press_time = current_time
            self.last_key = number
            if number_key in self.keys:
                self.char_index = 0
                self.add_char(number_key)
            return

        # Check if the same key is pressed within a short time
        if self.last_key == number and self.within_keypress_window(current_time):
            self.char_index = (self.char_index + 1) % self.keys.get_nr_entries(
                number_key
            )
            self.delete_last_char()
        else:
            self.char_index = 0
        self.last_key_press_time = current_time
        self.last_key = number

        # Get the current character to display
        if number_key in self.keys:
            char = self.keys.get_char(number_key, self.char_index)
            if char == "X":
                self.delete_last_char()
                return
            self.add_char(char)
        else:
            print("didn't find key", number_key)

    def active(self):
        """Clear any entry typed with a different input method, and search
        again: inactive() stops a search that still runs."""
        if not self.text_entry_mode:
            if self.current_text:
                if self.search_input_method != self._text_input_method:
                    self.current_text = ""
                self.update_search_results()
            self._text_input_method = self.search_input_method

    def inactive(self):
        """Cancel/invalidate any in-flight searches when screen becomes inactive"""
        # Cancel pending timer
        if self._search_timer is not None:
            self._search_timer.cancel()
            self._search_timer = None

        # Increment version to make any running searches ignore their results
        with self._search_lock:
            self._search_version += 1

    def update(self, force=False):
        self.draw.rectangle((0, 0, self.width, self.height), fill=self.colors.get(0))

        # Set title based on mode (will be drawn by screen_update())
        if self.text_entry_mode:
            self.title = self.item_definition.get("title", _("Enter Location Name:"))
        else:
            self.title = _("Search")
            self.draw_search_result_len()

        self.draw_text_entry()

        # Always show keypad in pure text entry mode
        # In search mode, toggle between keypad and results
        if self.text_entry_mode or self.show_keypad:
            self.draw_keypad()
        else:
            self.draw_results()

        return self.screen_update()

    def serialize_ui_state(self) -> dict:
        """
        Serialize the current state of the text entry for inter-process communication
        """
        try:
            return {
                "value": self.current_text,
                "text_entry_mode": self.text_entry_mode,
                "show_keypad": self.show_keypad,
                "search_results_count": len(self.search_results)
                if hasattr(self, "search_results")
                else 0,
                "last_key": self.last_key,
                "char_index": self.char_index,
                "within_keypress_window": self.within_keypress_window(time.monotonic())
                if self.last_key
                else False,
            }
        except Exception as e:
            return {"error": f"Failed to serialize text entry state: {str(e)}"}
