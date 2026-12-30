"""The sync setting (mount_control_sync). Off: PiFinder never syncs the
mount. It keeps a pointing offset (mount position minus plate solve) and
adds it to each goto, so a pointing model in the mount does not change."""

import json
import time
from pathlib import Path
from queue import Queue
from unittest.mock import Mock

import pytest

from PiFinder.mount_client import control, target_follow
from PiFinder.mount_client import settings as mount_settings
from PiFinder.mount_client.control import MountControlBase, MountControlPhases
from PiFinder.mount_client.control_indi import MountControlIndi
from PiFinder.mount_client.report import report_sections
from PiFinder.mount_client.settings import MountSettings
from PiFinder.state import SharedStateObj
from PiFinder.types.mount import MountStatus

from tests.mount_client.test_mount_tracking import DRIVER, Client

pytestmark = pytest.mark.unit

ROOT = Path(__file__).parents[3]

# The pointing error of the mount: the mount position minus the sky
# position, in degrees of RA and Dec.
ERROR = (1.5, -0.8)
START = (100.0, 30.0)
TARGET = (50.0, 20.0)


def _run(gen) -> None:
    for _step in gen:
        pass


def _phase(mount) -> None:
    _run(mount._process_phase(retry_count=1, delay=0.0))


def _mount(sync: bool = False) -> MountControlBase:
    """A mount with the pointing error ERROR. A goto puts the mount at the
    position that it gets, and each plate solve shows the sky position of
    the mount at that moment."""
    mount = MountControlBase(Queue(), Queue(), Mock(spec=SharedStateObj))
    mount.notify = Mock()
    mount.sync_enabled = Mock(return_value=sync)
    mount.init_mount = Mock(return_value=True)
    mount.sync_mount = Mock(return_value=True)
    mount.is_mount_moving = Mock(return_value=False)
    mount.current_ra, mount.current_dec = START
    mount.gotos = []
    clock = [time.monotonic() + 3600.0]

    def solve():
        clock[0] += 1.0
        return (
            (mount.current_ra - ERROR[0]) % 360.0,
            mount.current_dec - ERROR[1],
            clock[0],
        )

    def goto(ra, dec):
        mount.gotos.append((round(ra, 6), round(dec, 6)))
        mount.current_ra, mount.current_dec = ra, dec
        return True

    mount.latest_solve = Mock(side_effect=solve)
    mount.move_mount_to_target = Mock(side_effect=goto)
    return mount


def _goto(mount, target=TARGET) -> None:
    """A goto, then the phases until the mount is on target or stops."""
    _run(
        mount._process_command(
            {"type": "goto_target", "ra": target[0], "dec": target[1]}
        )
    )
    for _i in range(10):
        if mount.state in (
            MountControlPhases.MOUNT_DRIFT_COMPENSATION,
            MountControlPhases.MOUNT_TRACKING,
        ):
            return
        _phase(mount)


def _messages(mount) -> list:
    return [c.args[0] for c in mount.notify.call_args_list]


def _warnings(mount) -> list:
    return [m for m in mount.console_queue.queue if m[0] == "WARNING"]


# Goto and refine


def test_the_goto_adds_the_offset_of_the_solve_before_it():
    mount = _mount()
    _goto(mount)
    assert mount.gotos == [(TARGET[0] + ERROR[0], TARGET[1] + ERROR[1])]
    assert mount.state == MountControlPhases.MOUNT_DRIFT_COMPENSATION
    mount.sync_mount.assert_not_called()


def test_refine_corrects_the_offset_without_a_sync():
    mount = _mount()
    # No solve before the goto: it uses the solve from before the last move.
    mount._last_motion = time.monotonic() + 7200.0
    _goto(mount)
    assert mount.gotos == [TARGET, (TARGET[0] + ERROR[0], TARGET[1] + ERROR[1])]
    assert mount.state == MountControlPhases.MOUNT_DRIFT_COMPENSATION
    mount.sync_mount.assert_not_called()
    assert mount._pointing_offset == pytest.approx(ERROR)


def test_the_offset_works_across_ra_zero():
    mount = _mount()
    mount.current_ra = 0.5
    _goto(mount, (359.0, 20.0))
    ra, dec = mount.gotos[-1]
    assert ra == pytest.approx(0.5)
    assert dec == pytest.approx(19.2)
    assert mount.state == MountControlPhases.MOUNT_DRIFT_COMPENSATION


def test_with_sync_on_the_goto_syncs_and_sends_the_target():
    mount = _mount(sync=True)
    _run(mount._process_command({"type": "goto_target", "ra": 50.0, "dec": 20.0}))
    mount.sync_mount.assert_called_once()
    assert mount.gotos == [TARGET]
    assert mount._pointing_offset == (0.0, 0.0)


