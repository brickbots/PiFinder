"""
Telemetry recording and replay for the integrator.

Records IMU samples and plate solves with accurate timing to JSONL files
in ~/PiFinder_data/telemetry/, or sends the same lines to a server without a
write to the card (:mod:`PiFinder.telemetry_remote`). Replay mode converts recorded events back
into :class:`SolveResult` / :class:`ImuSample` messages that the
integrator feeds through its normal apply/advance paths for bench
testing.
"""

import copy
import json
import logging
import os
import queue
import threading
import time
from collections import deque
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path

from PiFinder import utils
from PiFinder import timez
from PiFinder.sqm.camera_profiles import get_camera_profile
from PiFinder.lazy_import import lazy_module

try:
    from PiFinder.sqm import airglow
except ImportError:
    # The airglow model is an optional part of the SQM stack; on a branch
    # without it there are simply no airglow constants to snapshot.
    airglow = None  # type: ignore[assignment]
from PiFinder.clock import optional_unix_time, unix_time, unix_time_not_for_timers
from PiFinder.imu_raw import ACCEL_UNIT, GYRO_UNIT, new_readings
from PiFinder.mount_client.events import new_events
from PiFinder.telemetry_remote import RemoteSession, server_address
from PiFinder.types.positioning import (
    FailedSolve,
    ImuSample,
    Pointing,
    SolveDiagnostics,
    SuccessfulSolve,
)
from PiFinder.types.mount import MountInfo, MountStatus

logger = logging.getLogger("Telemetry")

quaternion_module = lazy_module("quaternion")

TELEMETRY_DIR = Path(utils.data_dir) / "telemetry"


_R = 5  # decimal places for float rounding (BNO055 is ~14-bit)

# Stationary IMU downsampling: record every Nth sample when not moving
_STATIONARY_DECIMATION = 10

# Independently toggleable recording sections. "imu"/"sqm"/"solve"/"target"
# each gate one event class in the session file; "images" gates saving the
# solve-frame PNGs alongside solve events. Stored as a list of enabled names
# under the single ``telemetry_sections`` config option (a multi-select
# checklist in the menu); an absent/None value means all enabled.
#
# "imu_raw" ships OFF by default too: it reads the IMU bus 100 times a second,
# and adds about 15 MB for each hour. See PiFinder.imu_raw.
#
# "images" ships OFF by default: one 512x512 PNG is written per solve, so at a
# typical ~1 solve/s it costs ~300 MB/hour against a few MB/hour for every
# other section combined. Turn it on deliberately, for short diagnostic runs.
#
# "images_full" ships OFF by default too: it saves the frame of the full sensor
# in place of the 512x512 one, when the solve used it. One PNG is about 1 MB, so
# at 1 solve/s it costs ~3.6 GB/hour. It does not need "images".
SECTION_NAMES = ("imu", "imu_raw", "sqm", "solve", "target", "images", "images_full")
SECTION_CONFIG_OPTION = "telemetry_sections"

# Session size cap (MB, 0 = unlimited). Frames are written by the camera
# process, so the recorder measures the session directory rather than counting
# its own writes. On reaching the cap no more frames are saved — they are
# the only unbounded consumer; the event log keeps running at a few MB/hour so
# a capped session stays useful instead of going dark.
MAX_SESSION_MB_OPTION = "telemetry_max_session_mb"


# Where a recording goes: "card", "server" or "both". With "server" nothing goes
# to the card. The location file never goes to the server.
DESTINATION_OPTION = "telemetry_destination"
SERVER, BOTH = "server", "both"

# Seconds between two looks at the raw IMU readings. A batch has 0.6 s of them.
RAW_IMU_POLL_S = 0.1
# Seconds between two looks at the pages and the keys of the user.
UI_POLL_S = 1.0

# Seconds between two recorded radiometer samples. The sky changes slowly.
RADIO_INTERVAL_S = 1.0

# Seconds between two looks at the mount, and between two recorded positions of
# a mount that moves. A change of the phase is recorded at the next look.
MOUNT_POLL_S = 0.5
MOUNT_POSITION_S = 1.0

# The records of the mount control: the state, one event, and the details. They
# have no section: they are small, and only a connected mount makes them. A
# replay does not use them.
MOUNT_STATE, MOUNT_EVENT, MOUNT_INFO = "mnt", "mnt_ev", "mnt_info"
MOUNT_RECORDS = (MOUNT_STATE, MOUNT_EVENT, MOUNT_INFO)


def _rf(v):
    """Round a float for compact serialization."""
    return round(v, _R)


def _rfn(v):
    """Round a float, or pass through None (for optional fields)."""
    return None if v is None else round(v, _R)


def _sqm_calibration_snapshot(camera_type):
    """Every SQM/airglow constant for a camera, for the session header.

    Snapshots the full camera profile (zero points, FOV, pedestal, band
    offsets, …) plus the airglow calibration so a recorded session stays
    recomputable even if these numbers change in code later — the radio-event
    ingredients are only reproducible against the constants that produced them.
    Returns None for an unknown or unset camera.
    """
    if not camera_type:
        return None
    try:
        profile = get_camera_profile(camera_type)
    except Exception:
        return None
    snapshot = {"profile": asdict(profile)}
    cal = airglow.calibration(camera_type) if airglow is not None else None
    if cal is not None:
        snapshot["airglow"] = cal
    return snapshot


