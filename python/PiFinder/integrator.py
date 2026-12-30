#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
Integrator process.

Owns the long-lived :class:`PointingEstimate`. Applies per-attempt
:class:`SolveResult` messages from ``solver_queue`` onto the long-lived
estimate, advances the ``estimate`` cells via IMU dead-reckoning between
solves (via the movement of the mount while a motor turns the telescope), and publishes the result to ``shared_state``.

Responsibility split:

* The **solver** holds no long-lived state. It builds a
  :class:`SolveResult` per attempt (a :class:`SuccessfulSolve` or
  :class:`FailedSolve`) and pushes it to ``solver_queue``.

* The **integrator** holds the anchor and is the sole owner of the
  :class:`PointingEstimate`. ``pointing.<axis>.solve`` cells are the IMU
  dead-reckoning reference, updated only on a :class:`SuccessfulSolve`.
  On a :class:`FailedSolve` it preserves the previous ``solve`` cells so
  dead-reckoning continues.

A single :class:`ImuDeadReckoning` instance handles both axes: it
captures the (camera, aligned) pair at each successful solve as a
static ``q_cam2aligned`` rotation, and reapplies it to the camera
prediction during dead-reckoning. The IDR remains a math primitive
(``RaDecRoll`` in, ``RaDecRoll`` out); this module bridges between it
and :class:`PointingEstimate`.