def test_refine_without_a_mount_position_stops():
    mount = _mount()
    mount.target_ra, mount.target_dec = TARGET
    mount.current_ra = mount.current_dec = None
    mount.latest_solve = Mock(return_value=(48.0, 21.0, time.monotonic() + 3600.0))
    mount.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE
    mount._refine_after = 0.0
    _phase(mount)
    assert mount.state == MountControlPhases.MOUNT_STOPPED
    assert _warnings(mount) == [["WARNING", "No mount position"]]
    mount.sync_mount.assert_not_called()


# The syncs that the offset replaces


def test_the_connect_sends_no_sync_and_the_first_solve_sets_the_offset():
    mount = _mount()
    mount.init_solve_ra, mount.init_solve_dec = 10.0, 20.0
    mount._pointing_offset = (3.0, 3.0)
    mount.state = MountControlPhases.MOUNT_INIT_TELESCOPE
    _phase(mount)
    mount.init_mount.assert_called_once_with(solve_ra_deg=None, solve_dec_deg=None)
    assert mount._pointing_offset == (0.0, 0.0)
    _phase(mount)
    assert mount._pointing_offset == pytest.approx(ERROR)
    assert _messages(mount)[-1] == "Offset set"
    mount.sync_mount.assert_not_called()


def test_with_sync_on_the_connect_syncs_to_the_solve():
    mount = _mount(sync=True)
    mount.init_solve_ra, mount.init_solve_dec = 10.0, 20.0
    mount.state = MountControlPhases.MOUNT_INIT_TELESCOPE
    _phase(mount)
    mount.init_mount.assert_called_once_with(solve_ra_deg=10.0, solve_dec_deg=20.0)


def test_the_sync_command_sets_the_offset():
    mount = _mount()
    _run(mount._process_command({"type": "sync", "ra": 98.0, "dec": 31.0}))
    assert mount._pointing_offset == pytest.approx((2.0, -1.0))
    assert _messages(mount) == ["Offset set"]
    mount.sync_mount.assert_not_called()


def test_the_sync_command_without_a_mount_position_warns():
    mount = _mount()
    mount.state = MountControlPhases.MOUNT_TRACKING
    mount.current_ra = mount.current_dec = None
    mount.latest_solve = Mock(return_value=(48.0, 21.0, time.monotonic()))
    _run(mount._process_command({"type": "sync"}))
    assert _warnings(mount) == [["WARNING", "No mount position"]]
    assert mount.state == MountControlPhases.MOUNT_TRACKING


# What PiFinder shows and checks


def test_the_status_shows_the_sky_position():
    mount = _mount()
    mount.target_ra, mount.target_dec = START[0] - ERROR[0], START[1] - ERROR[1]
    mount._pointing_offset = ERROR
    status = mount.mount_status()
    assert status.ra_deg == pytest.approx(START[0] - ERROR[0])
    assert status.dec_deg == pytest.approx(START[1] - ERROR[1])
    assert status.distance_deg == pytest.approx(0.0, abs=1e-9)


def test_the_altitude_limit_uses_the_sky_position():
    mount = _mount()
    mount._pointing_offset = ERROR
    mount.altitude_limit = Mock(return_value=10.0)
    mount.altitude_deg = Mock(return_value=20.0)
    assert not mount._step_past_limit(1.0, 0.0, 1.0)
    first = mount.altitude_deg.call_args_list[0].args
    assert first == pytest.approx((START[0] - ERROR[0], START[1] - ERROR[1]))


def test_the_info_has_the_offset_only_with_sync_off():
    mount = _mount()
    mount._pointing_offset = ERROR
    assert mount.mount_info().pointing_offset == ERROR
    assert _mount(sync=True).mount_info().pointing_offset is None


def test_the_report_shows_the_offset_and_the_setting():
    mount = _mount()
    mount._pointing_offset = ERROR
    mount.state = MountControlPhases.MOUNT_TRACKING
    now = time.monotonic()
    status: MountStatus = mount.mount_status(now)
    sections = report_sections(
        status,
        mount.mount_info(),
        MountSettings(True, "SAL-33", sync=False),
        now=now,
    )
    rows = {section.header: dict(section.rows) for section in sections}
    assert rows["Position"]["Offset RA"] == "+1.500°"
    assert rows["Position"]["Offset Dec"] == "-0.800°"
    assert rows["Settings"]["Mount sync"] == "Off"


@pytest.mark.parametrize("model", ["pifinder", "mount"])
def test_the_report_tells_that_a_point_model_does_not_use_the_sync(model):
    settings = MountSettings(True, "SAL-33", sync=True, pointing_model=model)
    sections = report_sections(None, None, settings)
    rows = {section.header: dict(section.rows) for section in sections}
    assert rows["Settings"]["Mount sync"] == "Not used"