def _serialize_quat(q):
    """Serialize a quaternion to a list [w, x, y, z]."""
    if q is None:
        return None
    try:
        return [_rf(q.w), _rf(q.x), _rf(q.y), _rf(q.z)]
    except (AttributeError, TypeError):
        return None


class TelemetryRecorder:
    """
    Records IMU and solve events to a JSONL file.

    Uses a deque buffer flushed every 5 seconds by a background thread.
    When disabled, all methods are no-ops.
    """

    def __init__(self):
        self.enabled = False
        # Per-section record gates (including "images"); refreshed from config
        # on start() and by apply_sections() so menu toggles reach an
        # in-progress recording.
        self.sections = {name: True for name in SECTION_NAMES}
        # Session size cap; 0 disables it. _session_bytes is refreshed by the
        # flush loop, so the cap is checked at most every 5 s.
        self.max_session_bytes = 0
        self._session_bytes = 0
        self._cap_logged = False
        self._buffer = deque(maxlen=300)
        self._file = None
        self._remote = None
        self._flush_thread = None
        self._stop_event = threading.Event()
        self._flush_lock = threading.Lock()
        self._session_dir = None
        self._last_flush = 0.0
        self._imu_skip_count = 0
        self._last_imu_timestamp = None
        self._last_raw_time = 0.0
        self._last_radio_sequence = None
        self._last_radio_time = 0.0
        self._last_target_id = None
        self._reset_mount()
        self._last_ui_sequence = 0
        self._dropped_events = 0
        self._shared_state = None
        self._header_cfg = None
        self._dt_recorded = False
        self._loc_recorded = False
        # The error of a write that failed. The flush thread can set it. The
        # integrator loop then stops the recording (TelemetryManager.flush).
        self.failure = None

    def _append(self, record):
        """Serialize a record into the buffer, counting overflow drops."""
        if len(self._buffer) == self._buffer.maxlen:
            # deque(maxlen) silently evicts the oldest entry on append.
            self._dropped_events += 1
        self._buffer.append(json.dumps(record) + "\n")

    def start(self, cfg, shared_state):
        """Start a new recording session."""
        if self.enabled:
            self.stop()
        self.failure = None

        timestamp = timez.local_now().strftime("%Y%m%d_%H%M%S")
        destination = cfg.get_option(DESTINATION_OPTION)
        if destination in (SERVER, BOTH) and server_address() is None:
            logger.warning("No telemetry server: the recording goes to the card")
            destination = None
        try:
            if destination != SERVER:
                self._session_dir = TELEMETRY_DIR / timestamp
                self._session_dir.mkdir(parents=True, exist_ok=True)
                self._file = open(self._session_dir / "session.jsonl", "a")
            if destination in (SERVER, BOTH):
                self._remote = RemoteSession(timestamp, self._session_dir)
        except OSError as e:
            self.failure = e
            self._close_outputs()
            return
        self.enabled = True
        self.apply_sections(cfg)
        self._last_flush = time.monotonic()

        # Reset per-session state
        self._imu_skip_count = 0
        self._last_imu_timestamp = None
        self._last_raw_time = time.monotonic()
        self._last_radio_sequence = None
        self._last_radio_time = 0.0
        self._last_target_id = None
        self._reset_mount()
        ui_events = shared_state.ui_events()
        self._last_ui_sequence = ui_events[-1][0] if ui_events else 0
        self._dropped_events = 0
        try:
            cap_mb = float(cfg.get_option(MAX_SESSION_MB_OPTION) or 0)
        except (TypeError, ValueError):
            cap_mb = 0
        self.max_session_bytes = int(max(cap_mb, 0) * 1024 * 1024)
        self._session_bytes = 0
        self._cap_logged = False

        self._shared_state = shared_state
        self._header_cfg = {
            "screen_direction": cfg.get_option("screen_direction"),
            "mount_type": cfg.get_option("mount_type"),
            # The setting only. Each solve record says which frame it used.
            "solver_full_frame": cfg.get_option("solver_full_frame"),
            "solver_choice": cfg.get_option("solver_choice"),
            "imu_raw_units": {"accel_m_s2": ACCEL_UNIT, "gyro_deg_s": GYRO_UNIT},
            # The solves are J2000. The mount records are not.
            "mount_epoch": "JNow",
        }
        self._append_header(shared_state.datetime())

        # Write location to a separate file to avoid leaking it in shared recordings
        location = shared_state.location()
        self._loc_recorded = self._session_dir is None or self._write_location_sidecar(
            location
        )

        # Start flush thread
        self._stop_event.clear()
        self._flush_thread = threading.Thread(
            target=self._flush_loop, daemon=True, name="telemetry-flush"
        )
        self._flush_thread.start()
        logger.info(
            "Telemetry recording started: %s",
            self._session_dir or f"server {timestamp}",
        )

    def apply_sections(self, cfg):
        """Refresh the per-section record gates from config.

        Reads the ``telemetry_sections`` checklist (a list of enabled names);
        an absent value means all enabled. Safe to call on a live recording: a
        menu toggle takes effect on the next event of that class without
        restarting the session.
        """
        enabled = cfg.get_option(SECTION_CONFIG_OPTION)
        if enabled is None:
            enabled = SECTION_NAMES
        self.sections = {name: name in enabled for name in SECTION_NAMES}

    def _write_location_sidecar(self, location):
        """Write the .location sidecar. Returns True if written."""
        if not location or self._session_dir is None:
            return False
        loc_file = self._session_dir / "session.location"
        loc_data = {
            "lat": location.lat,
            "lon": location.lon,
            "altitude": location.altitude,
        }
        try:
            loc_file.write_text(json.dumps(loc_data))
        except OSError as e:
            self.failure = e
            return False
        return True

    def _append_header(self, dt):
        """Write a header. It has no location, which goes to its own file.

        camera_type + sqm_calibration snapshot the SQM/airglow constants
        (zero point, FOV, pedestal, red response, …) so the logged radio
        ingredients can be recomputed under a future calculation. Each header
        reads the camera again: at the start of the PiFinder, the shared state
        has a default until the camera process gives the real camera."""
        camera_type = None
        try:
            candidate = self._shared_state.camera_type()
            if isinstance(candidate, str):
                camera_type = candidate
        except Exception:
            pass
        self._append(
            {
                "t": unix_time_not_for_timers(),
                "e": "hdr",
                "dt": dt.isoformat() if dt else None,
                "cfg": {
                    **self._header_cfg,
                    "camera_type": camera_type,
                    "sqm_calibration": _sqm_calibration_snapshot(camera_type),
                },
            }
        )
        self._dt_recorded = dt is not None

    def update_session_context(self, dt, location):
        """Late-bind datetime/location that weren't available at start().

        A recording often starts before GPS lock; once time/place arrive,
        write an updated header record (the player keeps the last header
        seen) and the location sidecar, so the session replays with the
        correct clock and Alt/Az.
        """
        if not self.enabled:
            return
        if dt is not None and not self._dt_recorded:
            self._append_header(dt)
        if location is not None and not self._loc_recorded:
            self._loc_recorded = self._write_location_sidecar(location)

    def stop(self):
        """Stop the current recording session."""
        if not self.enabled:
            return
        self.enabled = False
        self._stop_event.set()
        if self._flush_thread:
            self._flush_thread.join(timeout=2)
            self._flush_thread = None
        self._do_flush()
        self._close_outputs()
        logger.info("Telemetry recording stopped")

    def _close_outputs(self):
        for output in self._outputs():
            try:
                output.close()
            except OSError as e:
                # The close writes what the last flush did not write.
                logger.warning("Telemetry: cannot close an output: %s", e)
        self._file = self._remote = None
        self._session_dir = None

    def record_imu(self, imu):
        """Record an :class:`ImuSample`. No-op if disabled.

        Stamps the record with the sample's own time (``imu.timestamp``)
        and dedupes on it: the integrator loop polls faster than the IMU
        updates, so the same sample is seen multiple times.

        When stationary, only records every _STATIONARY_DECIMATION-th sample
        to reduce file size during long sessions.
        """
        if not self.enabled or not self.sections["imu"] or imu is None:
            return
        if imu.timestamp == self._last_imu_timestamp:
            return  # same sample re-polled by a faster loop
        self._last_imu_timestamp = imu.timestamp
        moving = imu.moving
        if not moving:
            self._imu_skip_count += 1
            if self._imu_skip_count < _STATIONARY_DECIMATION:
                return
            self._imu_skip_count = 0
        else:
            self._imu_skip_count = 0
        record = {
            "t": _rf(unix_time(imu.timestamp)),
            "e": "imu",
            "q": _serialize_quat(imu.quat),
            "mv": moving,
            "st": imu.status,
        }
        self._append(record)

    @property
    def wants_raw_imu(self):
        return self.enabled and self.sections["imu_raw"]

    def record_imu_raw(self, batch):
        """Record the new readings of a batch from the IMU process.

        Each reading of ``s`` is [milliseconds after ``t``, acceleration x y z,
        turn rate x y z]. The header has the units. The acceleration has
        gravity in it, and the axes are those of the IMU."""
        if not self.wants_raw_imu:
            return
        readings = new_readings(batch, self._last_raw_time)
        if not readings:
            return
        self._last_raw_time = readings[-1][0]
        start = readings[0][0]
        self._append(
            {
                "t": _rf(unix_time(start)),
                "e": "imur",
                "s": [[round((r[0] - start) * 1000, 1), *r[1:]] for r in readings],
            }
        )

    def radio_due(self, now):
        """True when the SQM section records and the last radiometer sample is
        at least RADIO_INTERVAL_S old at ``now``."""
        return (
            self.enabled
            and self.sections["sqm"]
            and now - self._last_radio_time >= RADIO_INTERVAL_S
        )

    def is_new_radio(self, sample):
        """True when record_radio would record this sample."""
        if not sample:
            return False
        seq = sample.get("sequence")
        t = sample.get("captured_at")
        if seq is None or t is None or seq == self._last_radio_sequence:
            return False
        return self.radio_due(t)

    def record_radio(self, sample, sqm=None, floor=None):
        """Record one radiometer sample event (camera-side sky background).

        Ingredients (raw inputs — a future SQM/airglow algorithm can recompute
        the sky brightness from these alone): exp = exposure [s], bg / red /
        blue = green/red/blue Bayer background medians [ADU] (red/blue None on
        mono sensors), ped = per-frame optical-black pedestal [ADU] (None if
        the sensor exposes no shielded pixels), px = photometry image side
        [px], mad = background MAD [ADU], grad = quadrant gradient [ADU],
        gain = analogue gain of the frame, mode = what sets the exposure
        ("pid", "snr", "manual", "native").

        Derived (audit only — what the device published at capture time, so the
        floor and its warm-up are visible without a rerun; do NOT treat as
        ground truth if the calculation later changes): sqm = sky brightness
        [mag/arcsec²], floor = applied airglow floor [ADU/s].

        seq = camera frame sequence. Dedupes on sequence and rate-limits to
        ~1 Hz: the integrator loop polls far faster than frames arrive at
        night, and daytime short exposures produce many frames per second.
        """
        if not self.is_new_radio(sample):
            return
        seq = sample["sequence"]
        t = sample["captured_at"]
        self._last_radio_sequence = seq
        self._last_radio_time = t
        self._append(
            {
                "t": _rf(unix_time(t)),
                "e": "radio",
                "seq": int(seq),
                "exp": sample.get("exposure_sec"),
                "gain": _rfn(sample.get("analogue_gain")),
                "mode": sample.get("exposure_mode"),
                "bg": _rf(sample.get("background_per_pixel")),
                "mad": _rf(sample.get("background_mad")),
                "grad": _rf(sample.get("background_gradient")),
                "red": _rfn(sample.get("background_red")),
                "blue": _rfn(sample.get("background_blue")),
                "ped": _rfn(sample.get("optical_black_pedestal")),
                "px": sample.get("pixels_per_side"),
                "sqm": _rfn(sqm),
                "floor": _rfn(floor),
            }
        )

    def record_solve(self, solve_result, predicted=None):
        """Record a :class:`SolveResult`. No-op if disabled.

        ``predicted`` is the integrator's current aligned-axis estimate
        (the IMU-progressed :class:`Pointing`) just before the solve was
        applied, enabling drift measurement.

        Returns the timestamp used for the record, or None if not recorded.
        """
        if not self.enabled or not self.sections["solve"] or solve_result is None:
            return None
        t = unix_time_not_for_timers()
        success = isinstance(solve_result, SuccessfulSolve)
        diagnostics = solve_result.diagnostics
        record = {
            "t": _rf(t),
            "e": "solve",
            "ra": _rf(solve_result.aligned.RA) if success else None,
            "dec": _rf(solve_result.aligned.Dec) if success else None,
            "roll": _rf(solve_result.aligned.Roll) if success else None,
            "pred_ra": _rf(predicted.RA) if predicted is not None else None,
            "pred_dec": _rf(predicted.Dec) if predicted is not None else None,
            "cam_ra": _rf(solve_result.camera.RA) if success else None,
            "cam_dec": _rf(solve_result.camera.Dec) if success else None,
            "cam_roll": _rf(solve_result.camera.Roll) if success else None,
            "iq": _serialize_quat(solve_result.imu_anchor) if success else None,
            "matches": diagnostics.Matches,
            "rmse": _rfn(diagnostics.RMSE),
            # A full frame has more stars than the display frame, so the star
            # counts and times of the two frames cannot be compared.
            "full": diagnostics.FullFrame,
            "stars": diagnostics.Centroids,
            "solver": diagnostics.Solver,
            "sigma": diagnostics.Sigma,
            "hinted": diagnostics.Hinted,
            "fov": _rfn(diagnostics.FOV),
            "ms_extract": _rfn(diagnostics.T_extract),
            "ms_solve": _rfn(diagnostics.T_solve),
            "lsa": optional_unix_time(solve_result.last_solve_attempt),
            "lss": optional_unix_time(solve_result.last_solve_success),
            "src": "CAM" if success else "CAM_FAILED",
        }
        self._append(record)
        return t

    def record_ui_events(self, batch):
        """Record the new pages ("ui") and keys ("key") of the user.

        ``name`` is the class of the page, with the setting or the label of a
        menu. ``key`` is the name of the key, or "typed" on a page with text
        entry. ``woke`` is true for a key that only turned the screen on. See
        PiFinder.ui_log."""
        for sequence, event in batch:
            if sequence > self._last_ui_sequence:
                self._last_ui_sequence = sequence
                self._append(event)

    def record_target(self, target):
        """Record a target change event. Pass None when target is cleared.
        The record has no altitude and azimuth: with the time, they give the
        position of the observer."""
        if not self.enabled or not self.sections["target"]:
            return
        if target is None:
            target_id = None
        else:
            target_id = getattr(target, "object_id", None)

        if target_id == self._last_target_id:
            return
        self._last_target_id = target_id

        if target is None:
            record = {
                "t": _rf(unix_time_not_for_timers()),
                "e": "tgt",
                "name": None,
                "ra": None,
                "dec": None,
            }
        else:
            record = {
                "t": _rf(unix_time_not_for_timers()),
                "e": "tgt",
                "name": getattr(target, "display_name", None),
                "ra": _rf(target.ra) if target.ra is not None else None,
                "dec": _rf(target.dec) if target.dec is not None else None,
            }
        self._append(record)

    def _reset_mount(self):
        self.mount_events_seen = 0
        self._last_mount = None
        self._last_mount_time = 0.0
        self._last_mount_info = {}

    def record_mount_status(self, status):
        """Record where the mount says that it is, after a change.

        ``ra`` and ``dec`` are the position that the mount reports, before the
        point model and the pointing offset of PiFinder. ``mv`` is True during a
        slew, ``ph`` is the phase and ``side`` the pier side."""
        if not self.enabled:
            return
        position = [_rfn(status.mount_ra_deg), _rfn(status.mount_dec_deg)]
        state = [status.moving, status.phase, status.pier_side]
        if self._last_mount == (position, state):
            return
        if (
            self._last_mount is not None
            and self._last_mount[1] == state
            and status.updated - self._last_mount_time < MOUNT_POSITION_S
        ):
            return
        self._last_mount = (position, state)
        self._last_mount_time = status.updated
        self._append(
            {
                "t": _rf(unix_time(status.updated)),
                "e": MOUNT_STATE,
                "ra": position[0],
                "dec": position[1],
                "mv": status.moving,
                "ph": status.phase,
                "side": status.pier_side,
            }
        )

    def record_mount_events(self, events):
        """Record the new events of the mount process: gotos, syncs, model
        points and faults (mount_client.events). The first call also gives the
        last events from before the start of the recording."""
        if not self.enabled:
            return
        for event in new_events(events, self.mount_events_seen):
            self.mount_events_seen = event["n"]
            values = {k: v for k, v in event.items() if k != "n"}
            self._append({"t": values.pop("t"), "e": MOUNT_EVENT, **values})

    def record_mount_info(self, info):
        """Record the details of the mount (MountInfo) that changed: the driver,
        the mount type, the firmware, the point model and so on."""
        if not self.enabled:
            return
        details = asdict(info)
        # The port can be the network address of the mount.
        del details["port"]
        changed = {
            name: value
            for name, value in details.items()
            if name not in self._last_mount_info or self._last_mount_info[name] != value
        }
        if changed:
            self._last_mount_info = details
            self._append(
                {"t": _rf(unix_time_not_for_timers()), "e": MOUNT_INFO, **changed}
            )

    def _outputs(self):
        return [output for output in (self._file, self._remote) if output]

    def image_path(self, t):
        """Where the camera process must write the image of the solve at ``t``."""
        if not self.enabled:
            return None
        folder = self._remote.image_dir if self._remote else self._session_dir
        path = folder / f"img_{t:.3f}.png"
        if self._remote:
            self._remote.add_image(path)
        return path

    def get_session_dir(self):
        """Return current session directory path, or None."""
        return self._session_dir

    @property
    def session_bytes(self) -> int:
        """Bytes on disk for this session as of the last flush."""
        return self._session_bytes

    @property
    def images_capped(self) -> bool:
        """True once the session has grown past its size cap.

        Frame saving is suspended while this holds; the (small) event log
        continues, so the cap bounds growth without ending the session.
        """
        return bool(self.max_session_bytes) and (
            self._session_bytes >= self.max_session_bytes
        )

    def _refresh_session_bytes(self):
        """Measure the session directory (event log plus any saved frames).

        Frames are written by the camera process, so the recorder cannot count
        them as it writes; measuring the directory captures both. Called from
        the flush path, i.e. at most every 5 seconds.
        """
        if not self.max_session_bytes:
            return
        total = 0
        if self._session_dir is None:
            if self._remote is None:
                return
            total = self._remote.sent_bytes
        else:
            try:
                with os.scandir(self._session_dir) as entries:
                    for entry in entries:
                        if entry.is_file():
                            total += entry.stat().st_size
            except OSError:
                return  # a transient stat failure must not break recording
        self._session_bytes = total
        if self.images_capped and not self._cap_logged:
            self._cap_logged = True
            logger.warning(
                "Telemetry session reached its %d MB cap (%d MB recorded); "
                "suspending frame capture, event log continues",
                self.max_session_bytes // (1024 * 1024),
                total // (1024 * 1024),
            )

    def flush(self):
        """Time-gated flush - only actually flushes every 5 seconds."""
        if not self.enabled:
            return
        now = time.monotonic()
        if now - self._last_flush >= 5.0:
            self._do_flush()
            self._last_flush = now

    def _do_flush(self):
        """Flush the buffer to the session file or the server.

        Locked: the background flush thread and the integrator loop's
        time-gated flush may run concurrently, and interleaved writes
        would scramble event order.
        """
        with self._flush_lock:
            outputs = self._outputs()
            if not outputs:
                return
            if self._dropped_events:
                logger.warning(
                    "Telemetry buffer overflow: %d events dropped since last flush",
                    self._dropped_events,
                )
                self._dropped_events = 0
            lines = []
            while self._buffer:
                try:
                    lines.append(self._buffer.popleft())
                except IndexError:
                    break
            try:
                for output in outputs:
                    output.writelines(lines)
                    output.flush()
            except OSError as e:
                self.failure = e

    def _flush_loop(self):
        """Background thread that flushes every 5 seconds, and faster while the
        socket of the server connection is full or an image waits."""
        while not self._stop_event.is_set():
            self._stop_event.wait(0.2 if self._remote and self._remote.busy else 5.0)
            self._do_flush()
            # Runs unconditionally: frames can grow the session even in a
            # stretch where no events were buffered to flush.
            self._refresh_session_bytes()


