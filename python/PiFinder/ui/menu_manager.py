import time
import os
from typing import Union
from PIL import Image
from PiFinder import utils
from PiFinder.ui.base import UIModule
from PiFinder.ui import callbacks, menu_structure
from PiFinder.ui.object_details import UIObjectDetails
from PiFinder.displays import DisplayBase
from PiFinder.ui.text_menu import UITextMenu
from PiFinder.ui_log import UiLog
from PiFinder.ui.marking_menus import (
    MarkingMenu,
    MarkingMenuOption,
    render_marking_menu,
)


def collect_preloads() -> list[dict]:
    """
    Returns a list of modules to preload
    """
    preload_modules = []
    stack = [menu_structure.pifinder_menu]
    while stack:
        menu_item = stack.pop()
        menu_item["foo"] = "Bar"
        for k, v in menu_item.items():
            if isinstance(v, dict):
                stack.append(v)
                break
            elif isinstance(v, list):
                stack.extend(v)
            elif k == "preload" and v is True:
                preload_modules.append(menu_item)
    return preload_modules


def find_menu_by_label(label: str):
    """
    Returns the FIRST instance of a menu dict
    with the specified key.  labels in the menu
    struct should be unique.

    Returns None is not found
    """
    stack = [menu_structure.pifinder_menu]
    while stack:
        menu_item = stack.pop()
        for k, v in menu_item.items():
            if isinstance(v, dict):
                stack.append(v)
                break
            elif isinstance(v, list):
                stack.extend(v)
            elif k == "label" and v == label:
                return menu_item
    return None


def dyn_menu_equipment(cfg):
    """
    Add's equipment related menus to the menu tree
    these are hidden under the equipment ui menu object
    """
    equipment_menu_item = find_menu_by_label("equipment")

    eyepiece_menu_items = []
    for eyepiece in cfg.equipment.eyepieces:
        eyepiece_menu_items.append(
            {
                "name": f"{eyepiece.focal_length_mm}mm {eyepiece.name}",
                "value": eyepiece,
            }
        )

    eyepiece_menu = {
        "name": _("Eyepiece"),
        "class": UITextMenu,
        "select": "single",
        "label": "select_eyepiece",
        "config_option": "equipment.active_eyepiece",
        "items": eyepiece_menu_items,
    }

    # Loop over telescopes
    telescope_menu_items = []
    for telescope in cfg.equipment.telescopes:
        telescope_menu_items.append(
            {
                "name": telescope.name,
                "value": telescope,
            }
        )

    telescope_menu = {
        "name": _("Telescope"),
        "class": UITextMenu,
        "select": "single",
        "label": "select_telescope",
        "config_option": "equipment.active_telescope",
        # Each telescope keeps its own alignment point.
        "post_callback": callbacks.apply_target_pixel,
        "items": telescope_menu_items,
    }

    equipment_menu_item["items"] = [
        telescope_menu,
        eyepiece_menu,
        menu_structure.mount_menu,
    ]


# The most screens in the stack. LEFT goes back one screen at a time.
MAX_SCREENS = 25


