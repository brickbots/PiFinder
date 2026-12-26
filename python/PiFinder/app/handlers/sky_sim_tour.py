"""A sky simulator tour of an observing list: the UI selects the object that
the telescope is at or moves to."""

import logging
from typing import Any, Callable, Optional

from PiFinder.sky_sim import angular_distance
from PiFinder.ui.object_details import UIObjectDetails

logger = logging.getLogger("main")

# A tour object selects the observing list object within this distance.
TOUR_SELECT_DEG = 0.5


def select_tour_object(target: dict, ui_state: Any, menu_manager: Any) -> bool:
    """Open the object of the observing list nearest to a sky simulator
    tour target ({"name", "ra", "dec"}, J2000), within TOUR_SELECT_DEG. The
    object screen gets the observing list, so Next and Prev of the mount
    page walk the tour. It replaces an object screen on top of the stack.
    False if no object is near."""
    position = (target["ra"], target["dec"])
    objects = list(ui_state.observing_list() or [])
    best, best_distance = None, TOUR_SELECT_DEG
    for index, obj in enumerate(objects):
        distance = angular_distance((obj.ra, obj.dec), position)
        if distance <= best_distance:
            best, best_distance = index, distance
    if best is None:
        logger.info("Sky simulator: %s is not in the observing list", target["name"])
        return False
    if menu_manager.stack[-1].item_definition.get("label") == "object_details":
        menu_manager.remove_from_stack()
    menu_manager.add_to_stack(
        {
            "name": objects[best].display_name,
            "class": UIObjectDetails,
            "object": objects[best],
            "object_list": objects,
            "object_index": best,
            "label": "object_details",
        }
    )
    return True


class SkySimTour:
    """Follows the sky simulator status in the snapshot of each frame.

    `snapshot` gives the shared state snapshot of the current frame.
    `last_target` is the tour object that the UI selected last.
    """

    def __init__(
        self,
        snapshot: Callable[[], Any],
        ui_state: Any,
        menu_manager: Any,
        power_manager: Any,
    ) -> None:
        self.snapshot = snapshot
        self.ui_state = ui_state
        self.menu_manager = menu_manager
        self.power_manager = power_manager
        self.last_target: Optional[dict] = None

    def tick(self) -> None:
        sim_status = self.snapshot().sky_sim()
        if sim_status and sim_status.get("moving"):
            # The simulated telescope moves: on a real PiFinder the
            # IMU sees that and keeps it awake.
            self.power_manager.register_activity()
        tour_target = None
        if sim_status and sim_status.get("select"):
            tour_target = sim_status.get("target")
        if tour_target != self.last_target:
            self.last_target = tour_target
            if tour_target and "ra" in tour_target:
                if select_tour_object(tour_target, self.ui_state, self.menu_manager):
                    # A new object on the screen, as after a key.
                    self.power_manager.register_activity()