class TelemetryPlayer:
    """
    Reads a recorded JSONL session and replays events with original timing.
    """

    def __init__(self, path):
        self.path = Path(path)
        self.events = []
        self.header = None
        self._index = 0
        self._base_time = None
        self._replay_start = None
        self._load()

    def _load(self):
        """Load all events from the JSONL file.

        Tolerates corrupt lines (e.g. a truncated tail from a power cut
        mid-recording): unparseable or timestamp-less lines are skipped
        with a warning instead of aborting the load.
        """
        file_path = self.path
        if file_path.is_dir():
            file_path = file_path / "session.jsonl"

        skipped = 0
        with open(file_path) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    skipped += 1
                    continue
                if not isinstance(event, dict) or "t" not in event:
                    skipped += 1
                    continue
                if event.get("e") == "hdr":
                    self.header = event
                elif event.get("e") not in MOUNT_RECORDS:
                    self.events.append(event)

        if skipped:
            logger.warning(
                "Skipped %d corrupt telemetry lines in %s", skipped, file_path
            )
        if self.events:
            self._base_time = self.events[0]["t"]
        logger.info("Loaded telemetry: %d events from %s", len(self.events), file_path)

    def reset(self):
        """Reset replay to the beginning."""
        self._index = 0
        self._replay_start = None

    def get_next_event(self):
        """
        Return the next event if its relative timestamp has elapsed,
        otherwise return None. Call this in a loop.

        Returns (event_dict, done_bool).
        """
        if self._index >= len(self.events):
            return None, True

        if self._replay_start is None:
            self._replay_start = time.monotonic()

        event = self.events[self._index]
        event_offset = event["t"] - self._base_time
        elapsed = time.monotonic() - self._replay_start

        if elapsed >= event_offset:
            self._index += 1
            return event, self._index >= len(self.events)

        return None, False

    @property
    def progress(self):
        """Return replay progress as a fraction 0.0-1.0."""
        if not self.events:
            return 1.0
        return self._index / len(self.events)

    @property
    def total_events(self):
        return len(self.events)

    @property
    def current_index(self):
        return self._index

    @property
    def shift(self):
        """From a time in the recording to the time.monotonic() of its replay."""
        return (self._replay_start or 0.0) - (self._base_time or 0.0)

    @staticmethod
    def event_to_solve_result(event, shift=0.0):
        """Convert a recorded solve event back into a SolveResult message.

        A recorded ``ra`` of None means the original attempt failed —
        rebuild it as a :class:`FailedSolve`; otherwise as a
        :class:`SuccessfulSolve`. ``shift`` is added to its times.
        """
        t = event["t"]
        attempt = (event.get("lsa") or t) + shift
        success = event.get("lss")
        diagnostics = SolveDiagnostics(
            Matches=event.get("matches") or 0,
            RMSE=event.get("rmse"),
        )

        if event.get("ra") is None:
            return FailedSolve(
                diagnostics=diagnostics,
                last_solve_attempt=attempt,
                last_solve_success=success + shift if success else None,
            )

        aligned = Pointing(
            RA=event["ra"],
            Dec=event["dec"],
            Roll=event.get("roll") or 0.0,
        )
        if event.get("cam_ra") is not None:
            camera = Pointing(
                RA=event["cam_ra"],
                Dec=event["cam_dec"],
                Roll=event.get("cam_roll") or 0.0,
            )
        else:
            # Recordings without camera-axis data: fall back to aligned.
            camera = aligned

        imu_anchor = None
        iq = event.get("iq")
        if iq:
            imu_anchor = quaternion_module.quaternion(iq[0], iq[1], iq[2], iq[3])

        return SuccessfulSolve(
            camera=camera,
            aligned=aligned,
            imu_anchor=imu_anchor,
            last_solve_attempt=attempt,
            last_solve_success=(success or t) + shift,
            diagnostics=diagnostics,
        )

    @staticmethod
    def event_to_imu_sample(event, shift=0.0):
        """Convert a recorded IMU event into an ImuSample, or None if no quat.
        ``shift`` is added to its time."""
        q = event.get("q")
        if not q:
            return None
        return ImuSample(
            quat=quaternion_module.quaternion(q[0], q[1], q[2], q[3]),
            timestamp=event["t"] + shift,
            status=event.get("st", 0),
            moving=event.get("mv", False),
        )


