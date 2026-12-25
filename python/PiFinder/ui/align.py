#!/usr/bin/python
# -*- coding:utf-8 -*-
# mypy: ignore-errors
"""
This module contains all the UI Module classes

"""

import queue
import time
import numpy as np
from PIL import ImageChops

from PiFinder.i18n import N_
from PiFinder.ui.marking_menus import MarkingMenuOption, MarkingMenu
from PiFinder import plot
from PiFinder.optics import OpticalTrainResolver
from PiFinder.types.positioning import AlignCancel, AlignOnRaDec, AlignedResult
from PiFinder.ui.base import UIModule
from PiFinder.ui.chart import get_chart_rotation_angle

# Native camera/solver frame size. target_pixel is stored in this (square)
# pixel space (see SharedStateObj.target_pixel, documented as 512x512); the
# preview/align screens scale it down to the display resolution.
CAMERA_NATIVE_RES = 512


def align_on_radec(ra, dec, command_queues, config_object, shared_state) -> bool:
    """
    Handles the intricacies of:
    * Telling the solver to figure out alignment pixel
    * Wait for it to be done
    * Set the config item and the shared state
    * return True on success, False on timeout / failure
    """

    # Clear out any pending responses
    while True:
        try:
            command_queues["align_response"].get(block=False)
        except queue.Empty:
            break

    # Send command to solver to work out the camera pixel for this target
    command_queues["align_command"].put(AlignOnRaDec(ra=ra, dec=dec))

    response: AlignedResult | None = None
    start_time = time.monotonic()
    while response is None:
        if time.monotonic() - start_time > 2:
            command_queues["align_command"].put(AlignCancel())
            command_queues["console"].put(_("Align Timeout"))
            return False

        try:
            response = command_queues["align_response"].get(block=False)
        except queue.Empty:
            response = None

    target_pixel = response.as_target_pixel()
    if target_pixel[0] == -1:
        # Failed to align
        return False

    # success, set all the things...
    command_queues["console"].put(_("Alignment Set"))
    shared_state.set_target_pixel(target_pixel)
    config_object.save_target_pixel(target_pixel)
    return True