Telemetry record/replay is handled by :class:`TelemetryManager`
(``telemetry.py``). Replayed sessions are converted back into
:class:`SolveResult` / :class:`ImuSample` messages and fed through the
same ``_apply_*`` / ``_advance_with_imu`` paths as live data.
"""

from __future__ import annotations

import copy
import logging
import queue
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

import numpy as np
import quaternion  # numpy-quaternion

import PiFinder.calc_utils as calc_utils
import PiFinder.i18n  # noqa: F401
from PiFinder import config
from PiFinder import state_utils
from PiFinder import utils
from PiFinder.multiproclogging import MultiprocLogging
from PiFinder.optics import (
    OpticalTrain,
    get_lens,
    identify_lens_from_fitted_fov,
    lens_is_stated,
    resolve_camera_profile,
)
from PiFinder.pointing_model.gravity_reference import GravityReference
from PiFinder.pointing_model.imu_camera_angle import ImuCameraAngle
from PiFinder.pointing_model.imu_dead_reckoning import ImuDeadReckoning
from PiFinder.pointing_model.mount_dead_reckoning import MountDeadReckoning, Site
import PiFinder.pointing_model.quaternion_transforms as qt
from PiFinder.sky_sim import SKY_SIM_COMMANDS, SkySimSettings, SkySimulator
from PiFinder.telemetry import TelemetryManager
from PiFinder.types.positioning import (
    FailedSolve,
    ImuSample,
    Pointing,
    PointingAxis,
    PointingEstimate,
    SolveResult,
    SolveSource,
    SuccessfulSolve,
)

# Mypy i8n fix
if TYPE_CHECKING:

    def _(a) -> Any:
        return a


logger = logging.getLogger("IMU.Integrator")

# Use IMU tracking if the angle moved is above this deadband.
IMU_MOVED_ANG_THRESHOLD = np.deg2rad(0.06)

# Consecutive solves that must identify the *same* lens before self-heal
# writes it. A single rogue fit should not be able to state a lens, and three
# frames is a couple of seconds -- cheap insurance for a once-per-device write.
LENS_IDENTIFY_CONSECUTIVE = 3

# Seconds between two looks at the mount status.
MOUNT_POLL_S = 0.2

# The learned IMU to camera rotation, in the data directory.
IMU_ANGLE_FILE = "imu_camera_angle.json"


class LensSelfHeal:
    """Promotes an **assumed lens** to a **stated** one from the fitted FOV.

    Some rev4 units shipped with a 12mm lens and no ``camera_lens`` in their
    config, so they assumed the 16mm, gated around 10.40 degrees, and stopped
    solving on 2.6.2 having changed nothing. The assumed-lens gate (see
    :meth:`PiFinder.optics.OpticalTrain.solver_fov_params`) gets them solving
    again; this is what stops them living on a wide gate forever. Together
    they are ``docs/adr/0029-fov-gate-width-follows-lens-confidence.md``.

    The integrator is the right home for it: it already holds a
    :class:`~PiFinder.config.Config` and the shared state, it sees every
    successful solve with its diagnostics, and it is not the solver's hot
    loop.

    Three properties are load-bearing:

    * **A stated lens is never overwritten.** The user's claim stays
      authoritative, so this only ever writes into an absence. That also means
      it writes at most once in the life of a device -- the write is what ends
      the condition it triggers on.
    * **An unknown optical train never writes at all.** A fitted FOV measures
      the train the frames passed through; under ``--camera debug`` that is
      the train they were *recorded* on, so it says nothing about this
      machine. Without this, a debug run on a config with no lens writes the
      hq's ``25mm`` (the archived frames fit 10.20 deg, 1.3% off its derived
      10.33) into that developer's config -- and a real imx462 attached
      afterwards then derives 6.4 deg, solves nothing, and cannot heal,
      because healing only writes into an absence that no longer exists.
    * **A fitted FOV matching no shipped lens writes nothing.** Third-party
      glass leaves the lens assumed and the gate wide, which is honest: we do
      not know its focal length, and a wrong write would be worse than none
      because the gate then tightens around it and the device can no longer
      measure its way out.
    * **Failing is never fatal.** A read-only filesystem or a dropped manager
      connection must cost the promotion, not the pointing.
    """

    def __init__(self, cfg, shared_state):
        self._cfg = cfg
        self._shared_state = shared_state
        self._candidate: Optional[str] = None
        self._streak = 0
        # All three latch to keep a per-frame condition from logging per frame.
        self._logged_unidentified = False
        self._logged_unknown_train = False
        self._disabled = False

    def observe(self, result: SuccessfulSolve) -> None:
        """Feed one successful solve in; write the lens once it is proven."""
        if self._disabled:
            return
        try:
            self._observe(result)
        except (OSError, AttributeError, ValueError) as e:
            # Writing config touches the filesystem and reading state touches
            # the manager; neither is worth taking positioning down for.
            logger.warning("Lens self-heal disabled after error: %s", e)
            self._disabled = True

    def _observe(self, result: SuccessfulSolve) -> None:
        if not self._shared_state.optical_train_known():
            # Checked before the lens, not after: this is not "nothing to
            # heal" but "nothing here can heal anything", and the streak must
            # not carry across into a later run on real optics.
            if not self._logged_unknown_train:
                self._logged_unknown_train = True
                logger.info(
                    "Optical train is unknown, so a fitted FOV measures the "
                    "recording rather than this device; lens self-heal is off"
                )
            self._reset()
            return

        lens_key = self._shared_state.camera_lens()
        if lens_is_stated(lens_key):
            # Nothing to heal -- and after a successful write this is the
            # branch every later solve takes. Dropping the streak keeps a
            # lens set from the menu mid-run from inheriting agreement that
            # was counted before it.
            self._reset()
            return

        fitted_fov = result.diagnostics.FOV if result.diagnostics else None
        if not fitted_fov:
            return

        profile = resolve_camera_profile(self._shared_state.camera_type())
        identified = identify_lens_from_fitted_fov(profile, fitted_fov)
        if identified is None:
            if not self._logged_unidentified:
                self._logged_unidentified = True
                logger.info(
                    "Fitted FOV %.2f deg matches no lens this sensor shipped "
                    "with (%s); leaving the lens assumed and the FOV gate wide",
                    fitted_fov,
                    ", ".join(profile.shipped_lens_keys) or "none recorded",
                )
            self._reset()
            return

        if identified == self._candidate:
            self._streak += 1
        else:
            self._candidate = identified
            self._streak = 1
        if self._streak < LENS_IDENTIFY_CONSECUTIVE:
            return

        self._write(identified, fitted_fov, profile)

    def _write(self, lens_key: str, fitted_fov: float, profile) -> None:
        derived = OpticalTrain(profile, get_lens(lens_key), lens_stated=True)
        self._cfg.set_option("camera_lens", lens_key)
        self._shared_state.set_camera_lens(lens_key)
        logger.info(
            "Lens self-heal: %d solves fitted %.2f deg, which is the %s "
            "(%.2f deg derived). Stating it in config; the FOV gate narrows "
            "from the assumed range to this lens on the next frame.",
            LENS_IDENTIFY_CONSECUTIVE,
            fitted_fov,
            lens_key,
            derived.fov_degrees,
        )
        self._reset()

    def _reset(self) -> None:
        self._candidate = None
        self._streak = 0


def integrator(
    shared_state,
    solver_queue,
    console_queue,
    log_queue,
    is_debug=False,
    command_queue=None,
    camera_command_queue=None,
    sky_sim: Optional[str] = None,
):
    """``sky_sim``: a sky simulator settings file, a scenario name or
    "default". The solves then come from the simulator (PiFinder.sky_sim),
    not from the solver."""
    MultiprocLogging.configurer(log_queue)
    if is_debug:
        logger.setLevel(logging.DEBUG)
    logger.debug("Starting Integrator")

    telemetry = None
    try:
        cfg = config.Config()
        screen_direction = cfg.get_option("screen_direction")

        # Single IMU dead-reckoner handling both axes. Seeded with the
        # (camera, aligned) pair at each successful plate-solve.
        idr = ImuDeadReckoning(screen_direction)
        # Learns the real IMU to camera rotation of this device.
        imu_angle = ImuCameraAngle(
            idr.q_imu2cam,
            key=str(screen_direction),
            path=utils.data_dir / IMU_ANGLE_FILE,
        )
        imu_angle_warning = ImuAngleWarning(console_queue)
        # Finds a solve with a wrong tilt of the IMU.
        gravity = GravityReference()

        # The position while the mount turns: the IMU loses a steady turn.
        mount = MountDeadReckoning()
        mount_next_poll = 0.0
        mount_was_used = False

        # Long-lived estimate. `solve` cells == anchor; `estimate` cells
        # are what consumers read. Empty until the first successful solve.
        estimate = PointingEstimate()
        # Epoch of the last estimate we published; gate re-publishing on it.
        # Compared with != rather than > so a backward wall-clock step cannot
        # freeze pointing updates.
        last_published_time: Optional[float] = None

        was_replaying = False
        telemetry = TelemetryManager(
            cfg, shared_state, console_queue, camera_command_queue
        )

        lens_self_heal = LensSelfHeal(cfg, shared_state)

        simulator = None
        if sky_sim is not None:
            simulator = SkySimulator(
                SkySimSettings.load(sky_sim),
                shared_state.datetime,
                location=shared_state.location,
                name=Path(sky_sim).stem,
            )
            shared_state.set_sky_sim(simulator.status())
            logger.info("Solves come from the sky simulator (%s)", sky_sim)

        while True:
            state_utils.sleep_for_framerate(shared_state)

            command = _next_command(command_queue)
            if command is not None and command[0] in SKY_SIM_COMMANDS:
                was_simulating = simulator is not None
                simulator = _sky_sim_command(
                    command, simulator, shared_state, console_queue
                )
                if was_simulating and simulator is None:
                    # Back to the camera: forget the simulated sky.
                    estimate = PointingEstimate()
                    idr.reset()
                    last_published_time = None
            elif command is not None:
                telemetry.handle_command(*command)

            pointing_updated = False

            # 1. Pull the next message — from the replay stream when
            #    replaying, otherwise from the solver queue.
            solve_result: Optional[SolveResult] = None
            replay_imu: Optional[ImuSample] = None

            if telemetry.replaying:
                if not was_replaying:
                    was_replaying = True
                    # Clear the publish gate so replayed estimates pass cleanly.
                    last_published_time = None
                # The solver keeps running during replay; discard its output.
                _drain_queue(solver_queue)
                message = telemetry.next_replay_message()
                if isinstance(message, (SuccessfulSolve, FailedSolve)):
                    solve_result = message
                elif isinstance(message, ImuSample):
                    replay_imu = message
            elif simulator is not None:
                # The solver keeps running; the simulator replaces its output.
                _drain_queue(solver_queue)
                message = simulator.next_message()
                if isinstance(message, (SuccessfulSolve, FailedSolve)):
                    solve_result = message
                    # The web page shows where the simulated telescope is.
                    shared_state.set_sky_sim(simulator.status())
                    if simulator.settings.at_end == "stop" and simulator.done():
                        simulator = _sky_sim_command(
                            ("sky_sim_stop", None),
                            simulator,
                            shared_state,
                            console_queue,
                        )
                        estimate = PointingEstimate()
                        idr.reset()
                        last_published_time = None
                        solve_result = None
                if simulator is not None and simulator.poll_target():
                    # The PiFinder selects the next object at once.
                    shared_state.set_sky_sim(simulator.status())
                if simulator is not None and _advance_with_sim_imu(
                    estimate, simulator.imu_pointing()
                ):
                    pointing_updated = True
            else:
                if was_replaying:
                    # Replay ended — reset to a clean unanchored state.
                    was_replaying = False
                    estimate = PointingEstimate()
                    idr.reset()
                    last_published_time = None
                    logger.info("Replay ended, integrator state reset")
                try:
                    solve_result = solver_queue.get(block=False)
                except queue.Empty:
                    pass

            if isinstance(solve_result, SuccessfulSolve):
                telemetry.record_solve(
                    solve_result, predicted=estimate.pointing.aligned.estimate
                )
                # Not while replaying: a recorded session's fitted FOV
                # measures the optics of whatever device recorded it, and
                # writing that to this device's config would state a lens
                # nobody here is looking through.
                # Nor with the sky simulator: its solves have no optics.
                if not telemetry.replaying and simulator is None:
                    lens_self_heal.observe(solve_result)
                _update_imu_rotation(
                    idr,
                    imu_angle,
                    gravity,
                    solve_result,
                    live=not telemetry.replaying and simulator is None,
                )
                imu_angle_warning.check(imu_angle)
                estimate = _apply_successful_solve(estimate, solve_result, idr)
                mount.anchor(
                    solve_result.camera.as_radecroll(),
                    solve_result.aligned.as_radecroll(),
                    solve_result.last_solve_success,
                )
                pointing_updated = True
            elif isinstance(solve_result, FailedSolve):
                telemetry.record_solve(
                    solve_result, predicted=estimate.pointing.aligned.estimate
                )
                estimate = _apply_failed_solve(estimate, solve_result)
                # Publish unconditionally so auto-exposure sees the failed
                # attempt (Matches=0, fresh last_solve_attempt). The estimate
                # cells are preserved, so once anchored this keeps solve_state
                # True and the last pointing visible; the IMU advance below
                # progresses it when motion exceeds the deadband.
                shared_state.set_solution(copy.deepcopy(estimate))

            # 2. Pull the current IMU sample — from the replay stream when
            #    replaying — and record it. Recording happens before the
            #    anchor gate so sessions capture IMU data from the start,
            #    not only once the first solve has anchored dead-reckoning.
            #    (record_imu dedupes on sample timestamp and is a no-op
            #    while replaying or when recording is off.)
            imu = replay_imu if telemetry.replaying else shared_state.imu()
            if imu:
                telemetry.record_imu(imu)

            # 2b. Record the camera-side radiometer sample (exposure, sky
            #     background, MAD, quadrant gradient). record_radio reads the
            #     sample itself, at most about once per second, and is a no-op
            #     while replaying or when recording is off.
            try:
                telemetry.record_radio()
            except (BrokenPipeError, ConnectionResetError, AttributeError):
                pass

            # 2c. The mount. A replay and the sky simulator do not come from
            #     this telescope.
            now = time.monotonic()
            if telemetry.replaying or simulator is not None:
                mount.reset()
                mount_was_used = False
            elif now >= mount_next_poll:
                mount_next_poll = now + MOUNT_POLL_S
                new_position = _read_mount(mount, shared_state, now)
                if new_position and not mount.in_use(now):
                    _rest_mount(mount, estimate)

            # While the mount turns, its movement advances the estimate.
            if mount.in_use(now):
                mount_was_used = True
                if not pointing_updated:
                    pointing_updated = _advance_with_mount(estimate, mount)
            elif mount_was_used and imu:
                mount_was_used = False
                _restart_imu(estimate, idr, imu)

            # If we have an anchor and didn't just do a fresh plate-solve,
            # try to advance the estimate via IMU dead-reckoning.
            if (
                imu
                and not mount_was_used
                and not pointing_updated
                and idr.is_initialized()
                and estimate.imu_anchor is not None
            ):
                if _advance_with_imu(estimate, idr, imu):
                    pointing_updated = True

            # 3. Publish if we updated something different from what we last sent.
            if (
                pointing_updated
                and estimate.estimate_time is not None
                and estimate.estimate_time != last_published_time
                and estimate.pointing.aligned.estimate is not None
            ):
                aligned = estimate.pointing.aligned.estimate
                estimate.constellation = _get_constellation(aligned.RA, aligned.Dec)
                estimate.Alt, estimate.Az = _get_alt_az(
                    aligned.RA,
                    aligned.Dec,
                    shared_state.location(),
                    shared_state.datetime(),
                )

                shared_state.set_solution(copy.deepcopy(estimate))
                last_published_time = estimate.estimate_time

            telemetry.flush()

    except Exception as e:
        if not state_utils.is_dead_manager_error(e):
            raise
        logger.error("Shared-state manager gone; stopping integrator: %s", e)
    finally:
        if telemetry is not None:
            telemetry.stop()


def _update_imu_rotation(
    idr: ImuDeadReckoning,
    imu_angle: ImuCameraAngle,
    gravity: GravityReference,
    result: SuccessfulSolve,
    live: bool,
) -> None:
    """Learn from a solve and give the dead-reckoner the IMU to camera
    rotation and the tilt correction to use from this solve on.

    Call it before :func:`_apply_successful_solve`: that seeds the
    dead-reckoner with the rotation, so a new rotation gives no jump of the
    position. A replay and the sky simulator (``live`` is False) do not come
    from this device: no learning, and the fixed rotation."""
    if not live:
        gravity.reset()
        idr.q_imu2cam = imu_angle.fixed
        idr.tilt = np.zeros(3)
        return
    sample = (
        result.camera.as_radecroll(),
        result.imu_anchor,
        result.last_solve_success,
    )
    imu_angle.observe(*sample)
    idr.q_imu2cam = imu_angle.rotation()
    idr.tilt = gravity.tilt(*sample, idr.q_imu2cam)


class ImuAngleWarning:
    """Shows one message for each start of PiFinder when the IMU to camera
    angle is too far from the angle of the PiFinder Type setting."""

    def __init__(self, console_queue) -> None:
        self.console_queue = console_queue
        self.shown = False

    def check(self, imu_angle: ImuCameraAngle) -> None:
        if self.shown:
            return
        error = imu_angle.large_error_deg()
        if error is None:
            return
        self.shown = True
        logger.warning("The IMU to camera angle is %.0f° off", error)
        self.console_queue.put(
            [
                "SETUP",
                _("Camera angle {error}° off\nCheck PiFinder Type").format(
                    error=round(error)
                ),
            ]
        )


def _apply_successful_solve(
    estimate: PointingEstimate,
    result: SuccessfulSolve,
    idr: ImuDeadReckoning,
) -> PointingEstimate:
    """Apply a :class:`SuccessfulSolve` onto the long-lived estimate.

    Fans the flat ``camera``/``aligned`` solve-truth into both the
    ``solve`` and ``estimate`` cells of each axis, refreshes the IMU
    anchor, and reseeds the dead-reckoner with the (camera, aligned)
    pair + anchor quaternion. The solved frame's epoch
    (``last_solve_success`` == the frame's ``exposure_end``) becomes
    the aggregate's ``estimate_time``.
    """
    estimate.pointing.camera = PointingAxis(
        solve=result.camera,
        estimate=result.camera,
    )
    estimate.pointing.aligned = PointingAxis(
        solve=result.aligned,
        estimate=result.aligned,
    )

    estimate.imu_anchor = result.imu_anchor
    estimate.solve_source = SolveSource.CAMERA
    estimate.estimate_time = result.last_solve_success
    estimate.last_solve_attempt = result.last_solve_attempt
    estimate.last_solve_success = result.last_solve_success
    estimate.diagnostics = result.diagnostics
    estimate.alignment = result.alignment
    estimate.matched_centroids = result.matched_centroids
    estimate.matched_stars = result.matched_stars
    estimate.matched_catID = result.matched_catID

    # Reseed the dead-reckoner from the new anchor. camera/aligned are
    # always present on a SuccessfulSolve, so no None-guard is needed.
    q_anchor = result.imu_anchor
    if q_anchor is None:
        q_anchor = quaternion.quaternion(np.nan)
    idr.solve(
        result.camera.as_radecroll(),
        result.aligned.as_radecroll(),
        q_anchor,
    )

    return estimate


def _apply_failed_solve(
    estimate: PointingEstimate,
    result: FailedSolve,
) -> PointingEstimate:
    """Apply a :class:`FailedSolve` onto the long-lived estimate.

    Preserves the ``solve`` cells and ``imu_anchor`` (the anchor must
    survive so dead-reckoning continues) and refreshes diagnostics/timing
    with ``solve_source=CAMERA_FAILED``.

    The ``estimate`` cells are **preserved**, not cleared: once anchored,
    the last (IMU-progressed) pointing remains the best available answer
    and the IMU advance progresses it on subsequent loops. Clearing them
    here would drop ``solve_state`` to False ("no solve") whenever a solve
    failed while the IMU sat in its deadband — even though dead-reckoning
    still knows where we point. ``estimate_time`` is likewise left intact;
    a fresh epoch only attaches when the IMU actually advances the cells.
    """
    estimate.diagnostics = result.diagnostics
    estimate.last_solve_attempt = result.last_solve_attempt
    estimate.last_solve_success = result.last_solve_success
    estimate.solve_source = SolveSource.CAMERA_FAILED
    return estimate


def _advance_with_imu(
    estimate: PointingEstimate,
    idr: ImuDeadReckoning,
    imu: ImuSample,
) -> bool:
    """Advance ``estimate``'s ``estimate`` cells via IMU dead-reckoning.

    Returns ``True`` if cells were advanced, ``False`` if IMU motion
    was below the deadband.
    """
    q_x2imu = imu.quat
    assert isinstance(
        q_x2imu, quaternion.quaternion
    ), "Expecting quaternion.quaternion type"

    angle_moved = qt.get_quat_angular_diff(estimate.imu_anchor, q_x2imu)
    if angle_moved <= IMU_MOVED_ANG_THRESHOLD:
        return False

    logger.debug(
        "Track using IMU: angle moved since anchor = %.4f deg (> threshold %.4f deg)",
        np.rad2deg(angle_moved),
        np.rad2deg(IMU_MOVED_ANG_THRESHOLD),
    )

    predicted = idr.predict(q_x2imu)
    if predicted is None:
        return False
    camera_radecroll, aligned_radecroll = predicted

    # predict() returned non-None RaDecRoll, so these are valid pointings.
    estimate.pointing.aligned.estimate = Pointing.from_radecroll(aligned_radecroll)
    estimate.pointing.camera.estimate = Pointing.from_radecroll(camera_radecroll)

    estimate.estimate_time = imu.timestamp
    estimate.solve_source = SolveSource.IMU
    return True


def _read_mount(mount: MountDeadReckoning, shared_state, now: float) -> bool:
    """Give the last mount status to the mount dead-reckoner. True for a new
    position. An alt-az mount needs the location."""
    status = shared_state.mount_status()
    utc = shared_state.datetime() if status is not None else None
    if utc is None:
        mount.reset()
        return False
    site = Site(utc)
    if status.altaz:
        location = shared_state.location()
        if location is None or not location.lock:
            mount.reset()
            return False
        site = Site(utc, location.lat, location.lon)
    return mount.report(status, site, now)


def _rest_mount(mount: MountDeadReckoning, estimate: PointingEstimate) -> None:
    """The next goto starts from the estimate now."""
    camera = estimate.pointing.camera.estimate
    aligned = estimate.pointing.aligned.estimate
    if camera is not None and aligned is not None:
        mount.rest(camera.as_radecroll(), aligned.as_radecroll())


def _advance_with_mount(estimate: PointingEstimate, mount: MountDeadReckoning) -> bool:
    """Advance the ``estimate`` cells with the movement of the mount. True for
    a mount position that is newer than the estimate."""
    predicted, moment = mount.predict(), mount.time
    if predicted is None or moment is None:
        return False
    if estimate.estimate_time is not None and moment <= estimate.estimate_time:
        return False
    camera, aligned = predicted
    estimate.pointing.camera.estimate = Pointing.from_radecroll(camera)
    estimate.pointing.aligned.estimate = Pointing.from_radecroll(aligned)
    estimate.estimate_time = moment
    estimate.solve_source = SolveSource.MOUNT
    return True


def _restart_imu(
    estimate: PointingEstimate, idr: ImuDeadReckoning, imu: ImuSample
) -> None:
    """Start the IMU again from the estimate now, after the mount turned."""
    camera = estimate.pointing.camera.estimate
    aligned = estimate.pointing.aligned.estimate
    if camera is None or aligned is None:
        return
    estimate.imu_anchor = imu.quat
    idr.solve(camera.as_radecroll(), aligned.as_radecroll(), imu.quat)


def _advance_with_sim_imu(
    estimate: PointingEstimate, pointing: Optional[Pointing]
) -> bool:
    """Advance the ``estimate`` cells to the pointing of the simulated IMU
    of the sky simulator, as _advance_with_imu does with a real IMU. Only
    after a solve: an IMU knows a move, not where the telescope points."""
    if pointing is None or estimate.pointing.aligned.solve is None:
        return False
    estimate.pointing.aligned.estimate = pointing
    estimate.pointing.camera.estimate = pointing
    estimate.estimate_time = time.monotonic()
    estimate.solve_source = SolveSource.IMU
    return True


def _get_constellation(ra_deg, dec_deg) -> str:
    if ra_deg is None or dec_deg is None:
        return ""
    return calc_utils.sf_utils.radec_to_constellation(ra_deg, dec_deg)


def _get_alt_az(ra_deg, dec_deg, location, dt) -> tuple[float | None, float | None]:
    if ra_deg is None or dec_deg is None or location is None or dt is None:
        return None, None
    calc_utils.sf_utils.set_location(location.lat, location.lon, location.altitude)
    return calc_utils.sf_utils.radec_to_altaz(ra_deg, dec_deg, dt)


def _next_command(command_queue) -> Optional[tuple]:
    """The next (name, argument) command, or None. Other items are lost."""
    if command_queue is None:
        return None
    try:
        command = command_queue.get(block=False)
    except queue.Empty:
        return None
    if isinstance(command, tuple) and len(command) == 2:
        return command
    return None


def _sky_sim_command(
    command: tuple, simulator: Optional[SkySimulator], shared_state, console_queue
) -> Optional[SkySimulator]:
    """Start or stop the sky simulator from the web page. Return the
    simulator that runs after the command, or None.

    "sky_sim_start" takes {"name": scenario} or {"name": label, "settings":
    {...}}. A new simulator replaces the one that runs."""
    name, arg = command
    if simulator is not None:
        simulator.stop()
        simulator = None
    if name == "sky_sim_stop":
        shared_state.set_sky_sim(None)
        console_queue.put(["SIM", _("Sky sim off")])
        logger.info("Sky simulator stopped, solves come from the camera")
        return None
    try:
        label = str(arg.get("name", "custom"))
        if "settings" in arg:
            settings = SkySimSettings.from_dict(arg["settings"])
        else:
            settings = SkySimSettings.load(label)
    except (AttributeError, OSError, TypeError, ValueError) as e:
        logger.error("Sky simulator not started: %s", e)
        shared_state.set_sky_sim(None)
        console_queue.put(["WARNING", _("Sky sim error")])
        return None
    simulator = SkySimulator(
        settings, shared_state.datetime, location=shared_state.location, name=label
    )
    shared_state.set_sky_sim(simulator.status())
    console_queue.put(["SIM", _("Sky sim on")])
    logger.info("Solves come from the sky simulator (%s)", label)
    return simulator


def _drain_queue(q):
    """Discard all pending items from a queue."""
    try:
        while True:
            q.get(block=False)
    except queue.Empty:
        pass