class TelemetryManager:
    """
    Facade over TelemetryRecorder and TelemetryPlayer.

    Owns all telemetry I/O: command dispatch, recording, replay state,
    image saving, and console/camera queue messaging.  The integrator
    only needs to call a handful of one-liners and feed replayed
    messages through its normal apply/advance paths.
    """

    def __init__(self, cfg, shared_state, console_queue, camera_command_queue=None):
        self._cfg = cfg
        self._shared_state = shared_state
        self._console_queue = console_queue
        self._camera_command_queue = camera_command_queue
        self._recorder = TelemetryRecorder()
        self._player = None
        # One console notice per session when the size cap suspends frames.
        self._cap_announced = False
        # Pre-replay state to restore when replay ends.
        self._saved_location = None
        self._datetime_overridden = False
        # The time.monotonic() of the next look at the raw IMU readings.
        self._raw_poll = 0.0
        # The time.monotonic() of the next look at the mount.
        self._mount_poll = 0.0
        self._ui_poll = 0.0
        if cfg.get_option("telemetry_record"):
            self._recorder.start(cfg, shared_state)
        self._request_raw_imu()

    @property
    def replaying(self):
        return self._player is not None

    def poll_commands(self, command_queue):
        """Check for and dispatch any pending telemetry commands."""
        if command_queue is None:
            return
        try:
            cmd = command_queue.get(block=False)
            if isinstance(cmd, tuple):
                self.handle_command(cmd[0], cmd[1])
        except queue.Empty:
            pass

    def handle_command(self, cmd_name, cmd_arg):
        """Dispatch a telemetry command."""
        self._dispatch(cmd_name, cmd_arg)
        self._request_raw_imu()

    def _dispatch(self, cmd_name, cmd_arg):
        if cmd_name == "telemetry_record_on":
            self._cap_announced = False
            self._recorder.start(self._cfg, self._shared_state)
            if self._recorder.enabled:
                self._console_queue.put("Telemetry: Recording")

        elif cmd_name == "telemetry_record_off":
            self._recorder.stop()
            self._console_queue.put("Telemetry: Stopped")

        elif cmd_name == "telemetry_update_sections":
            # A section toggle in the menu; apply it to a live recording so the
            # change takes effect without stopping and restarting the session.
            self._recorder.apply_sections(self._cfg)

        elif cmd_name == "replay":
            logger.info("Entering replay mode: %s", cmd_arg)
            try:
                self._player = TelemetryPlayer(cmd_arg)
            except OSError as e:
                # Missing/unreadable session must not kill the integrator.
                # The UI already stopped the camera, so restart it.
                logger.error("Failed to load telemetry session %s: %s", cmd_arg, e)
                self._restart_camera()
                self._console_queue.put("Telemetry: Replay load failed")
                return
            if self._player.header:
                self._apply_replay_header(self._player.header, self._shared_state)
            self._console_queue.put("Telemetry: Replay started")

        elif cmd_name == "replay_stop":
            logger.info("Exiting replay mode")
            self._end_replay("Telemetry: Replay stopped")

    def next_replay_message(self):
        """Return the next replayed message, or None.

        Converts the next due recorded event into a
        :class:`SuccessfulSolve` / :class:`FailedSolve` / :class:`ImuSample`
        for the integrator to feed through its normal paths. Returns None
        when no event is due yet. Automatically clears replay state and
        restarts the camera when the session is exhausted.
        """
        if self._player is None:
            return None
        event, done = self._player.get_next_event()
        if done and event is None:
            logger.info("Replay finished")
            self._end_replay("Telemetry: Replay finished")
            return None
        if event is None:
            return None

        event_type = event.get("e")
        try:
            if event_type == "imu":
                return TelemetryPlayer.event_to_imu_sample(event, self._player.shift)
            elif event_type == "solve":
                return TelemetryPlayer.event_to_solve_result(event, self._player.shift)
        except (KeyError, IndexError, TypeError) as e:
            # A malformed event must not kill the integrator mid-replay.
            logger.warning("Skipping malformed replay event: %s", e)
        return None

    def record_radio(self):
        """Record the last radiometer sample (no-op while replaying).

        Pulls the last published SQM value and applied airglow floor from
        shared state so each camera-side background frame is stamped with the
        sky brightness the device was reporting at the time.

        The integrator calls this 30 times per second, and each read of the
        shared state is a call to another process. So nothing is read until a
        sample is due, and the SQM values only for a sample to record.
        """
        if self.replaying or not self._recorder.radio_due(time.monotonic()):
            return
        sample = self._shared_state.sqm_radiometer_sample()
        if not self._recorder.is_new_radio(sample):
            return
        sqm_value = None
        floor = None
        try:
            sqm_state = self._shared_state.sqm()
            if sqm_state is not None:
                sqm_value = getattr(sqm_state, "value", None)
            details = self._shared_state.sqm_details()
            if details:
                floor = details.get("skyglow_floor")
        except Exception:
            # Shared-state access must never break recording.
            pass
        self._recorder.record_radio(sample, sqm=sqm_value, floor=floor)

    def record_solve(self, solve_result, predicted=None):
        """Record a solve event and save the frame if its section is on.

        ``record_solve`` returns a timestamp only when the Solves section is
        enabled, so image saving is naturally gated on solves as well as the
        Images and Full Frame sections. Each solve has one image at most.
        """
        if self.replaying:
            return
        t = self._recorder.record_solve(solve_result, predicted)
        if t is not None and self._recorder.images_capped:
            if not self._cap_announced:
                self._cap_announced = True
                self._console_queue.put("Telemetry: Size cap, frames off")
            return
        full = self._recorder.sections.get("images_full")
        if (
            t is not None
            and (full or self._recorder.sections.get("images"))
            and self._camera_command_queue is not None
        ):
            path = self._recorder.image_path(t)
            if path:
                command = "save_full_image" if full else "save_image"
                self._camera_command_queue.put(f"{command}:{path}")

    def record_imu(self, imu):
        if self.replaying:
            return
        self._recorder.record_imu(imu)

    def _request_raw_imu(self):
        """Tell the IMU process if it must read the raw values."""
        self._shared_state.set_imu_raw_wanted(
            self._recorder.wants_raw_imu and not self.replaying
        )

    def _poll_ui_events(self):
        """The batches overlap, so a check now and then is sufficient."""
        now = time.monotonic()
        if not self._recorder.enabled or self.replaying or now < self._ui_poll:
            return
        self._ui_poll = now + UI_POLL_S
        self._recorder.record_ui_events(self._shared_state.ui_events())

    def _poll_raw_imu(self):
        """The batches overlap, so a check now and then is sufficient."""
        now = time.monotonic()
        if not self._recorder.wants_raw_imu or self.replaying or now < self._raw_poll:
            return
        self._raw_poll = now + RAW_IMU_POLL_S
        self._recorder.record_imu_raw(self._shared_state.imu_raw())

    def _poll_mount(self):
        """Record what the mount process wrote to the shared state."""
        now = time.monotonic()
        if not self._recorder.enabled or self.replaying or now < self._mount_poll:
            return
        self._mount_poll = now + MOUNT_POLL_S
        status = self._shared_state.mount_status()
        if not isinstance(status, MountStatus):
            return
        self._recorder.record_mount_status(status)
        if status.event_count > self._recorder.mount_events_seen:
            self._recorder.record_mount_events(self._shared_state.mount_events())
        info = self._shared_state.mount_info()
        if isinstance(info, MountInfo):
            self._recorder.record_mount_info(info)

    def flush(self):
        self._poll_target()
        self._poll_ui_events()
        self._poll_raw_imu()
        self._poll_mount()
        self._update_session_context()
        self._recorder.flush()
        self._stop_after_failure()

    def _stop_after_failure(self):
        """End a recording that cannot write, for example on a full card."""
        error = self._recorder.failure
        if error is None:
            return
        logger.error("Telemetry recording stopped, a write failed: %s", error)
        self._recorder.stop()
        self._recorder.failure = None
        self._request_raw_imu()
        self._console_queue.put("Telemetry: Write failed")

    def _update_session_context(self):
        """Late-bind session datetime/location once they become available."""
        rec = self._recorder
        if not rec.enabled or (rec._dt_recorded and rec._loc_recorded):
            return
        rec.update_session_context(
            self._shared_state.datetime(), self._shared_state.location()
        )

    def _poll_target(self):
        """Check if the user's target changed and record it."""
        if not self._recorder.enabled:
            return
        try:
            target = self._shared_state.ui_state().target()
        except Exception:
            return
        self._recorder.record_target(target)

    def stop(self):
        self._recorder.stop()

    def _restart_camera(self):
        if self._camera_command_queue is not None:
            self._camera_command_queue.put("start")

    def _end_replay(self, console_msg):
        """Leave replay mode: restore hijacked state and restart the camera."""
        self._player = None
        if self._saved_location is not None:
            self._shared_state.set_location(self._saved_location)
            self._saved_location = None
        if self._datetime_overridden:
            # Clear the forced replay clock so GPS time updates resume.
            self._shared_state.reset_datetime()
            self._datetime_overridden = False
        self._restart_camera()
        self._console_queue.put(console_msg)

    def _apply_replay_header(self, hdr, shared_state):
        """Apply location/datetime from a replay session header.

        The pre-replay location is saved for restoration by _end_replay.
        """
        loc_data = self._load_replay_location()
        if loc_data:
            self._saved_location = copy.deepcopy(shared_state.location())
            loc = shared_state.location()
            loc.lat = loc_data["lat"]
            loc.lon = loc_data["lon"]
            loc.altitude = loc_data["altitude"]
            loc.lock = True
            loc.source = "replay"
            shared_state.set_location(loc)
        if hdr.get("dt"):
            replay_dt = datetime.fromisoformat(hdr["dt"])
            # The header may have been written later than the first event
            # (e.g. a late-bound header once GPS time arrived); shift dt
            # back so the clock matches the start of the event stream.
            base_time = self._player._base_time if self._player else None
            if base_time is not None and hdr.get("t") is not None:
                replay_dt -= timedelta(seconds=max(0.0, hdr["t"] - base_time))
            # force=True so a recording from the past actually overwrites
            # the current clock — set_datetime otherwise rejects "older"
            # times, and it also blocks later GPS updates mid-replay.
            shared_state.set_datetime(replay_dt, force=True)
            self._datetime_overridden = True

        cfg = hdr.get("cfg", {})
        recorded_mount = cfg.get("mount_type")
        current_mount = self._cfg.get_option("mount_type")
        if recorded_mount and current_mount and recorded_mount != current_mount:
            logger.warning(
                "Replay mount_type '%s' differs from current config '%s'",
                recorded_mount,
                current_mount,
            )

    def _load_replay_location(self):
        """Load location from the .location sidecar file, or None."""
        if self._player is None:
            return None
        loc_file = self._player.path
        if loc_file.is_file():
            loc_file = loc_file.parent / "session.location"
        else:
            loc_file = loc_file / "session.location"
        if loc_file.exists():
            try:
                return json.loads(loc_file.read_text())
            except (json.JSONDecodeError, OSError):
                return None
        return None
