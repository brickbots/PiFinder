#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
This module is the solver
* runs loop looking for new images
* tries to solve them
* If solved, emits solution into queue

"""

from PiFinder.multiproclogging import MultiprocLogging
import queue
import numpy as np
import time
import logging
from time import perf_counter as precision_timestamp
import os
import platform
import shutil
import socket
import subprocess
import threading
from multiprocessing import shared_memory
from typing import Dict, Optional, Tuple
import grpc

from PiFinder import config
from PiFinder import state_utils
from PiFinder.solve_geometry import (
    DISPLAY_FRAME_SIZE,
    OpticalCalibration,
    SolveGeometry,
    identity_geometry,
)
from PiFinder import utils
from PiFinder import timez
from PiFinder.solver_choice import SolverSelector
from PiFinder.optics import OpticalTrainResolver
from PiFinder.sqm import SQM as SQMCalculator

from PiFinder.sqm.wings import WingEstimator
from PiFinder.sqm.clouds import CloudEstimator
from PiFinder.sqm.black_level import BlackLevelTracker
from PiFinder.sqm.airglow import AirglowTracker, sample_diagnostics
from PiFinder.sqm.radiometer import (
    RadiometerAccumulator,
    analogue_gain_ratio,
    extract_photometry_image,
)
from PiFinder.state import SQM as SQMState
from PiFinder.types.positioning import (
    AlignCancel,
    AlignOnRaDec,
    AlignedResult,
    AlignmentResult,
    FailedSolve,
    Pointing,
    ReloadSqmCalibration,
    SelectSolver,
    SolveDiagnostics,
    SuccessfulSolve,
)

import tetra3
from tetra3 import cedar_detect_client

logger = logging.getLogger("Solver")

# The primary radiometer publishes only after a new frame, capped at 1 Hz.
SQM_CALCULATION_INTERVAL_SECONDS = 1.0
# Solved stellar photometry is a slower transmission/cloud/dew diagnostic. It
# need not track the five-second primary radiometer publication cadence.
SQM_STELLAR_DIAGNOSTIC_INTERVAL_SECONDS = 10.0


def create_sqm_calculator(shared_state):
    """Create a new SQM calculator instance with current calibration.

    Photometry always runs on the raw linear frame (green channel for Bayer
    sensors); the 8-bit processed image is for solving/display only.
    """
    camera_type = shared_state.camera_type()
    logger.info(f"Creating raw-green SQM calculator for camera: {camera_type}")
    return SQMCalculator(camera_type=camera_type)


def _extract_raw_photometry_image(raw, profile):
    """Build the linear photometry image from the stored raw frame.

    For Bayer sensors (SRGGB*) returns the averaged green channel (half-res);
    for mono sensors returns the raw frame as-is. Returns None on any shape/
    dtype problem so the caller can skip the SQM cycle.
    """
    return extract_photometry_image(raw, profile)


def _scaled_photometry_radii(
    scale, aperture_radius=5, inner_radius=10, outer_radius=18
):
    """Convert photometry radii from solve-image (512px) pixels to the
    photometry image's own pitch.

    The radii were tuned on the ~1.0-scale Bayer-green images (imx462: 490px).
    On the full-res mono imx296 (scale 2.125) the unscaled r=5 aperture holds
    only ~85% of a star's flux and the annuli land on the PSF itself, biasing
    every local sky estimate. The floors keep the geometry ordered
    (aperture < inner < outer) at any scale.
    """
    aperture = max(1, round(aperture_radius * scale))
    inner = max(aperture + 1, round(inner_radius * scale))
    outer = max(inner + 2, round(outer_radius * scale))
    return aperture, inner, outer


def project_solution_to_display(solution: dict, geometry: SolveGeometry) -> dict:
    """Re-express a full-frame solve in display-frame (512x512) coordinates.

    Everything downstream of the solver -- SQM photometry, the preview overlay,
    the alignment marker -- is written against the 512x512 display frame. SQM in
    particular then scales those centroids onto the raw photometry image and
    derotates them, a chain that only works if it starts from display-frame
    pixels. So a full-frame solve is mapped back here, once, and the projected
    copy is what the rest of the system sees.

    Matched stars outside the square crop are dropped along with their catalogue
    counterparts: they contributed to the solve, which is the point, but they
    have no pixels in the crop for photometry to measure.

    The pointing itself (RA/Dec/Roll and target sky coordinates) is
    frame-independent: both frames are concentric and share the same "up".
    """
    if not geometry.full_frame:
        return solution

    # A failed solve comes back with every value None. There is nothing to
    # project; the caller forwards it unchanged and builds a FailedSolve from
    # it. Without this the solver raises on every starless frame -- which is
    # most of them indoors, at dusk, or under cloud.
    if solution.get("FOV") is None:
        return solution

    projected = dict(solution)
    projected["FOV"] = geometry.display_fov(solution["FOV"])

    centroids = np.asarray(solution.get("matched_centroids") or [], dtype=float)
    stars = np.asarray(solution.get("matched_stars") or [], dtype=float)
    if len(centroids):
        mapped = geometry.solve_to_display_array(centroids)
        inside = _inside_display(mapped)
        projected["matched_centroids"] = mapped[inside].tolist()
        projected["matched_stars"] = stars[inside].tolist()
        # SQM looks up each matched star's colour by this ID, by index, so
        # it must keep the same stars as the two lists above.
        cat_ids = solution.get("matched_catID")
        if cat_ids is not None:
            projected["matched_catID"] = [
                cat_id for cat_id, keep in zip(cat_ids, inside) if keep
            ]

    # Alignment returns the image position of a requested sky coordinate; the
    # UI stores it straight back as target_pixel, so it has to come back in
    # display-frame pixels.
    y_target = solution.get("y_target")
    x_target = solution.get("x_target")
    if y_target is not None and x_target is not None:
        y_display, x_display = geometry.solve_to_display((y_target, x_target))
        if 0 <= y_display < DISPLAY_FRAME_SIZE and 0 <= x_display < DISPLAY_FRAME_SIZE:
            projected["y_target"] = y_display
            projected["x_target"] = x_display
        else:
            # On the sensor but outside the crop: no display pixel to align on.
            projected["y_target"] = None
            projected["x_target"] = None

    return projected


def _inside_display(points_yx: np.ndarray) -> np.ndarray:
    """Mask of the ``(N, 2)`` display-frame points that lie on the frame."""
    return (
        (points_yx[:, 0] >= 0)
        & (points_yx[:, 0] < DISPLAY_FRAME_SIZE)
        & (points_yx[:, 1] >= 0)
        & (points_yx[:, 1] < DISPLAY_FRAME_SIZE)
    )


def centroids_on_display(centroids, geometry: SolveGeometry) -> list:
    """The detected centroids that fall on the display frame, in its pixels.

    SQM masks every detected star out of its background annuli, on the
    photometry image of the display frame. Centroids from a full-frame solve
    must be mapped first, and the ones outside the crop have no pixels there.
    """
    if not geometry.full_frame or len(centroids) == 0:
        return list(centroids)
    mapped = geometry.solve_to_display_array(np.asarray(centroids, dtype=float))
    return mapped[_inside_display(mapped)].tolist()


class SolveFrames:
    """Chooses the frame, the mapping and the calibration for each exposure.

    The camera says in each frame's metadata (``solve_full_frame``) whether
    it wrote a full solve frame to ``solve_image``. Otherwise the solve uses
    ``camera_image``, the display frame: Test Mode, a camera with no sensor
    profile, or the option turned off. The two can change from one frame to
    the next, so the choice is made per frame.

    Each frame keeps its own calibration, and so does each answer to "did
    the frames come through this device's optics". A measured FOV and
    distortion belong to one frame size, because tetra3 states both against
    the image width. Test Mode changes both the frame and that answer, so a
    visit to Test Mode does not lose the full frame's calibration. When the
    optical train itself changes, every calibration is discarded: the FOV
    gate comes from the train, and a stale gate looks exactly like a defocus.
    """

    def __init__(self) -> None:
        self.display = identity_geometry()
        self._full: Optional[SolveGeometry] = None
        self._full_published: Optional[dict] = None
        # Keyed by (full_frame, train_known).
        self._calibrations: Dict[Tuple[bool, bool], OpticalCalibration] = {}
        self._train = None

    def discard_calibrations(self) -> None:
        """Measure again: two solvers do not fit the same FOV and distortion."""
        self._calibrations.clear()

    def select(
        self, shared_state, metadata: dict, train, train_known: bool
    ) -> Tuple[SolveGeometry, OpticalCalibration]:
        if train != self._train:
            self._train = train
            self._calibrations.clear()

        geometry = self.display
        if metadata.get("solve_full_frame"):
            published = shared_state.solve_geometry()
            if published != self._full_published:
                self._full_published = published
                self._full = (
                    None if published is None else SolveGeometry.from_dict(published)
                )
                for key in [key for key in self._calibrations if key[0]]:
                    del self._calibrations[key]
            if self._full is not None:
                geometry = self._full

        key = (geometry.full_frame, train_known)
        calibration = self._calibrations.get(key)
        if calibration is None:
            # train is None for frames that did not come through this
            # device's optics: the calibration then gates nothing. See
            # docs/adr/0029.
            calibration = OpticalCalibration.for_train(
                geometry, train if train_known else None
            )
            self._calibrations[key] = calibration
            logger.info(
                "Solving %dx%d frames, %s",
                geometry.solve_width,
                geometry.solve_height,
                calibration.describe(),
            )
        return geometry, calibration


def _scale_solution_centroids(solution, scale):
    """Return a shallow copy of solution with matched_centroids scaled.

    The solve runs on the 512x512 processed image; the raw photometry image has a
    different pixel pitch, so the matched star positions must be rescaled to it.
    """
    scaled = dict(solution)
    mc = np.asarray(solution["matched_centroids"], dtype=np.float64) * scale
    scaled["matched_centroids"] = mc
    return scaled


def _derotate_centroids(points, rotation_deg, size):
    """Map (y, x) centroids from the display-rotated solve image back onto
    the unrotated raw frame's pixel grid.

    The camera process rotates the solve/display image by ``rotation_deg``
    (PIL CCW) relative to the raw it stores in shared state; photometry runs
    on the raw, so star positions must be counter-rotated or every aperture
    lands on the wrong sky (SQM then reads magnitudes too bright).

    Args:
        points: (N, 2) array of (y, x) positions in the rotated image.
        rotation_deg: degrees the solve image was rotated (PIL CCW).
        size: side length of the (square) pixel grid the points live on.
    """
    pts = np.asarray(points, dtype=np.float64)
    k = int(rotation_deg) % 360
    y, x = pts[:, 0], pts[:, 1]
    m = size - 1
    if k == 0:
        return pts
    if k == 90:
        # solve = raw rotated 90 CCW: raw_y = x, raw_x = m - y
        return np.stack([x, m - y], axis=1)
    if k == 180:
        return np.stack([m - y, m - x], axis=1)
    if k == 270:
        # solve = raw rotated 270 CCW: raw_y = m - x, raw_x = y
        return np.stack([m - x, y], axis=1)
    # Arbitrary angle: rotate about the image centre. PIL's rotate(a) fills
    # dest(x2, y2) from src at c + R(a)·(p2 − c) in (x, y) with y down.
    c = m / 2.0
    a = np.radians(k)
    dx, dy = x - c, y - c
    rx = c + np.cos(a) * dx - np.sin(a) * dy
    ry = c + np.sin(a) * dx + np.cos(a) * dy
    return np.stack([ry, rx], axis=1)


def _fov_gate_bounds(train, geometry=None):
    """``(low, high)`` degrees of a train's FOV gate, for logging.

    The train states the display frame's field. Pass ``geometry`` to state the
    gate on the frame the solver is actually given, which on full frame is the
    wider one -- that is the number tetra3 gates against.
    """
    estimate, max_error = train.solver_fov_params()
    low, high = estimate - max_error, estimate + max_error
    if geometry is not None:
        low, high = geometry.solve_fov(low), geometry.solve_fov(high)
    return low, high


def _warn_if_outside_solver_database(t3, train, geometry=None) -> None:
    """Log when the pattern database cannot cover this train's field of view.

    The database is built over a fixed field-of-view range. A train outside it
    produces no solves at all -- not a degraded solve rate -- and the symptom
    at the UI is indistinguishable from an exposure problem, so say it plainly
    in the log once rather than leaving it to be inferred.

    Full frame widens the field, so the gate is checked on the solve frame:
    a train comfortably inside the database on the square crop can sit above
    its upper bound once the crop comes off.
    """
    try:
        props = t3.database_properties
        db_min, db_max = float(props["min_fov"]), float(props["max_fov"])
    except (AttributeError, KeyError, TypeError, ValueError):
        return
    low, high = _fov_gate_bounds(train, geometry)
    if high < db_min or low > db_max:
        logger.error(
            "FOV gate [%.2f, %.2f] deg lies outside the solver database's "
            "[%.2f, %.2f] deg: no frame can solve. Check the configured lens "
            "(%s) matches the one fitted.",
            low,
            high,
            db_min,
            db_max,
            train.lens.menu_label,
        )


def update_radiometric_sqm(
    shared_state,
    sqm_calculator,
    accumulator,
    sample,
    calculation_interval_seconds=1.0,
    now=None,
    black_level_tracker=None,
    airglow_tracker=None,
    field_width_degrees=None,
):
    """Collect every frame and publish a solve-independent value at cadence."""
    from datetime import datetime

    current_time = time.time() if now is None else float(now)

    noise = sqm_calculator.noise_floor_estimator

    def tracked_or_static_bias():
        # The in-session intercept supersedes any static bias, wizard-measured
        # or profile: the OB clamp level moves with sensor state, so a stored
        # constant goes stale while the tracker measures the running session's
        # own frames — bounded by its stderr, deviation-band, and lease gates.
        # The wander is negligible over a city background but worth
        # 0.2–0.4 mag (and dead short-exposure frames) at a dark site.
        if black_level_tracker is not None:
            tracked = black_level_tracker.pedestal()
            if tracked is not None:
                return tracked
        return sqm_calculator.profile.bias_offset

    def pedestal_for_exposure(exposure_sec):
        bias = tracked_or_static_bias()
        if not noise.dark_current_calibrated:
            return bias
        # Dark current stays the wizard's: the intercept fit cannot separate
        # dark from sky (both are linear in exposure).
        return bias + sqm_calculator.profile.dark_current_rate * exposure_sec

    if sample is not None:
        sample = dict(sample)
    if airglow_tracker is not None and sample is not None:
        optical_black = sample.get("optical_black_pedestal")
        if optical_black is not None and np.isfinite(optical_black):
            colour_pedestal = float(optical_black)
            colour_pedestal_source = "optical_black"
        else:
            colour_pedestal = pedestal_for_exposure(float(sample["exposure_sec"]))
            colour_pedestal_source = "tracked_or_calibrated"
        diagnostic = sample_diagnostics(
            sample, airglow_tracker.camera_type, colour_pedestal
        )
        diagnostic["pedestal_source"] = colour_pedestal_source
        sample["airglow_diagnostic"] = diagnostic
        if diagnostic["valid"]:
            sample["paired_pedestal"] = colour_pedestal
            sample["spectral_floor"] = diagnostic["correction_adu_per_sec"]
            sample["paired_radiometric_zero_point"] = diagnostic["paired_zero_point"]

    fresh_sample = accumulator.add(sample)
    if black_level_tracker is not None and fresh_sample:
        cloudy_now = shared_state.sqm_details().get("cloud_flag") is True
        black_level_tracker.add_sample(
            float(sample["exposure_sec"]),
            float(sample["background_per_pixel"]),
            stable=not cloudy_now,
            gain_ratio=analogue_gain_ratio(sample, sqm_calculator.profile),
        )
    if airglow_tracker is not None and fresh_sample:
        airglow_tracker.add_sample(
            sample, float(sample["airglow_diagnostic"]["pedestal"])
        )

    current_sqm = shared_state.sqm()
    if current_sqm.last_update is not None:
        try:
            last_update = datetime.fromisoformat(current_sqm.last_update).timestamp()
            if current_time - last_update < calculation_interval_seconds:
                return False
        except (ValueError, AttributeError):
            logger.warning("Failed to parse SQM timestamp, recalculating")

    sqm_value, details = accumulator.estimate(
        sqm_calculator.profile,
        current_time,
        pedestal_for_exposure=pedestal_for_exposure,
        field_width_degrees=field_width_degrees,
    )
    if sqm_value is None:
        previous = shared_state.sqm_details()
        details["window_radiometer"] = accumulator.dump()
        if black_level_tracker is not None:
            details["window_black_level"] = black_level_tracker.dump()
        if airglow_tracker is not None:
            details["window_airglow"] = airglow_tracker.dump()
        shared_state.set_sqm_details({**previous, **details})
        return False

    previous = shared_state.sqm_details()
    diagnostic_at = previous.get("transmission_diagnostic_at")
    diagnostic_age = current_time - diagnostic_at if diagnostic_at is not None else None
    if (
        previous.get("optics_attenuation_candidate")
        and diagnostic_age is not None
        and 0 <= diagnostic_age <= 15.0
    ):
        deficit = previous.get("transmission_deficit")
        if deficit is not None and 0.0 < deficit <= 2.0:
            details["sqm_radiometric_uncorrected"] = sqm_value
            details["optics_attenuation_correction"] = -float(deficit)
            sqm_value -= float(deficit)

    if black_level_tracker is not None:
        tracked, tracked_stderr, _ = black_level_tracker.state()
        # pedestal() applies the lease; the flag must reflect what the
        # publication actually used, not the raw last fit.
        details["black_level_tracked"] = black_level_tracker.pedestal() is not None
        details["black_level_pedestal"] = tracked
        details["black_level_stderr"] = tracked_stderr
        details["window_black_level"] = black_level_tracker.dump()
    if airglow_tracker is not None:
        details["window_airglow"] = airglow_tracker.dump()
    details["window_radiometer"] = accumulator.dump()
    details["measurement_role"] = "primary_radiometer"
    shared_state.set_sqm_details({**previous, **details})
    shared_state.set_sqm(
        SQMState(
            value=sqm_value,
            source="Radiometer",
            last_update=timez.local_now().isoformat(),
        )
    )
    logger.info("Radiometric SQM updated: %.2f mag/arcsec²", sqm_value)
    return True


def update_sqm(
    shared_state,
    sqm_calculator,
    centroids,
    solution,
    exposure_sec,
    altitude_deg,
    calculation_interval_seconds=5.0,
    aperture_radius=5,
    annulus_inner_radius=10,
    annulus_outer_radius=18,
    wing_estimator=None,
    cloud_estimator=None,
    black_level_tracker=None,
    publish=True,
):
    """
    Calculate SQM from image.

    Args:
        shared_state: SharedStateObj instance
        sqm_calculator: SQM calculator instance
        centroids: List of detected star centroids
        solution: Tetra3 solve solution with matched stars
        exposure_sec: Exposure time in seconds
        altitude_deg: Altitude in degrees for extinction correction
        calculation_interval_seconds: Minimum time between calculations (default: 5.0)
        aperture_radius: Aperture radius for photometry, in solve-image
            (512px) pixels; rescaled to the photometry image (default: 5)
        annulus_inner_radius: Inner annulus radius, solve-image pixels (default: 10)
        annulus_outer_radius: Outer annulus radius, solve-image pixels (default: 18)
        wing_estimator: WingEstimator that supplies the rolling aperture
            (wing-loss) mzero correction and is fed each frame's photometry
            image + matched centroids.

    Returns:
        bool: True if SQM was calculated and updated, False otherwise
    """
    from datetime import datetime

    # Get current SQM state from shared state
    current_sqm = shared_state.sqm()
    current_time = time.time()

    # Check if we should calculate SQM
    should_calculate = not publish or current_sqm.last_update is None

    if publish and current_sqm.last_update is not None:
        try:
            last_update_time = datetime.fromisoformat(
                current_sqm.last_update
            ).timestamp()
            should_calculate = (
                current_time - last_update_time
            ) >= calculation_interval_seconds
        except (ValueError, AttributeError):
            logger.warning("Failed to parse SQM timestamp, recalculating")
            should_calculate = True

    if not should_calculate:
        return False

    profile = sqm_calculator.profile

    try:
        raw = shared_state.cam_raw()
    except (BrokenPipeError, ConnectionResetError):
        raw = None
    green = _extract_raw_photometry_image(raw, profile)
    if green is None or green.shape[0] < 256:
        # cam_raw() is None until the first real capture (test mode never
        # fills it), and a malformed frame comes through far smaller than a
        # real one. A genuine green frame is several hundred px per side —
        # e.g. ~490 for the imx462/imx290 crop, larger for the imx296 — so
        # the floor only rejects missing/garbage frames, not valid sensors.
        # Photometry runs at the green frame's own scale, so a side shorter
        # than the 512px solve image is fine.
        logger.debug("Raw frame unavailable/invalid for SQM; skipping this cycle")
        return False
    scale = green.shape[0] / 512.0
    aperture_radius, annulus_inner_radius, annulus_outer_radius = (
        _scaled_photometry_radii(
            scale, aperture_radius, annulus_inner_radius, annulus_outer_radius
        )
    )
    calc_image = green
    calc_solution = _scale_solution_centroids(solution, scale)
    # All detected centroids, scaled to the photometry image: sqm masks them
    # out of background annuli (neighbour-star contamination in dense fields).
    calc_centroids = (
        np.asarray(centroids, dtype=np.float64) * scale
        if centroids is not None and len(centroids) > 0
        else None
    )

    # The solve image is display-rotated relative to the raw; counter-rotate
    # all star positions onto the raw's grid before photometry.
    try:
        solve_rotation = shared_state.solve_image_rotation()
    except (BrokenPipeError, ConnectionResetError, AttributeError):
        solve_rotation = None
    if solve_rotation:
        side = green.shape[0]
        calc_solution["matched_centroids"] = _derotate_centroids(
            calc_solution["matched_centroids"], solve_rotation, side
        )
        if calc_centroids is not None:
            calc_centroids = _derotate_centroids(calc_centroids, solve_rotation, side)
    image_pixels_per_side = int(green.shape[0])
    # 0.70 of full scale, not ~1.0: CMOS response bends well before hard
    # clip, and stars peaking at 75-90% already read systematically low.
    saturation_threshold = int(0.70 * (2**profile.bit_depth - 1))

    mzero_correction = 0.0
    if wing_estimator is not None:
        # Match the estimator's patch geometry to this photometry image
        # (no-op after the first frame; the scale is a per-camera constant).
        wing_estimator.set_scale(scale)
        mzero_correction = wing_estimator.correction()

    # Pedestal from the sky-vs-exposure intercept (see sqm.black_level): the
    # in-session tracked bias supersedes any static constant, wizard-measured
    # or profile — the OB clamp level moves with sensor state, so a stored
    # value goes stale. The wizard's dark-current rate remains authoritative
    # (the intercept fit cannot separate dark from sky) and is added on top,
    # matching the calculator's own bias + dark composition.
    pedestal_override = None
    if black_level_tracker is not None:
        tracked = black_level_tracker.pedestal()
        if tracked is not None:
            pedestal_override = tracked
            if sqm_calculator.noise_floor_estimator.dark_current_calibrated:
                pedestal_override += (
                    sqm_calculator.profile.dark_current_rate * exposure_sec
                )

    try:
        # Calculate SQM from image
        sqm_value, details = sqm_calculator.calculate(
            centroids=calc_centroids,
            solution=calc_solution,
            image=calc_image,
            exposure_sec=exposure_sec,
            altitude_deg=altitude_deg,
            aperture_radius=aperture_radius,
            annulus_inner_radius=annulus_inner_radius,
            annulus_outer_radius=annulus_outer_radius,
            saturation_threshold=saturation_threshold,
            image_pixels_per_side=image_pixels_per_side,
            mzero_correction=mzero_correction,
            pedestal_override=pedestal_override,
        )

        # Feed this frame's stars into the rolling wing (aperture-loss) fit.
        if (
            wing_estimator is not None
            and calc_solution.get("matched_centroids") is not None
        ):
            wing_estimator.add_frame(
                calc_image,
                calc_solution["matched_centroids"],
                saturation_threshold,
            )

        # Stellar photometry is now a live transmission diagnostic. The primary
        # sky value is the fixed-calibration radiometer and remains meaningful
        # through cloud; stars classify cloud versus instrument attenuation.
        # Feed the estimator and report the deficit. Only a recent non-cloud
        # deficit against a conditioned session baseline may compensate the
        # next radiometric publication for instrument-side attenuation.
        cloud_flag = None
        if cloud_estimator is not None and details.get("mzero") is not None:
            try:
                pointing = shared_state.solution()
                pointing_alt = getattr(pointing, "Alt", None)
            except (BrokenPipeError, ConnectionResetError, AttributeError):
                pointing_alt = None
            # sky_brightness is the independent radiometric measurement,
            # UNCORRECTED: the guard asks whether the raw sky is anomalously
            # bright vs the device's learned clear-sky level (cloud brightens
            # the sky; dew/optics dim stars and sky together). Feeding the
            # optics-compensated published value back would let a transient
            # correction overshoot masquerade as sky excess and mislabel dew
            # onset as cloud.
            previous_details = shared_state.sqm_details()
            radiometric_sky = previous_details.get("sqm_radiometric")
            if radiometric_sky is None:
                radiometric_sky = shared_state.sqm().value
            cloud_deficit = cloud_estimator.add_sample(
                details["mzero"],
                exposure_sec,
                sky_brightness=radiometric_sky,
                # details['mzero'] already includes the wing correction.
                wing_correction=0.0,
                altitude_deg=pointing_alt,
            )
            cloud_flag = cloud_estimator.is_cloudy()
            details["cloud_extinction"] = cloud_deficit
            details["cloud_flag"] = cloud_flag
            details["transmission_deficit"] = cloud_deficit
            details["optics_attenuation_candidate"] = bool(
                cloud_deficit is not None
                and cloud_deficit > cloud_estimator.cloud_threshold
                and cloud_flag is False
                and cloud_estimator.conditioned()
            )
            details["transmission_diagnostic_at"] = time.time()
            primary_value = shared_state.sqm().value
            if details["optics_attenuation_candidate"]:
                details["sqm_optics_compensated"] = primary_value - cloud_deficit

        # The tracker is fed from the radiometer samples (denser cadence, and
        # the same background estimator its pedestal is applied to); here it is
        # only consumed, so stellar diagnostics report the pedestal actually
        # used for their photometry.
        if black_level_tracker is not None:
            details["black_level_tracked"] = pedestal_override is not None

        details["sqm_star_calibrated"] = sqm_value
        details["measurement_role"] = "stellar_transmission_diagnostic"

        # Full rolling-window state of every tracker, so diagnostics dumps
        # (exposure sweeps in particular) carry the samples behind each
        # published number, not just the summary.
        if wing_estimator is not None:
            details["window_wings"] = wing_estimator.dump()
        if cloud_estimator is not None:
            details["window_clouds"] = cloud_estimator.dump()
        if black_level_tracker is not None:
            details["window_black_level"] = black_level_tracker.dump()

        # Store SQM details (filter out large per-star arrays)
        filtered_details = {
            k: v
            for k, v in details.items()
            if k
            not in (
                "star_centroids",
                "star_mags",
                "star_fluxes",
                "star_local_backgrounds",
                "star_mzeros",
            )
        }
        previous = shared_state.sqm_details()
        shared_state.set_sqm_details({**previous, **filtered_details})

        # Update shared state
        if publish and sqm_value is not None:
            new_sqm_state = SQMState(
                value=sqm_value,
                source="Calculated",
                last_update=timez.local_now().isoformat(),
            )
            shared_state.set_sqm(new_sqm_state)
            logger.info(f"SQM updated: {sqm_value:.2f} mag/arcsec²")
            return True
        if sqm_value is not None:
            return True

    except Exception as e:
        logger.error(f"Error calculating SQM: {e}")
        return False

    return False


class CedarConnectionError(Exception):
    """Raised when Cedar gRPC connection fails."""

    pass


# Must match the hard-coded segment name in
# tetra3/cedar_detect_client.py:_alloc_shmem(). The segment is unlinked on a
# clean close(), but a solver process that is killed (or crashes) leaves it in
# /dev/shm, so the next run's create=True fails with FileExistsError.
_CEDAR_DETECT_SHMEM_NAME = "/cedar_detect_image"


class PFCedarDetectClient(cedar_detect_client.CedarDetectClient):
    def __init__(self, port=50551):
        """Connect to cedar-detect-server.

        On the PiFinder the server runs as a systemd service, so normally we
        just connect to it. In a development checkout no service is running;
        rather than require a manual start, if nothing is listening on the
        port we spawn the bundled ``bin/cedar-detect-server-<arch>`` ourselves
        and tear it down again in ``__del__``.

        Also changes this to a different default port.
        """
        self._port = port
        self._subprocess = None
        # Will initialize on first use.
        self._stub = None
        self._shmem = None
        self._shmem_size = 0
        # Try shared memory, fall back if an error occurs.
        self._use_shmem = True
        # A killed solver leaves its shmem segment behind; clear any stale one
        # so this run can re-create it instead of dying on FileExistsError.
        self._clear_stale_shmem()
        if self._server_reachable():
            # An external server (systemd service) is already running.
            time.sleep(2)
        else:
            self._spawn_server()

    def _server_reachable(self):
        """True if cedar-detect-server is already listening on our port."""
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.2)
            return sock.connect_ex(("127.0.0.1", self._port)) == 0

    def _spawn_server(self):
        """Spawn the bundled cedar-detect-server (development fallback)."""
        binary = self._find_server_binary()
        if binary is None:
            raise FileNotFoundError(
                f"cedar-detect-server is not listening on port {self._port} "
                "and no bundled binary was found in bin/; start it manually."
            )
        env = os.environ.copy()
        env["RUST_BACKTRACE"] = "1"
        logger.info("Spawning cedar-detect-server: %s", binary)
        self._subprocess = subprocess.Popen(
            [str(binary), "--port", str(self._port)], env=env
        )
        time.sleep(1)

    @staticmethod
    def _find_server_binary():
        """Locate the bin/cedar-detect-server binary matching this arch.

        Falls back to a ``cedar-detect-server`` found on ``PATH``.
        """
        machine = platform.machine().lower()
        if machine in ("aarch64", "arm64"):
            prefer = ("aarch64", "arm64")
        else:
            prefer = ("x86_64", "amd64", "x86")
        candidates = sorted((utils.pifinder_dir / "bin").glob("cedar-detect-server*"))
        for suffix in prefer:
            for candidate in candidates:
                if candidate.name.endswith(suffix) and os.access(candidate, os.X_OK):
                    return candidate
        for candidate in candidates:  # any executable cedar binary
            if os.access(candidate, os.X_OK):
                return candidate
        on_path = shutil.which("cedar-detect-server")
        return on_path if on_path else None

    def _clear_stale_shmem(self):
        """Unlink a leaked cedar_detect_image segment from a prior solver.

        Makes solver restarts self-healing. Safe because PiFinder runs a
        single solver process, so any existing segment is necessarily stale.
        """
        try:
            stale = shared_memory.SharedMemory(_CEDAR_DETECT_SHMEM_NAME)
        except FileNotFoundError:
            return
        stale.close()
        stale.unlink()
        logger.warning(
            "Cleared stale %s shared memory segment from a prior solver",
            _CEDAR_DETECT_SHMEM_NAME,
        )

    def _del_shmem(self):
        """Release the shared-memory segment, tolerating one that has
        already vanished from /dev/shm.

        systemd-logind's ``RemoveIPC=yes`` (the default) deletes every
        POSIX shared-memory segment a user owns the moment that user's
        last login session ends — an SSH logout is enough, because the
        PiFinder service runs as the same user but holds no login
        session of its own. The upstream cleanup then raises
        ``FileNotFoundError`` from ``unlink()``, which escaped before
        ``extract_centroids`` could flip ``_use_shmem`` off — so instead
        of falling back to passing the image over gRPC, every subsequent
        solve repeated the crash until restart (bench finding: "solves
        die at the cable pull", which was really the SSH logout beside
        it). A segment that is already gone is this method's goal state:
        treat it as released.
        """
        try:
            super()._del_shmem()
        except FileNotFoundError:
            self._shmem = None

    def _get_stub(self):
        if self._stub is None:
            channel = grpc.insecure_channel("127.0.0.1:%d" % self._port)
            self._stub = cedar_detect_client.cedar_detect_pb2_grpc.CedarDetectStub(
                channel
            )
        return self._stub

    def _alloc_shmem(self, size):
        # A fresh segment also requires the server to reopen its cached fd.
        fresh = self._shmem is None
        resized = super()._alloc_shmem(size)
        return resized or fresh

    def extract_centroids(
        self, image, sigma, max_size, use_binned, detect_hot_pixels=True
    ):
        """Override to raise CedarConnectionError on gRPC failure instead of returning empty list."""
        import numpy as np
        from tetra3 import cedar_detect_pb2

        np_image = np.asarray(image, dtype=np.uint8)
        (height, width) = np_image.shape
        centroids_result = None

        # Use shared memory path (same machine)
        if self._use_shmem:
            reopen = self._alloc_shmem(size=width * height)
            shimg = np.ndarray(
                np_image.shape, dtype=np_image.dtype, buffer=self._shmem.buf
            )
            shimg[:] = np_image[:]

            im = cedar_detect_pb2.Image(
                width=width,
                height=height,
                shmem_name=self._shmem.name,
                reopen_shmem=reopen,
            )
            req = cedar_detect_pb2.CentroidsRequest(
                input_image=im,
                sigma=sigma,
                max_size=max_size,
                return_binned=False,
                use_binned_for_star_candidates=use_binned,
                detect_hot_pixels=detect_hot_pixels,
            )
            try:
                centroids_result = self._get_stub().ExtractCentroids(req)
            except grpc.RpcError as err:
                if err.code() == grpc.StatusCode.INTERNAL:
                    # Shared memory issue, fall back to non-shmem. The flag
                    # latches for the life of the process, so this logs once --
                    # but without it the downgrade is silent and the only
                    # symptom is a slower extract time.
                    logger.warning(
                        "Cedar shared-memory handoff failed (%s); passing the "
                        "image inline over gRPC from now on. If %s was removed "
                        "out from under us, check that /etc/systemd/logind.conf "
                        "has RemoveIPC=no.",
                        err.details(),
                        _CEDAR_DETECT_SHMEM_NAME,
                    )
                    self._del_shmem()
                    self._use_shmem = False
                else:
                    raise CedarConnectionError(
                        f"Cedar gRPC failed: {err.details()}"
                    ) from err

        if not self._use_shmem:
            im = cedar_detect_pb2.Image(
                width=width, height=height, image_data=np_image.tobytes()
            )
            req = cedar_detect_pb2.CentroidsRequest(
                input_image=im,
                sigma=sigma,
                max_size=max_size,
                return_binned=False,
                use_binned_for_star_candidates=use_binned,
                # Must be passed here too: detect_hot_pixels is a proto3 bool,
                # so leaving it out sends false and hot pixels start being
                # detected as stars. Losing the shared-memory handoff should
                # cost throughput, not detection quality.
                detect_hot_pixels=detect_hot_pixels,
            )
            try:
                centroids_result = self._get_stub().ExtractCentroids(req)
            except grpc.RpcError as err:
                raise CedarConnectionError(
                    f"Cedar gRPC failed: {err.details()}"
                ) from err

        tetra_centroids = []
        if centroids_result is not None:
            for sc in centroids_result.star_candidates:
                tetra_centroids.append((sc.centroid_position.y, sc.centroid_position.x))
        return tetra_centroids

    def __del__(self):
        # __del__ can run on a partially-constructed instance (e.g. if __init__
        # raised), so attributes may be missing -- access defensively.
        subprocess_handle = getattr(self, "_subprocess", None)
        if subprocess_handle is not None:
            subprocess_handle.kill()
        self._del_shmem()


def _build_successful_solve(
    solution: dict,
    last_image_metadata: dict,
    last_solve_attempt: float,
    last_solve_success: float,
    centroid_count: int = 0,
    full_frame: Optional[bool] = None,
    solver_name: Optional[str] = None,
    sigma: Optional[int] = None,
) -> SuccessfulSolve:
    """Fold a successful tetra3 ``solution`` dict into a
    :class:`SuccessfulSolve` message.

    Carries flat per-axis solve-truth (no ``solve``/``estimate`` split);
    the integrator fans ``camera``/``aligned`` into both cells of its
    long-lived :class:`PointingEstimate` and advances only the
    ``estimate`` cells via IMU dead-reckoning between solves.
    """
    camera_value = Pointing(
        RA=solution["RA"],
        Dec=solution["Dec"],
        Roll=solution["Roll"],
    )
    aligned_value = Pointing(
        RA=solution.get("RA_target", solution["RA"]),
        Dec=solution.get("Dec_target", solution["Dec"]),
        Roll=solution["Roll"],
    )

    imu_anchor = None
    if last_image_metadata.get("imu"):
        imu_anchor = last_image_metadata["imu"].quat

    return SuccessfulSolve(
        camera=camera_value,
        aligned=aligned_value,
        imu_anchor=imu_anchor,
        last_solve_attempt=last_solve_attempt,
        last_solve_success=last_solve_success,
        diagnostics=SolveDiagnostics(
            Matches=solution.get("Matches", 0),
            RMSE=solution.get("RMSE"),
            Prob=solution.get("Prob"),
            FOV=solution.get("FOV"),
            T_solve=solution.get("T_solve"),
            T_extract=solution.get("T_extract"),
            Centroids=centroid_count,
            FullFrame=full_frame,
            Solver=solver_name,
            Sigma=sigma,
            Hinted=solution.get("Hinted"),
        ),
        alignment=AlignmentResult(
            x_target=solution.get("x_target"),
            y_target=solution.get("y_target"),
        ),
        matched_centroids=solution.get("matched_centroids"),
        matched_stars=solution.get("matched_stars"),
        matched_catID=solution.get("matched_catID"),
    )


def _build_failed_solve(
    last_solve_attempt: float,
    last_solve_success,
    t_extract_ms: float,
    t_solve_ms: Optional[float] = None,
    centroid_count: int = 0,
    full_frame: Optional[bool] = None,
    solver_name: Optional[str] = None,
    sigma: Optional[int] = None,
) -> FailedSolve:
    """Build a :class:`FailedSolve` message for an attempt that produced
    no pointing. The integrator's long-lived estimate preserves the
    previous ``solve`` cells so IMU dead-reckoning continues."""
    return FailedSolve(
        last_solve_attempt=last_solve_attempt,
        last_solve_success=last_solve_success,
        diagnostics=SolveDiagnostics(
            Matches=0,
            T_extract=t_extract_ms,
            T_solve=t_solve_ms,
            Centroids=centroid_count,
            FullFrame=full_frame,
            Solver=solver_name,
            Sigma=sigma,
        ),
    )


def _detect_stars(cedar_detect, image, sigma: int):
    """The stars in ``image`` as ``(y, x)``, brightest first."""
    if cedar_detect is not None:
        try:
            return cedar_detect.extract_centroids(
                image, sigma=sigma, max_size=10, use_binned=True
            )
        except CedarConnectionError as e:
            logger.warning(f"Cedar connection failed: {e}, falling back to tetra3")
    return tetra3.get_centroids_from_image(image)


def _detect_and_solve(detect, solvers: SolverSelector, size, **solver_args):
    """Detect and solve at each threshold of the choice, until one solves.

    Returns the solution (empty when no stars were found), the stars and the
    threshold of the last attempt, and the total detection time in ms. The
    solution's ``T_solve`` is the total of all attempts.
    """
    solution: dict = {}
    centroids: list = []
    t_extract = 0.0
    t_solve = 0.0
    for sigma in solvers.choice.sigmas:
        t0 = precision_timestamp()
        found = detect(sigma)
        t_extract += (precision_timestamp() - t0) * 1000
        if len(found) in (0, len(centroids)):
            # No stars, or no new ones, so a new solve cannot help.
            continue
        centroids = found
        solution = solvers.solve(centroids, size, **solver_args)
        t_solve += solution.get("T_solve") or 0
        solution["T_solve"] = t_solve
        if solution.get("RA") is not None:
            break
    return solution, centroids, t_extract, sigma


def solver(
    shared_state,
    solver_queue,
    camera_image,
    solve_image,
    console_queue,
    log_queue,
    align_command_queue,
    align_result_queue,
    camera_command_queue,
    is_debug=False,
    max_imu_ang_during_exposure=1.0,  # Max allowed turn during exp [degrees]
):
    MultiprocLogging.configurer(log_queue)
    logger.debug("Starting Solver")
    t3 = tetra3.Tetra3("default_database")
    solvers = SolverSelector(t3, config.Config().get_option("solver_choice"))
    align_ra = 0
    align_dec = 0
    last_solve_attempt: float = 0.0
    last_solve_success = None  # exposure_end of most recent successful solve

    centroids = []
    log_no_stars_found = True

    # The frame, mapping and calibration of each exposure. The camera decides
    # per frame between the full solve frame and the display frame.
    solve_frames = SolveFrames()
    geometry: SolveGeometry = solve_frames.display

    # SQM calculator is created lazily on the first radiometer sample (or solve
    # in test mode), not here: at solver
    # startup shared_state.camera_type() still holds the pre-camera default,
    # and a calculator built from it would photometer with the wrong sensor
    # profile (pedestal etc.). The camera process records the real type before
    # it captures its first frame, and a solve requires a captured frame, so
    # first real-frame use is guaranteed to see the real camera type.
    sqm_calculator = None
    # Rolling aperture (wing-loss) correction, fed by bright matched stars
    sqm_wing_estimator = WingEstimator()
    # Cloud/dew estimator and black-level tracker are created with the
    # calculator (below) so they get the real sensor's profile seeds; the
    # camera type is not yet known here.
    sqm_cloud_estimator = None
    sqm_black_level = None
    sqm_airglow = None
    sqm_radiometer = RadiometerAccumulator()
    last_stellar_diagnostic = 0.0

    # The optical train is resolved per frame rather than here, for the same
    # reason the SQM calculator is: at solver startup shared_state.camera_type()
    # still holds the pre-camera default. Resolving it lazily also means a lens
    # change takes effect on the next frame instead of the next boot. The
    # resolver only rebuilds when one of the two halves actually changes.
    optical_train = OpticalTrainResolver()
    logged_train = None

    while True:
        logger.info("Starting Solver Loop")
        # Try to start cedar detect server, fall back to tetra3 centroider if unavailable
        cedar_detect = None
        try:
            cedar_detect = PFCedarDetectClient()
        except FileNotFoundError as e:
            logger.warning(
                "Not using cedar_detect, as corresponding file '%s' could not be found",
                e.filename,
            )
        except ValueError:
            logger.exception("Not using cedar_detect")

        try:
            while True:
                # Drain any pending command queue messages.
                while True:
                    try:
                        command = align_command_queue.get(block=False)
                    except queue.Empty:
                        break

                    if isinstance(command, AlignOnRaDec):
                        logger.debug("Align Command Received: %s", command)
                        align_ra = command.ra
                        align_dec = command.dec
                    elif isinstance(command, AlignCancel):
                        align_ra = 0
                        align_dec = 0
                    elif isinstance(command, ReloadSqmCalibration):
                        # Invalidate; the next solve recreates the calculator
                        # with fresh calibration (single creation site).
                        logger.info("Reloading SQM calibration...")
                        sqm_calculator = None
                        sqm_wing_estimator.reset()
                        # Cloud estimator and black-level tracker are recreated
                        # from the fresh profile on the next solve; drop them
                        # here so stale seeds/history cannot carry over.
                        sqm_cloud_estimator = None
                        sqm_black_level = None
                        sqm_airglow = None
                        sqm_radiometer.reset()
                        last_stellar_diagnostic = 0.0
                    elif isinstance(command, SelectSolver):
                        solvers.select(command.name)
                        solve_frames.discard_calibrations()
                    else:
                        logger.warning(
                            "Unknown solver command (type=%s): %r",
                            type(command).__name__,
                            command,
                        )

                state_utils.sleep_for_framerate(shared_state)

                # use the time the exposure started here to
                # reject images started before the last solve
                # which might be from the IMU
                try:
                    last_image_metadata = shared_state.last_image_metadata()
                except state_utils.DEAD_MANAGER_EXCEPTIONS as e:
                    logger.error("Shared-state manager gone; stopping Solver: %s", e)
                    return

                # Check if we should process this image. Compare with != rather
                # than > so a backward wall-clock step cannot stall solving.
                exposure_end = last_image_metadata["exposure_end"]
                is_new_image = bool(exposure_end) and exposure_end != last_solve_attempt

                if not is_new_image:
                    continue

                # Both halves are read live: the camera type becomes real once
                # the camera process reports, and the lens can change from the
                # menu mid-session.
                try:
                    train = optical_train.resolve(
                        shared_state.camera_type(), shared_state.camera_lens()
                    )
                    # Read live for the same reason the train is: the camera
                    # process publishes this after the solver is already
                    # looping, so latching it here would miss it.
                    train_known = shared_state.optical_train_known()
                except (BrokenPipeError, ConnectionResetError) as e:
                    logger.error(f"Lost connection to shared state manager: {e}")
                    continue
                if (train, train_known) != logged_train:
                    logged_train = (train, train_known)
                    if not train_known:
                        # The resolved train is still worth printing -- it is
                        # what SQM and the frustum are using -- but saying it
                        # without saying it describes the device rather than
                        # the frames is how somebody concludes the gate is
                        # wrong when there is no gate.
                        logger.info(
                            "Optical train: %s %s lens on %s (%.2f deg), but "
                            "these frames did not come through it -- solving "
                            "with no FOV gate",
                            "stated" if train.lens_stated else "assumed",
                            train.lens.menu_label,
                            shared_state.camera_type(),
                            train.fov_degrees,
                        )
                    else:
                        logger.info(
                            # Say which of the two it is: under an assumed
                            # lens the gate is wider than the stated field of
                            # view implies, and a reader diagnosing "why did
                            # it solve / not solve" needs to know the lens is
                            # a fallback rather than something the device was
                            # told.
                            "Optical train: %s %s lens on %s, field of view "
                            "%.2f deg, FOV gate [%.2f, %.2f]",
                            "stated" if train.lens_stated else "assumed",
                            train.lens.menu_label,
                            shared_state.camera_type(),
                            train.fov_degrees,
                            *_fov_gate_bounds(train, geometry),
                        )
                        # Only meaningful against a gate we are actually
                        # going to hand over.
                        _warn_if_outside_solver_database(t3, train, geometry)

                # Every camera frame already carries a tiny radiometer sample
                # reduced in the camera process. Collect all of them and publish
                # at most once per second for CPU/battery stability.
                try:
                    radiometer_sample = shared_state.sqm_radiometer_sample()
                except (BrokenPipeError, ConnectionResetError, AttributeError):
                    radiometer_sample = None
                if radiometer_sample is not None and sqm_calculator is None:
                    sqm_calculator = create_sqm_calculator(shared_state)
                    sqm_wing_estimator.reset()
                    profile = sqm_calculator.profile
                    sqm_cloud_estimator = CloudEstimator(
                        clear_zero_point=profile.clear_zero_point,
                        clear_sky_brightness=profile.clear_sky_brightness,
                    )
                    sqm_black_level = BlackLevelTracker(profile.bias_offset)
                    camera_type = shared_state.camera_type()
                    sqm_airglow = (
                        AirglowTracker(camera_type) if camera_type == "imx462" else None
                    )
                if sqm_calculator is not None:
                    update_radiometric_sqm(
                        shared_state,
                        sqm_calculator,
                        sqm_radiometer,
                        radiometer_sample,
                        calculation_interval_seconds=SQM_CALCULATION_INTERVAL_SECONDS,
                        black_level_tracker=sqm_black_level,
                        airglow_tracker=sqm_airglow,
                        field_width_degrees=train.fov_degrees,
                    )

                try:
                    geometry, calibration = solve_frames.select(
                        shared_state, last_image_metadata, train, train_known
                    )
                    if geometry.full_frame:
                        # The shared solve buffer is sized for the largest
                        # sensor we support, so trim it back to the frame the
                        # camera published before pulling it across the
                        # manager.
                        img = solve_image.crop(
                            (0, 0, geometry.solve_width, geometry.solve_height)
                        )
                    else:
                        img = camera_image.copy()
                    img = img.convert(mode="L")
                    np_image = np.asarray(img, dtype=np.uint8)

                    # Mark that we're attempting a solve - use image exposure_end timestamp.
                    # This is more accurate than wall clock and ties the attempt to the
                    # actual image so the integrator can dedupe.
                    last_solve_attempt = last_image_metadata["exposure_end"]

                    _solver_args = {}
                    if align_ra != 0 and align_dec != 0:
                        _solver_args["target_sky_coord"] = [[align_ra, align_dec]]

                    # The FOV gate is derived from the optical train, not
                    # tuned: tetra3 prunes candidates by implied field of
                    # view before verification and rejects survivors after
                    # fitting, so this window has to describe the actual
                    # hardware or nothing solves. See docs/adr/0027.
                    #
                    # The train states the *display* frame's field; the
                    # solve frame is wider, so `calibration` holds the
                    # gate already projected onto it, and tightens it once
                    # a solve has measured the field for real.
                    #
                    # Under an **unknown optical train** there is nothing
                    # to derive it from -- the frames came through some
                    # other optics -- so `calibration` gates nothing at
                    # all rather than gating wrongly. Omitting costs the
                    # upper bound that rejects confident mis-solves, which
                    # is a trade only defensible because nothing is being
                    # pointed at the sky. See the third-rung amendment to
                    # 0029.
                    solution, centroids, t_extract, sigma = _detect_and_solve(
                        lambda sigma: _detect_stars(cedar_detect, np_image, sigma),
                        solvers,
                        geometry.solve_size,
                        target_pixel=geometry.display_to_solve(
                            shared_state.target_pixel()
                        ),
                        **calibration.solver_args(),
                        **_solver_args,
                    )

                    logger.debug(
                        "File %s, extracted %d centroids in %.2fms"
                        % ("camera", len(centroids), t_extract)
                    )

                    if len(centroids) == 0:
                        if log_no_stars_found:
                            logger.info("No stars found, skipping (Logged only once)")
                            log_no_stars_found = False
                    else:
                        log_no_stars_found = True
                        if solution.get("RA") is not None:
                            calibration.record_success(solution)
                        else:
                            calibration.record_failure()
                        # Everything below works in display-frame pixels: SQM
                        # scales these centroids onto the raw photometry image
                        # and derotates them, which only works from there.
                        solution = project_solution_to_display(solution, geometry)
                        solution["T_extract"] = t_extract

                    if "matched_centroids" in solution:
                        if sqm_calculator is None:
                            sqm_calculator = create_sqm_calculator(shared_state)
                            sqm_wing_estimator.reset()
                            profile = sqm_calculator.profile
                            sqm_cloud_estimator = CloudEstimator(
                                clear_zero_point=profile.clear_zero_point,
                                clear_sky_brightness=profile.clear_sky_brightness,
                            )
                            sqm_black_level = BlackLevelTracker(profile.bias_offset)

                        # Expensive stellar photometry is diagnostic-only in the
                        # radiometer-first path and remains limited to 10 seconds.
                        exposure_sec = (
                            last_image_metadata["exposure_time"] / 1_000_000.0
                        )
                        # Topocentric altitude is computed later by the
                        # integrator. Do not mislabel an unavailable value as
                        # zenith; the published SQM remains uncorrected and the
                        # optional comparison diagnostic stays absent.
                        altitude_for_sqm = None

                        diagnostic_now = time.time()
                        if (
                            diagnostic_now - last_stellar_diagnostic
                            >= SQM_STELLAR_DIAGNOSTIC_INTERVAL_SECONDS
                        ):
                            update_sqm(
                                shared_state=shared_state,
                                sqm_calculator=sqm_calculator,
                                # The solution is already on the display
                                # frame; the other detections must follow.
                                centroids=centroids_on_display(centroids, geometry),
                                solution=solution,
                                exposure_sec=exposure_sec,
                                altitude_deg=altitude_for_sqm,
                                calculation_interval_seconds=SQM_CALCULATION_INTERVAL_SECONDS,
                                wing_estimator=sqm_wing_estimator,
                                cloud_estimator=sqm_cloud_estimator,
                                black_level_tracker=sqm_black_level,
                                publish=False,
                            )
                            last_stellar_diagnostic = diagnostic_now

                        # Don't clutter printed solution with these fields (use pop to safely remove)
                        solution.pop("pattern_centroids", None)
                        solution.pop("epoch_equinox", None)
                        solution.pop("epoch_proper_motion", None)
                        solution.pop("cache_hit_fraction", None)

                    if solution and solution.get("RA") is not None:
                        last_solve_success = last_solve_attempt
                        solve_result = _build_successful_solve(
                            solution=solution,
                            last_image_metadata=last_image_metadata,
                            last_solve_attempt=last_solve_attempt,
                            last_solve_success=last_solve_success,
                            centroid_count=len(centroids),
                            full_frame=geometry.full_frame,
                            solver_name=solvers.name,
                            sigma=sigma,
                        )
                        solution.pop("matched_catID", None)

                        total_tetra_time = t_extract + (solution.get("T_solve") or 0)
                        if total_tetra_time > 1000:
                            console_queue.put(f"SLV: Long: {total_tetra_time}")
                            logger.warning("Long solver time: %i", total_tetra_time)

                        logger.info(
                            f"Solve SUCCESS - {len(centroids)} centroids → "
                            f"{solve_result.diagnostics.Matches} matches, "
                            f"RMSE: {solve_result.diagnostics.RMSE:.1f}px"
                        )

                        # See if we are waiting for alignment
                        if align_ra != 0 and align_dec != 0:
                            if solve_result.alignment.is_set():
                                align_result_queue.put(
                                    AlignedResult(
                                        y_target=solve_result.alignment.y_target,
                                        x_target=solve_result.alignment.x_target,
                                    )
                                )
                                logger.debug(
                                    "Align target_pixel=(%s, %s)",
                                    solve_result.alignment.y_target,
                                    solve_result.alignment.x_target,
                                )
                            align_ra = 0
                            align_dec = 0
                            # Clear alignment fields from the message now that
                            # the result has been consumed.
                            solve_result.alignment = AlignmentResult()

                        solver_queue.put(solve_result)
                    else:
                        if solution:
                            # Report the gate actually in force. This line
                            # used to hardcode the pre-0027 constants
                            # (12.0 +/- 4.0), which stopped being true when
                            # the gate started coming from the optical train
                            # -- so the one message a reader consults while
                            # diagnosing "why is nothing solving" told them
                            # about a window the solver had not used in two
                            # releases. Saying stated vs assumed matters for
                            # the same reason it does on the "Optical train:"
                            # line above.
                            logger.warning(
                                "Solve FAILED - %d centroids detected but "
                                "pattern match failed (%s %s lens, %s)",
                                len(centroids),
                                "stated" if train.lens_stated else "assumed",
                                train.lens.menu_label,
                                calibration.describe(),
                            )
                        solver_queue.put(
                            _build_failed_solve(
                                last_solve_attempt=last_solve_attempt,
                                last_solve_success=last_solve_success,
                                t_extract_ms=t_extract,
                                t_solve_ms=solution.get("T_solve"),
                                centroid_count=len(centroids),
                                full_frame=geometry.full_frame,
                                solver_name=solvers.name,
                                sigma=sigma,
                            )
                        )
                except Exception as e:
                    logger.error(
                        f"Exception during solve attempt: {e.__class__.__name__}: {str(e)}"
                    )
                    logger.exception(e)
                    last_solve_attempt = last_image_metadata["exposure_end"]
                    solver_queue.put(
                        _build_failed_solve(
                            last_solve_attempt=last_solve_attempt,
                            last_solve_success=last_solve_success,
                            t_extract_ms=0.0,
                        )
                    )
        except Exception as e:
            if state_utils.is_dead_manager_error(e):
                logger.error("Shared-state manager gone; stopping Solver: %s", e)
                return
            logger.error(f"Exception in Solver: {e.__class__.__name__}: {str(e)}")
            logger.exception(e)
            logger.error(f"Current process ID: {os.getpid()}")
            logger.error(f"Current thread: {threading.current_thread().name}")
            try:
                logger.error(
                    f"Active threads: {[t.name for t in threading.enumerate()]}"
                )
            except Exception:
                pass  # Don't let diagnostic logging fail
