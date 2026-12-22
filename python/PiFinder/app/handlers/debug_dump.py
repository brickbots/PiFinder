"""The image snapshot (ALT_LEFT) and the debug snapshot (ALT_RIGHT) keys."""

import json
import logging
import pickle
import time
import uuid
from typing import Any

from PIL import ImageOps

from PiFinder import utils
from PiFinder.image_util import subtract_background
from PiFinder.keyboard_interface import KeyboardInterface

logger = logging.getLogger("main")


class DebugDump:
    """Saves the camera image to utils.debug_dump_dir. ALT_RIGHT also saves
    the screen, the solution, the location, the time and the UI state.

    The key waits three seconds in the loop before the image, so that the
    vibration of the key press can pass.
    """

    def __init__(
        self,
        camera_image: Any,
        menu_manager: Any,
        shared_state: Any,
        ui_state: Any,
        console: Any,
    ) -> None:
        self.camera_image = camera_image
        self.menu_manager = menu_manager
        self.shared_state = shared_state
        self.ui_state = ui_state
        self.console = console

    def __call__(self, keycode: int) -> None:
        menu_manager = self.menu_manager
        dump_dir = utils.debug_dump_dir
        # Image snapshot (ALT_LEFT) or Debug snapshot (ALT_RIGHT)
        uid = str(uuid.uuid1()).split("-")[0]

        # Wait three seconds, so that the vibration of the key press can
        # pass before the image. The loop waits too, on purpose: a key of
        # the wait runs on the next pass.
        menu_manager.message("Saving: 2", 1)
        time.sleep(1)
        menu_manager.message("Saving: 1", 1)
        time.sleep(1)
        menu_manager.message("Saving...", 1)
        time.sleep(1)
        debug_image = self.camera_image.copy()

        # Always save images for both ALT_LEFT and ALT_RIGHT
        debug_image.save(f"{dump_dir}/{uid}_raw.png")
        debug_image = subtract_background(debug_image)
        debug_image = debug_image.convert("RGB")
        debug_image = ImageOps.autocontrast(debug_image)
        debug_image.save(f"{dump_dir}/{uid}_sub.png")

        if keycode == KeyboardInterface.ALT_RIGHT:
            # Additional debug information only for ALT_RIGHT
            # current screen
            ss = menu_manager.stack[-1].screen.copy()
            debug_solution = self.shared_state.solution()
            debug_location = self.shared_state.location()
            debug_dt = self.shared_state.datetime()

            ss.save(f"{dump_dir}/{uid}_screenshot.png")

            with open(f"{dump_dir}/{uid}_solution.dbg", "w") as f:
                f.write(str(debug_solution))

            with open(f"{dump_dir}/{uid}_location.dbg", "w") as f:
                f.write(str(debug_location))

            if debug_dt is not None:
                with open(f"{dump_dir}/{uid}_datetime.json", "w") as f:
                    json.dump(debug_dt.isoformat(), f, indent=4)

            # Dump shared state
            # shared_state.serialize(
            #    f"{utils.debug_dump_dir}/{uid}_sharedstate.pkl"
            # )

            # Dump UI State
            with open(f"{dump_dir}/{uid}_uistate.pkl", "wb") as f:
                pickle.dump(self.ui_state, f)

            self.console.write(f"Debug dump: {uid}")
            logger.info(f"Debug dump: {uid}")
            menu_manager.message("Debug Info Saved", timeout=1)
        else:
            # ALT_LEFT - just image saved
            self.console.write(f"Image saved: {uid}")
            logger.info(f"Image saved: {uid}")
            menu_manager.message("Image Saved", timeout=1)