def test_a_follow_starts_with_the_offset(monkeypatch):
    mount = _mount()
    mount._pointing_offset = ERROR
    mount.shared_state.location.return_value = Mock(lock=True)
    mount.clock = Mock(return_value=time.monotonic())
    follow = Mock(aim_count=1, lead_s=20.0)
    follow.name = "ISS"
    follow.point.return_value = Mock(alt=45.0)
    follow.aim.return_value = Mock(ra=TARGET[0], dec=TARGET[1], alt=45.0)
    monkeypatch.setattr(target_follow, "target_from_command", Mock())
    monkeypatch.setattr(control, "TargetFollow", Mock(return_value=follow))
    mount._start_follow({"type": "follow_target"})
    assert mount._follow_offset == (-ERROR[0], -ERROR[1])
    assert mount.gotos == [(TARGET[0] + ERROR[0], TARGET[1] + ERROR[1])]


# A change of the setting


def test_a_change_resets_the_offset_and_waits_for_the_next_solve():
    mount = _mount()
    mount.state = MountControlPhases.MOUNT_TRACKING
    mount._pointing_offset = ERROR
    mount._recenter_armed = True
    mount.sync_setting_changed()
    assert mount._pointing_offset == (0.0, 0.0)
    assert not mount._recenter_armed
    assert mount._sync_after_init is not None
    _phase(mount)
    assert mount._pointing_offset == pytest.approx(ERROR)


def test_the_setting_is_on_by_default_and_live():
    assert MountSettings().sync is True
    defaults = json.loads((ROOT / "default_config.json").read_text())
    assert defaults["mount_control_sync"] is True
    assert MountSettings(sync=False).options()["mount_control_sync"] is False
    base = MountSettings(True, "SAL-33")
    assert base.only_live_fields_differ(MountSettings(True, "SAL-33", sync=False))
    assert MountControlBase(Queue(), Queue(), Mock()).sync_enabled()


def test_the_web_form_checkbox():
    form = {"connection": "usb", "baud": "9600"}
    assert not mount_settings.settings_from_form(form).sync
    assert mount_settings.settings_from_form({**form, "sync": "on"}).sync


def test_the_menu_item():
    from PiFinder.ui import callbacks, menu_structure

    items = menu_structure._mount_control_menu["items"]
    entry = next(i for i in items if i["name"] == "Mount sync")
    assert entry["config_option"] == "mount_control_sync"
    assert entry["post_callback"] is callbacks.mount_settings_changed
    assert [(i["name"], i["value"]) for i in entry["items"]] == [
        ("Off", False),
        ("On", True),
    ]


# The INDI mount


def _indi(sync: bool) -> MountControlIndi:
    shared_state = Mock(spec=SharedStateObj)
    shared_state.location.return_value = None
    shared_state.datetime.return_value = None
    settings = MountSettings(True, "Telescope Simulator", sync=sync)
    mount = MountControlIndi(Queue(), Queue(), shared_state, None, settings)
    mount.client = Client(DRIVER)
    mount.device = "Mount"
    mount.state = MountControlPhases.MOUNT_TRACKING
    mount._mount_current_position(*START)
    return mount


def _sync_sends(mount) -> list:
    return [c for c in mount.client.sent if c == ("switch", "ON_COORD_SET", "SYNC")]


def test_indi_sends_no_sync_with_the_setting_off():
    mount = _indi(sync=False)
    _run(mount._process_command({"type": "sync", "ra": 98.0, "dec": 31.0}))
    assert _sync_sends(mount) == []
    assert mount._pointing_offset == pytest.approx((2.0, -1.0))
    mount.update_site = Mock()
    _run(mount._process_command({"type": "goto_target", "ra": 50.0, "dec": 20.0}))
    assert _sync_sends(mount) == []
    position = [
        c for c in mount.client.sent if c[:2] == ("number", "EQUATORIAL_EOD_COORD")
    ]
    assert position[-1][2]["RA"] == pytest.approx(52.0 / 15.0)
    assert position[-1][2]["DEC"] == pytest.approx(19.0)


def test_indi_syncs_with_the_setting_on():
    mount = _indi(sync=True)
    _run(mount._process_command({"type": "sync", "ra": 98.0, "dec": 31.0}))
    assert _sync_sends(mount) == [("switch", "ON_COORD_SET", "SYNC")]


def test_indi_a_live_change_keeps_the_connection():
    mount = _indi(sync=True)
    mount.disconnect_mount = Mock()
    new = MountSettings(**{**mount.settings.as_dict(), "sync": False})
    mount._load_settings = lambda: new
    mount.reload_settings()
    mount.disconnect_mount.assert_not_called()
    assert not mount.sync_enabled()
    assert mount.state == MountControlPhases.MOUNT_TRACKING
    assert mount._sync_after_init is not None