class UIAlign(UIModule):
    # NOTE: This is very similar to UIChart.update. Can we encapsulate the common parts?
    __title__ = N_("ALIGN")
    __help_name__ = "align"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.last_update = 0
        self.starfield = plot.Starfield(self.colors, self.display_class.resolution)
        # The shaded frustum marks what the camera can actually see, so it has
        # to follow the fitted optical train rather than a constant. Resolved
        # per frame (memoized) so a lens change shows up without a restart.
        self._optical_train = OpticalTrainResolver()
        self.solution = None
        self.fov_list = [5, 10.2, 20, 30, 60]
        self.fov_index = 1
        self.fov_set_time = time.monotonic()
        self.fov_target_time = None
        self.desired_fov = self.fov_list[self.fov_index]
        self.fov = self.desired_fov
        self.set_fov(self.desired_fov)
        self.align_mode = False
        self.visible_stars = None
        self.star_list = np.empty((0, 2))
        self.alignment_star = None
        self.marker_position = self._target_pixel_marker()

        # Marking menu definition
        self.marking_menu = MarkingMenu(
            left=MarkingMenuOption(),
            down=MarkingMenuOption(),
            right=MarkingMenuOption(),
        )

    def draw_reticle(self):
        """
        draw the reticle if desired
        """
        brightness = self.config_object.get_option("chart_reticle", 128)
        if brightness == 0:
            # None....
            return

        # No solution yet (initial state before first successful solve)
        if not self.solution or not self.solution.has_pointing():
            return

        aligned = self.solution.pointing.aligned.estimate
        reticle_position = self.starfield.radec_to_xy(aligned.RA, aligned.Dec)

        fov = self.fov
        for circ_deg in [4, 2, 0.5]:
            circ_rad = ((circ_deg / fov) * self.display_class.fov_res) / 2
            bbox = [
                reticle_position[0] - circ_rad,
                reticle_position[1] - circ_rad,
                reticle_position[0] + circ_rad,
                reticle_position[1] + circ_rad,
            ]
            self.draw.arc(bbox, 20, 70, fill=self.colors.get(brightness))
            self.draw.arc(bbox, 110, 160, fill=self.colors.get(brightness))
            self.draw.arc(bbox, 200, 250, fill=self.colors.get(brightness))
            self.draw.arc(bbox, 290, 340, fill=self.colors.get(brightness))

    def draw_marker(self):
        """
        draw the reticle if desired
        """
        if not self.solution:
            return

        if self.alignment_star is not None:
            # update the marker position
            self.marker_position = self.starfield.radec_to_xy(
                self.alignment_star["ra_degrees"], self.alignment_star["dec_degrees"]
            )

        x_pos = round(self.marker_position[0])
        y_pos = round(self.marker_position[1])

        # Draw cross
        self.draw.line(
            [x_pos, y_pos - 8, x_pos, y_pos - 3],
            fill=self.colors.get(255),
        )
        self.draw.line(
            [x_pos, y_pos + 3, x_pos, y_pos + 8],
            fill=self.colors.get(255),
        )
        self.draw.line(
            [x_pos - 8, y_pos, x_pos - 3, y_pos],
            fill=self.colors.get(255),
        )

        self.draw.line(
            [x_pos + 3, y_pos, x_pos + 8, y_pos],
            fill=self.colors.get(255),
        )

    def _target_pixel_marker(self):
        """The active alignment point, in display space, as (x, y).

        target_pixel is (Y, X) in native camera space. It belongs to the
        active telescope, so this is read again each time align mode starts
        rather than once at preload.
        """
        target_pixel = self.config_object.active_target_pixel()
        return (
            target_pixel[1] * self.display_class.resX / CAMERA_NATIVE_RES,
            target_pixel[0] * self.display_class.resY / CAMERA_NATIVE_RES,
        )

    def set_fov(self, fov):
        self.fov = fov
        self.starfield.set_fov(fov)
        return

        # TODO: Fix zoom animation
        self.starting_fov = self.fov
        self.fov_starting_time = time.monotonic()
        self.desired_fov = fov

    def animate_fov(self):
        # TODO: Fix zoom animation
        return
        if self.fov == self.desired_fov:
            return

        fov_progress = (time.monotonic() - self.fov_starting_time) * 20
        if self.desired_fov > self.starting_fov:
            current_fov = self.starting_fov + fov_progress
            if current_fov > self.desired_fov:
                current_fov = self.desired_fov
        else:
            current_fov = self.starting_fov - fov_progress
            if current_fov < self.desired_fov:
                current_fov = self.desired_fov
        self.fov = current_fov
        self.starfield.set_fov(current_fov)

    def update(self, force=False):
        if force:
            self.last_update = 0

        if self.snapshot.solve_state():
            self.animate_fov()
            constellation_brightness = 64
            self.solution = self.snapshot.solution()
            last_estimate_time = self.solution.estimate_time

            if self.solution_is_new(last_estimate_time) or force:
                if self.align_mode:
                    # We want to use the CAMERA solve as
                    # it's not updated by the IMU and we'll be moving
                    # the reticle to the star
                    chart_center = self.solution.pointing.camera.solve
                else:
                    chart_center = self.solution.pointing.camera.estimate

                orientation = get_chart_rotation_angle(
                    chart_center.RA,
                    chart_center.Dec,
                    chart_coord_sys=self.config_object.get_option("chart_coord_sys"),
                    location=self.snapshot.location(),
                    dt=self.snapshot.datetime(),
                )
                chart_rot_angle = orientation.rot_deg if orientation else None
                # The frustum marks what the camera images, so it follows the
                # fitted optical train. It also decides which stars come back
                # as visible_stars, and an alignment star the camera cannot
                # see is no use.
                camera_fov = self._optical_train.resolve(
                    self.snapshot.camera_type(),
                    self.snapshot.camera_lens(),
                ).fov_degrees
                # This needs to be called first to set RA/DEC/chart_rot_angle
                image_obj, self.visible_stars = self.starfield.plot_starfield(
                    chart_center.RA,
                    chart_center.Dec,
                    chart_rot_angle,
                    constellation_brightness,
                    shade_frustrum=True,
                    camera_fov=camera_fov,
                )

                image_obj = ImageChops.multiply(
                    image_obj.convert("RGB"), self.colors.red_image
                )
                self.screen.paste(image_obj)

                self.last_update = last_estimate_time
                # draw_reticle if we have a camera solve
                if self.align_mode:
                    self.draw_marker()
                else:
                    self.draw_reticle()

                # draw the help text
                if not self.align_mode:
                    # TRANSLATORS: hint bar; preserve leading spaces for layout
                    hint_text = _("  {icon} START ALIGN").format(icon=self._SQUARE_)
                elif self.alignment_star is None:
                    # TRANSLATORS: hint bar; {icon} is a directional-arrows glyph
                    hint_text = _("{icon} SELECT STAR").format(icon=self._ARROWS_)
                else:
                    # TRANSLATORS: hint bar; {icon} is the SQUARE button glyph
                    hint_text = _("{icon} SAVE / 0 CANCEL").format(icon=self._SQUARE_)
                self.draw.text(
                    (15, self.display_class.resY - self.fonts.base.height - 2),
                    hint_text,
                    font=self.fonts.base.font,
                    fill=self.colors.get(255),
                )
            elif last_estimate_time is None:
                self.plot_no_solve()
        else:
            self.plot_no_solve()

        return self.screen_update(title_bar=not self.align_mode)

    def plot_no_solve(self):
        """Plot message: Can't plot No solve yet"""
        # No star field on screen: no star to choose, so no align mode.
        self.visible_stars = None
        self.align_mode = False
        self.draw.rectangle(
            [0, 0, self.display_class.resX, self.display_class.resY],
            fill=self.colors.get(0),
        )
        self.draw.text(
            (16, self.display_class.titlebar_height + 10),
            _("Can't plot"),
            font=self.fonts.large.font,
            fill=self.colors.get(255),
        )
        self.draw.text(
            (
                26,
                self.display_class.titlebar_height + 10 + self.fonts.large.height + 4,
            ),
            _("No Solve Yet"),
            font=self.fonts.base.font,
            fill=self.colors.get(255),
        )

    def change_fov(self, direction):
        self.fov_index += direction
        if self.fov_index < 0:
            self.fov_index = 0
        if self.fov_index >= len(self.fov_list):
            self.fov_index = len(self.fov_list) - 1
        self.set_fov(self.fov_list[self.fov_index])
        self.update(force=True)

    def switch_align_star(self, direction: str) -> None:
        # iterate through all stars with screen coord on the requested
        # side of the screen, find the closest, set those coordinates
        mag_limit = 5.5

        # This 'pushes' the target in the direction of the
        # arrow press to bias the closeness in that direction
        offset_bias = 1

        # filter with numpy
        # mag /screen limits
        candidate_stars = self.visible_stars
        candidate_stars = candidate_stars[
            (
                (candidate_stars["x_pos"] > 0)
                & (candidate_stars["x_pos"] < self.display_class.resolution[0])
                & (candidate_stars["y_pos"] > 0)
                & (candidate_stars["y_pos"] < self.display_class.resolution[1])
                & (candidate_stars["magnitude"] < mag_limit)
            )
        ]
        if direction == "up":
            candidate_stars = candidate_stars[
                (candidate_stars["y_pos"] < self.marker_position[1] - offset_bias)
            ]
        if direction == "down":
            candidate_stars = candidate_stars[
                (candidate_stars["y_pos"] > self.marker_position[1] + offset_bias)
            ]
        if direction == "left":
            candidate_stars = candidate_stars[
                (candidate_stars["x_pos"] < self.marker_position[0] - offset_bias)
            ]

        if direction == "right":
            candidate_stars = candidate_stars[
                (candidate_stars["x_pos"] > self.marker_position[0] + offset_bias)
            ]

        if len(candidate_stars) == 0:
            return

        # calculate distance in screen space
        candidate_stars = candidate_stars.assign(
            distance=np.hypot(
                candidate_stars["x_pos"] - self.marker_position[0],
                candidate_stars["y_pos"] - self.marker_position[1],
            )
        )

        candidate_stars = candidate_stars.sort_values("distance")

        # look for stars that are within the 'cone' of the
        # direction pressed
        found_star = False
        for i in range(len(candidate_stars)):
            test_star = candidate_stars.iloc[i]
            x_delta = abs(test_star["x_pos"] - self.marker_position[0])
            y_delta = abs(test_star["y_pos"] - self.marker_position[1])

            if direction == "up" or direction == "down":
                if y_delta > x_delta:
                    found_star = True
                    self.alignment_star = test_star
                    break

            if direction == "left" or direction == "right":
                if x_delta > y_delta:
                    found_star = True
                    self.alignment_star = test_star
                    break

        if not found_star:
            self.alignment_star = candidate_stars.iloc[0]

        self.marker_position = (
            self.alignment_star["x_pos"],
            self.alignment_star["y_pos"],
        )

        self.update(force=True)

        return

    def key_plus(self):
        # if not self.align_mode:
        self.change_fov(-1)

    def key_minus(self):
        # if not self.align_mode:
        self.change_fov(1)

    def key_square(self):
        if self.align_mode:
            self.align_mode = False

            if self.alignment_star is not None:
                self.message(_("Aligning..."), 0.1)
                if align_on_radec(
                    self.alignment_star["ra_degrees"],
                    self.alignment_star["dec_degrees"],
                    self.command_queues,
                    self.config_object,
                    self.shared_state,
                ):
                    self.message(_("Aligned!"), 1)
                else:
                    self.message(_("Alignment failed"), 2)
        elif self.visible_stars is not None:
            self.align_mode = True
            # Start from the active telescope's point with no star chosen.
            # A star left over from an earlier alignment would pull the
            # marker back to it in draw_marker(), and SQUARE would then
            # re-align on that old star -- onto whichever telescope is now
            # active.
            self.alignment_star = None
            self.marker_position = self._target_pixel_marker()
        self.update(force=True)

    def key_up(self):
        if self.align_mode:
            self.switch_align_star("up")

    def key_down(self):
        if self.align_mode:
            self.switch_align_star("down")

    def key_right(self):
        if self.align_mode:
            self.switch_align_star("right")

    def key_left(self):
        if self.align_mode:
            self.switch_align_star("left")
            return False
        return True

    def key_number(self, number):
        if self.align_mode:
            if number == 1:
                # reset reticle to center
                center_pixel = (CAMERA_NATIVE_RES // 2, CAMERA_NATIVE_RES // 2)
                self.shared_state.set_target_pixel(center_pixel)
                self.config_object.save_target_pixel(center_pixel)
                self.marker_position = (
                    self.display_class.centerX,
                    self.display_class.centerY,
                )
                self.update(force=True)
                self.align_mode = False
            if number == 0:
                # cancel without changing alignment
                self.align_mode = False
                self.update(force=True)

    def solution_is_new(self, last_estimate_time):
        """
        Returns True if the solution (coordinates) is valid and new since
        last_estimate_time.
        """
        if last_estimate_time is None or self.last_update is None:
            return False
        if not last_estimate_time or last_estimate_time == self.last_update:
            return False
        if not self.solution.has_pointing():
            return False

        return True  # Solution is valid and new