class MenuManager:
    def __init__(
        self,
        display_class: DisplayBase,
        camera_image,
        shared_state,
        command_queues,
        config_object,
        catalogs,
    ):
        self.display_class = display_class
        self.shared_state = shared_state
        self.ui_state = shared_state.ui_state()
        self.camera_image = camera_image
        self.command_queues = command_queues
        self.config_object = config_object
        self.catalogs = catalogs

        # stack switch anim stuff
        self._stack_anim_end: float = 0
        self._stack_anim_seconds: float = 0
        self._stack_anim_direction: int = 0
        self._stack_top_private: bool = False

        self.stack: list[UIModule] = []
        self.add_to_stack(menu_structure.pifinder_menu)

        self.marking_menu_stack: list[MarkingMenu] = []
        self.marking_menu_bg: Union[Image.Image, None] = None
        # Radial marking-menu radius, scaled from the 128-panel value (39) so
        # the curved option labels (laid out in fonts.large, which is wider on
        # the 176 panel) stay inside their pie slices on any resolution.
        self.marking_menu_radius = round(self.display_class.resX * 39 / 128)

        # This will be populated if we are in 'help' mode
        self.help_images: Union[None, list[Image.Image]] = None
        # Last UI state written to shared state (see update_screen)
        self._published_ui_state: Union[None, dict] = None
        self.ui_log = UiLog(shared_state)
        self.help_image_index = 0

        # screenshot stuff
        root_dir = str(utils.data_dir)
        self.ss_path = os.path.join(root_dir, "screenshots")
        self.ss_count = 0

        dyn_menu_equipment(self.config_object)
        self.preload_modules()

    def screengrab(self):
        self.ss_count += 1
        filename = f"{self.stack[-1].__uuid__}_{self.ss_count:0>3}_{self.stack[-1].title.replace('/', '-')}"
        ss_imagepath = self.ss_path + f"/{filename}.png"
        ss = self.shared_state.screen().copy()
        ss.save(ss_imagepath)
        print(ss_imagepath)

    def _start_animation(self, direction: int) -> None:
        """Slides the top screen in (-1) or the removed screen out (1). The
        length stays the same until the end, also when the setting changes."""
        self._stack_anim_seconds = self.config_object.get_option("menu_anim_speed", 0)
        self._stack_anim_end = time.monotonic() + self._stack_anim_seconds
        self._stack_anim_direction = direction

    def remove_from_stack(self) -> None:
        if len(self.stack) > 1:
            self._stack_top_image = self.stack[-1].screen.copy()
            self._stack_top_private = self.stack[-1].private_screen
            self.stack[-1].inactive()
            self.stack.pop()
            self.stack[-1].active()
            self._start_animation(1)

    def preload_modules(self) -> None:
        """
        Loads any modules that need a bit of extra time
        like chart, so they are ready to go
        """
        for module_def in collect_preloads():
            print(f"Preloading: {module_def['class']}")
            module_def["state"] = module_def["class"](
                display_class=self.display_class,
                camera_image=self.camera_image,
                shared_state=self.shared_state,
                command_queues=self.command_queues,
                config_object=self.config_object,
                catalogs=self.catalogs,
                item_definition=module_def,
                add_to_stack=self.add_to_stack,
                remove_from_stack=self.remove_from_stack,
                jump_to_label=self.jump_to_label,
            )

    def add_to_stack(self, item: dict) -> None:
        """
        Adds a new module to the stack by creating
        a new instance of the specified class, passing
        in all the required UI Module arguments + the
        item dict
        """
        if self.stack:
            # The release of a held arrow goes to the top screen, which is
            # the new one after this call. The screen that got the hold
            # ends it now: a mount that it moves stops.
            self.stack[-1].arrow_hold_end()
            # Each covered screen gets the call: it can hold the camera
            # exposure, and the new screen needs the usual one.
            self.stack[-1].inactive()
        if item.get("state") is not None:
            self.stack.append(item["state"])
        else:
            self.stack.append(
                item["class"](
                    display_class=self.display_class,
                    camera_image=self.camera_image,
                    shared_state=self.shared_state,
                    command_queues=self.command_queues,
                    config_object=self.config_object,
                    catalogs=self.catalogs,
                    item_definition=item,
                    add_to_stack=self.add_to_stack,
                    remove_from_stack=self.remove_from_stack,
                    jump_to_label=self.jump_to_label,
                )
            )
            if item.get("stateful", False):
                item["state"] = self.stack[-1]

        self._limit_stack()
        self.stack[-1].active()
        if len(self.stack) > 1:
            self._start_animation(-1)

    def _limit_stack(self) -> None:
        """Removes the oldest screens above the main menu when there are
        more than MAX_SCREENS. Some keys open a screen from each screen (long
        RIGHT opens the last object), so the stack has no other limit."""
        while len(self.stack) > MAX_SCREENS:
            oldest = self.stack.pop(1)
            # A stateful screen can be in the stack more than one time.
            if oldest not in self.stack:
                oldest.inactive()

    def message(self, message: str, timeout: float, size=None) -> None:
        self.stack[-1].message(message, timeout, size=size, private=self.is_private())

    def _cut_stack(self, depth: int) -> None:
        """Keeps the bottom ``depth`` screens. A running slide animation
        stops: the screens it slides may be gone."""
        # Each removed screen gets inactive(), the top one first: a screen
        # below the top can hold a camera exposure that it must restore.
        for ui_module in reversed(self.stack[depth:]):
            ui_module.inactive()
        self.stack = self.stack[:depth]
        self.stack[-1].active()
        self._stack_anim_end = 0

    def jump_to_label(self, label: str) -> None:
        # to prevent many recent/object UI modules
        # being added to the list upon repeated object
        # pushes, check for existing 'recent' in the
        # stack and jump to that, rather than adding
        # a new one
        if label in ["recent"]:
            for stack_index, ui_module in enumerate(self.stack):
                if ui_module.item_definition.get("label", "") == label:
                    self._cut_stack(stack_index + 1)
                    return
        # either this is not a special case, or we didn't find
        # the label already in the stack
        menu_to_jump = find_menu_by_label(label)
        if menu_to_jump is not None:
            self.add_to_stack(menu_to_jump)

    def exit_marking_menu(self):
        """
        Do any cleanup related to exiting the marking
        menu system
        """
        self.marking_menu_bg = None
        self.marking_menu_stack = []

    def display_marking_menu(self):
        """
        Called to display the marking menu
        """
        if self.marking_menu_bg is None:
            # Grab current screen to re-use as background of
            # all marking menus
            self.marking_menu_bg = self.stack[-1].screen.copy()
        if self.marking_menu_stack != []:
            marking_menu_image = render_marking_menu(
                self.marking_menu_bg.copy(),
                self.marking_menu_stack[-1],
                self.display_class,
                self.marking_menu_radius,
            )
            self.update_screen(marking_menu_image)

    def flash_marking_menu_option(self, option: MarkingMenuOption) -> None:
        assert self.marking_menu_bg is not None, ""
        marking_menu_image = render_marking_menu(
            self.marking_menu_bg.copy(),
            self.marking_menu_stack[-1],
            self.display_class,
            self.marking_menu_radius,
            option,
        )
        self.update_screen(marking_menu_image)
        time.sleep(0.15)

    def keep_awake(self) -> bool:
        """True while the module on top must keep the screen awake."""
        return bool(self.stack) and self.stack[-1].keep_awake

    def update(self) -> None:
        if self.help_images is not None:
            # We are in help mode, just chill...
            return

        if self.marking_menu_stack != []:
            # We are displaying a marking menu... chill
            return

        # Business as usual, update the module at the top of the stack
        self.stack[-1].update()

        # are we animating?
        remaining = self._stack_anim_end - time.monotonic()
        if remaining > 0:
            width = self.display_class.resolution[0]
            top_pos = int(width * remaining / self._stack_anim_seconds)
            if self._stack_anim_direction == 1:
                # backing out....
                top_image = self._stack_top_image
                bottom_image = self.stack[-1].screen
                top_pos = width - top_pos
            else:
                top_image = self.stack[-1].screen
                bottom_image = self.stack[-2].screen
            frame = bottom_image.copy()
            frame.paste(top_image, (top_pos, 0))

            self.update_screen(frame)
        else:
            self.update_screen(self.stack[-1].screen)

    def update_screen(self, screen_image: Image.Image) -> None:
        """
        Put an image on the display
        """
        screen_to_display = screen_image.convert(self.display_class.device.mode)

        # Keep the logical UI state current so the API reflects the stack
        # top, even while a visual message popup is displayed. Each write is
        # a round trip to the shared-state process, so write only a change.
        if self.shared_state:
            ui_state = self.serialize_current_ui_state()
            if ui_state != self._published_ui_state:
                self.shared_state.set_current_ui_state(ui_state)
                self._published_ui_state = ui_state
            self.ui_log.page(self.page_name())

        if time.monotonic() < UIModule.message_until:
            return None

        self.display_class.device.display(screen_to_display)
        UIModule.frame_rate.tick()

        if self.shared_state:
            if self.is_private():
                screen_to_display = self.stack[-1].private_notice()
            UIModule.publish_screen(self.shared_state, screen_to_display)

    def is_private(self) -> bool:
        """
        True if the display shows a private screen (UIModule.private_screen).
        An animation also shows a part of the screen below, or of the screen
        that the user left.
        """
        if self.stack[-1].private_screen:
            return True
        if self._stack_anim_end <= time.monotonic():
            return False
        return self._stack_top_private or any(ui.private_screen for ui in self.stack)

    def screen_to_save(self) -> Image.Image:
        """The screen of the current module, for a file in PiFinder_data."""
        if self.is_private():
            return self.stack[-1].private_notice()
        return self.stack[-1].screen.copy()

    def page_name(self) -> str:
        """The page on the screen, for the recording: its class, and the
        setting or the label of a menu. Not the title, which can be the name
        of a location."""
        if self.marking_menu_stack:
            return "UIMarkingMenu"
        page = self.stack[-1]
        name = type(page).__name__
        menu = page.item_definition.get("config_option") or page.item_definition.get(
            "label"
        )
        return f"{name}/{menu}" if menu else name

    def log_key(self, keycode: int, woke_up: bool) -> None:
        """Note a key for the recording, before the page gets it."""
        self.ui_log.key(keycode, self.stack[-1].typed_input, woke_up)

    def key_number(self, number):
        if self.help_images is not None:
            # Exit help
            self.help_images = None
            self.update()
            return

        self.stack[-1].key_number(number)

    def key_long_number(self, number: int, held: bool = False) -> None:
        """A long press of a number key. ``held``: the key is still down,
        and HOLD_END comes at the release (arrow_hold_end)."""
        if self.help_images is not None:
            # Exit help
            self.help_images = None
            self.update()
            return

        self.stack[-1].key_long_number(number, held)

    def key_plus(self):
        self.stack[-1].key_plus()

    def key_minus(self):
        self.stack[-1].key_minus()

    def key_long_square(self):
        if self.help_images is not None:
            # Exit help
            self.help_images = None
            self.update()
            return

        if self.marking_menu_stack == []:
            if self.stack[-1].marking_menu is not None:
                self.marking_menu_stack.append(self.stack[-1].marking_menu)
        else:
            self.exit_marking_menu()

        if self.marking_menu_stack != []:
            self.display_marking_menu()

    def key_square(self):
        if self.help_images is not None:
            # Exit help
            self.help_images = None
            self.update()
            return

        if self.marking_menu_stack != []:
            self.marking_menu_stack.pop()
            if self.marking_menu_stack == []:
                # Make sure we clean up
                self.exit_marking_menu()
            self.update()
            return

        self.stack[-1].key_square()

    def key_long_up(self):
        pass

    def key_long_down(self):
        pass

    def key_long_right(self):
        if getattr(self.stack[-1], "holds_arrows", False):
            # The screen moves something while RIGHT is held.
            return
        # jump to the most recent object; recent_list() is newest first
        if self.stack[-1].item_definition.get("label") != "object_details":
            recent_list = self.ui_state.recent_list()
            if len(recent_list) > 0:
                object_item_definition = {
                    "name": recent_list[0].display_name,
                    "class": UIObjectDetails,
                    "object_list": recent_list,
                    "object": recent_list[0],
                    "object_index": 0,
                    "label": "object_details",
                }
                self.add_to_stack(object_item_definition)

    def arrow_hold(self, direction: str) -> None:
        """An arrow is held down: "up", "down", "left" or "right"."""
        if self.help_images is not None or self.marking_menu_stack:
            return
        self.stack[-1].arrow_hold(direction)

    def arrow_hold_end(self) -> None:
        """The held arrow, or the key of a held long press, was released."""
        self.stack[-1].arrow_hold_end()

    def key_long_left(self):
        """
        Return to top of menu
        """
        if getattr(self.stack[-1], "holds_arrows", False):
            # The screen moves something while LEFT is held.
            return
        if self.help_images is not None:
            # Exit help
            self.help_images = None
            self.update()

        if self.marking_menu_stack:
            self.exit_marking_menu()

        self._cut_stack(1)

    def key_left(self):
        if self.help_images is not None:
            # Exit help
            self.help_images = None
            self.update()
            return

        if self.marking_menu_stack != []:
            self.mm_select(self.marking_menu_stack[-1].left)
        else:
            # always send through to currently active UIModule
            # default handler just returns True, can be
            # overrided by UIModule to perform some action before
            # being unloaded, or return False to prevent unload
            if self.stack[-1].key_left():
                self.remove_from_stack()

    def key_up(self):
        if self.help_images is not None:
            self.help_image_index = (
                self.help_image_index - 1 if self.help_image_index > 0 else 0
            )
            self.update_screen(self.help_images[self.help_image_index])
            return

        if self.marking_menu_stack != []:
            self.mm_select(self.marking_menu_stack[-1].up)
            return

        self.stack[-1].key_up()

    def key_down(self):
        if self.help_images is not None:
            self.help_image_index = (
                self.help_image_index + 1
                if self.help_image_index < len(self.help_images) - 1
                else len(self.help_images) - 1
            )
            self.update_screen(self.help_images[self.help_image_index])
            return
        if self.marking_menu_stack != []:
            self.mm_select(self.marking_menu_stack[-1].down)
        else:
            self.stack[-1].key_down()

    def key_right(self):
        if self.help_images is not None:
            # Exit help
            self.help_images = None
            self.update()
            return
        if self.marking_menu_stack != []:
            self.mm_select(self.marking_menu_stack[-1].right)
        else:
            self.stack[-1].key_right()

    def key_power(self):
        if self.help_images is not None:
            # Exit help
            self.help_images = None
            self.update()
            return

        if self.marking_menu_stack != []:
            self.exit_marking_menu()
            self.update()
            return

        self.stack[-1].key_power()

    def mm_select(self, selected_item):
        if selected_item.label == "" or not selected_item.enabled:
            # Just bail out for non active menu items
            return

        self.flash_marking_menu_option(selected_item)

        if type(selected_item.callback) is MarkingMenu:
            self.marking_menu_stack.append(selected_item.callback)
            self.display_marking_menu()
        elif selected_item.is_help:
            self.exit_marking_menu()
            self.help_images = self.stack[-1].help()
            if self.help_images is not None:
                self.help_image_index = 0
                self.update_screen(self.help_images[0])
        elif selected_item.menu_jump is not None:
            self.exit_marking_menu()
            self.jump_to_label(selected_item.menu_jump)
        else:
            try:
                if (
                    selected_item.callback(self.marking_menu_stack[-1], selected_item)
                    is True
                ):
                    # Exit marking menu
                    self.exit_marking_menu()
                    self.update()
            except BaseException:
                print(selected_item)
                print(selected_item.callback)
                print(self.marking_menu_stack)
                raise

    def serialize_current_ui_state(self) -> dict:
        """
        Serializes the current UI state for inter-process communication
        """
        if not self.stack:
            return {"error": "No active UI items"}

        try:
            # Get the currently active UI item (top of stack)
            current_ui = self.stack[-1]
            ui_type = type(current_ui).__name__

            response = {
                "ui_type": ui_type,
                "title": getattr(current_ui, "title", "Unknown"),
            }

            # Check if marking menu is active
            if self.marking_menu_stack:
                response["ui_type"] = "UIMarkingMenu"
                response["marking_menu_active"] = True

                # Get current marking menu options
                current_marking_menu = self.marking_menu_stack[-1]
                response["marking_menu_options"] = {
                    "up": {
                        "label": current_marking_menu.up.label,
                        "enabled": current_marking_menu.up.enabled,
                        "selected": current_marking_menu.up.selected,
                    },
                    "down": {
                        "label": current_marking_menu.down.label,
                        "enabled": current_marking_menu.down.enabled,
                        "selected": current_marking_menu.down.selected,
                    },
                    "left": {
                        "label": current_marking_menu.left.label,
                        "enabled": current_marking_menu.left.enabled,
                        "selected": current_marking_menu.left.selected,
                    },
                    "right": {
                        "label": current_marking_menu.right.label,
                        "enabled": current_marking_menu.right.enabled,
                        "selected": current_marking_menu.right.selected,
                    },
                }

                # Include the underlying UI state as well
                response["underlying_ui_type"] = ui_type
                response["underlying_title"] = getattr(current_ui, "title", "Unknown")
                if hasattr(current_ui, "serialize_ui_state"):
                    underlying_state = current_ui.serialize_ui_state()
                    response["underlying_ui_state"] = underlying_state
            else:
                response["marking_menu_active"] = False
                # Get type-specific state using the UI module's serialization method
                if hasattr(current_ui, "serialize_ui_state"):
                    response.update(current_ui.serialize_ui_state())

            return response
        except Exception as e:
            return {"error": f"Failed to serialize UI state: {str(e)}"}
