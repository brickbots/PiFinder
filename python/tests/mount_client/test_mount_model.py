"""The model inside the mount: the build with an OnStep driver. The fake
driver counts the points as the firmware does (Command.ino, :A3# and :CM#)."""

import time
from queue import Queue
from unittest.mock import Mock

import pytest

from PiFinder.mount_client import control_indi, mount_model
from PiFinder.mount_client import settings as mount_settings
from PiFinder.mount_client.control import MountControlPhases
from PiFinder.mount_client.control_indi import MountControlIndi
from PiFinder.mount_client.settings import MountSettings
from PiFinder.mount_client.target_follow import angular_distance
from PiFinder.state import SharedStateObj
from PiFinder.types.mount import (
    BUILD_FAILED,
    MODEL_NONE,
    MODEL_OPEN,
    MODEL_READY,
    MODEL_UNKNOWN,
    MODEL_UNSUPPORTED,
)

from tests.mount_client.test_mount_tracking import DRIVER, Client
from tests.mount_client.test_pointing_model_build import NOW, _messages, _run, _warnings

pytestmark = pytest.mark.unit

PHASES = MountControlPhases
ONSTEP = {
    **DRIVER,
    "TELESCOPE_HOME": {"GO": False, "SET": False},
    "AlignStars": {str(n): False for n in range(1, 10)},
    "NewAlignStar": {"0": False, "1": False},
    "NewAlignStar2": {"0": False},
    "Align Process": {"5": "Not Updated", "6": "Not Updated", "7": "Not Updated"},
    "OnStep Status": {"Park": "UnParked"},
    "Align OnStep results": {"0": "Available once Aligned", "1": "Available"},
}


class OnStepClient(Client):
    """OnStep: at home, the start command counts from 1. A sync adds one."""

    def __init__(self, max_points=9):
        super().__init__(ONSTEP)
        self.progress = self.props["Align Process"].elements
        self.progress.update({"5": str(max_points), "6": "0", "7": "0"})
        self.log: list = []
        self.stars = 0
        self.syncing = False
        self.homes = True
        self.refuse_at = 0

    def get_value(self, device, name, element):
        prop = self.props.get(name)
        return None if prop is None else prop.elements.get(element)

    def messages(self, device=""):
        return []

    def set_switch(self, device, name, element, on=True):
        if name not in self.props:
            return False
        if name == "TELESCOPE_HOME":
            self.log.append("home")
            if self.homes:
                self.props["OnStep Status"].elements["Park"] = "At Home and UnParked"
        elif name == "AlignStars":
            self.stars = int(element)
        elif name == "NewAlignStar":
            self.log.append(f"start {self.stars}")
            self.progress.update({"6": "1", "7": str(self.stars)})
        elif name == "NewAlignStar2":
            self.log.append("store")
        elif name == "ON_COORD_SET":
            self.syncing = element == "SYNC"
        return True

    def set_number(self, device, name, values):
        if name != "EQUATORIAL_EOD_COORD":
            return True
        if not self.syncing:
            self.log.append("goto")
            return True
        self.log.append("sync")
        current, total = int(self.progress["6"].replace(":", "10")), self.stars
        if self.refuse_at and current == self.refuse_at:
            self.progress.update({"6": "0", "7": "0"})
        elif 1 <= current <= total:
            self.progress["6"] = ":" if current == 9 else str(current + 1)
        return True


def _mount(client=None, choice=mount_settings.MODEL_MOUNT) -> MountControlIndi:
    shared_state = Mock(spec=SharedStateObj)
    shared_state.location.return_value = Mock(
        lock=True, lat=51.0, lon=4.0, altitude=0.0
    )
    shared_state.datetime.return_value = NOW
    settings = MountSettings(True, "LX200 OnStep", pointing_model=choice)
    mount = MountControlIndi(Queue(), Queue(), shared_state, None, settings)
    mount.client = client or OnStepClient()
    mount.device = "Mount"
    mount.state = PHASES.MOUNT_TRACKING
    mount.notify = Mock()
    mount.update_site = Mock()
    mount.is_altaz = Mock(return_value=True)
    mount.slew_active = Mock(return_value=False)
    mount._mount_current_position(100.0, 30.0)
    mount.refine_solve_timeout_s = 0.0
    mount.clouds = lambda number: False
    clock = [time.monotonic() + 3600.0]

    def solve():
        clock[0] += 10.0
        if mount.clouds(mount.client.log.count("goto")):
            return None
        target = (mount.target_ra or 100.0, mount.target_dec or 30.0)
        return target[0] + 0.3, target[1], clock[0]

    mount.latest_solve = solve
    return mount


def _build(mount) -> None:
    _run(mount._process_command({"type": "build_model"}))
    if mount.state == PHASES.MOUNT_MODEL_BUILD:
        _run(mount._process_phase(retry_count=1, delay=0.0))


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(control_indi, "HOME_TIMEOUT_S", 0.0)
    monkeypatch.setattr(control_indi, "MODEL_REPLY_TIMEOUT_S", 0.0)


def test_the_build_syncs_one_time_at_each_place():
    mount = _mount()
    _build(mount)
    assert mount.client.log == ["sync", "home", "start 6"] + ["goto", "sync"] * 6
    assert _messages(mount)[-1] == "Model ready"
    assert mount.state == PHASES.MOUNT_TRACKING


def test_the_build_sends_the_sky_position_without_an_offset():
    mount = _mount()
    mount._pointing_offset = (5.0, 5.0)
    sent = []
    mount.move_mount_to_target = lambda ra, dec: sent.append((ra, dec)) or True
    _build(mount)
    assert len(sent) == 6
    assert angular_distance(*sent[-1], mount.target_ra, mount.target_dec) < 1e-6
    assert mount._pointing_offset == (0.0, 0.0)


def test_the_firmware_sets_the_most_points():
    mount = _mount(OnStepClient(max_points=4))
    _build(mount)
    assert "start 4" in mount.client.log
    assert _messages(mount)[-1] == "Model ready"


def test_the_mount_stores_the_model_later():
    mount = _mount()
    _build(mount)
    mount.periodic_mount_task()
    assert "store" not in mount.client.log
    mount._model_store_at = time.monotonic() - 1.0
    mount.periodic_mount_task()
    mount.periodic_mount_task()
    assert mount.client.log.count("store") == 1


def test_a_missing_place_gets_a_second_sync_at_the_last_one():
    mount = _mount()
    # The first place has no solve, also not at its higher try.
    mount.clouds = lambda gotos: gotos in (1, 2)
    _build(mount)
    assert mount.client.log.count("sync") == 1 + 6
    assert mount.client.progress["6"] == "7"
    assert _messages(mount)[-1] == "Model ready"


def _only_the_first_place(mount) -> None:
    """Trees hide all places but the first one."""
    first = []

    def hidden(gotos):
        if gotos == 0:
            return False
        if not first:
            first.append(mount.target_ra)
        return mount.target_ra != pytest.approx(first[0], abs=1.0)

    mount.clouds = hidden


def test_too_few_places_give_the_mount_no_model():
    """One place is not enough. A repeat of it gives a wrong model, so the
    alignment of the mount stays open."""
    mount = _mount()
    _only_the_first_place(mount)
    _build(mount)
    assert _warnings(mount) == ["Model failed"]
    assert mount.mount_status(time.monotonic()).build.state == BUILD_FAILED
    assert mount.client.progress["6"] == "2"
    assert mount._model_store_at is None


def _off_with_an_open_alignment():
    """A stopped build, and then the setting Off with Mount sync On."""
    mount = _mount(choice=mount_settings.MODEL_OFF)
    mount.client.progress.update({"6": "3", "7": "6"})
    mount.client.stars = 6
    mount.periodic_mount_task()
    return mount


def test_an_open_alignment_gets_no_syncs():
    mount = _off_with_an_open_alignment()
    assert not mount.sync_enabled()
    mount.current_ra, mount.current_dec = 100.0, 30.0
    assert mount.align(102.0, 31.0)
    _run(mount._process_command({"type": "sync", "ra": 102.0, "dec": 31.0}))
    assert "sync" not in mount.client.log
    assert mount.client.progress["6"] == "3"
    # The goto uses the offset of the solve.
    assert mount.to_mount(110.0, 40.0) == pytest.approx((108.0, 39.0))


def test_the_syncs_come_back_when_the_alignment_ends():
    """A restart of the mount ends it. The offset goes back to zero, and the
    first solve syncs the mount."""
    mount = _off_with_an_open_alignment()
    mount.current_ra, mount.current_dec = 100.0, 30.0
    mount.align(102.0, 31.0)
    mount.client.progress.update({"6": "0", "7": "0"})
    mount._sync_after_init = None
    mount.periodic_mount_task()
    assert mount.sync_enabled()
    assert mount.to_mount(110.0, 40.0) == (110.0, 40.0)
    assert mount._sync_after_init is not None


@pytest.mark.parametrize(
    "current, total, is_open",
    [("0", "0", False), ("1", "6", True), ("6", "6", True), ("7", "6", False)]
    + [(":", "9", False), ("9", "9", True), ("Not Updated", "Not Updated", False)],
)
def test_when_an_alignment_is_open(current, total, is_open):
    client = OnStepClient()
    client.progress.update({"6": current, "7": total})
    adapter = mount_model.find_adapter(client, "Mount")
    assert adapter is not None
    assert adapter.is_open() is is_open


def test_no_solve_at_any_place():
    mount = _mount()
    mount.clouds = lambda gotos: gotos >= 1
    _build(mount)
    assert _warnings(mount) == ["Model failed"]
    # No sync without a solve, only the one before the home position.
    assert mount.client.log.count("sync") == 1
    assert mount.client.log.count("goto") <= 9


@pytest.mark.parametrize("fault", ["home", "refused"])
def test_a_fault_of_the_mount_ends_the_build(fault):
    client = OnStepClient()
    client.homes = fault != "home"
    client.refuse_at = 3 if fault == "refused" else 0
    mount = _mount(client)
    _build(mount)
    assert _warnings(mount) == ["Model failed"]
    assert mount.state == PHASES.MOUNT_TRACKING
    assert ("start 6" in client.log) is (fault == "refused")
    # One sync to go home, then the two good points and the refused one.
    assert client.log.count("sync") == (1 if fault == "home" else 4)


def test_a_driver_without_the_control_says_so():
    mount = _mount(Client(DRIVER))
    assert mount_model.find_adapter(mount.client, "Mount") is None
    _build(mount)
    assert _warnings(mount) == ["Mount has no model"]
    assert mount.client.sent == []


def test_after_the_build_a_goto_sends_no_sync():
    mount = _mount()
    _build(mount)
    assert not mount.sync_enabled()
    assert not mount.pointing_model_enabled()
    mount.client.log.clear()
    _run(mount._process_command({"type": "goto_target", "ra": 90.0, "dec": 40.0}))
    assert mount.client.log == ["goto"]


def test_ten_is_a_colon():
    client = OnStepClient()
    client.progress.update({"6": ":", "7": "9"})
    adapter = mount_model.find_adapter(client, "Mount")
    assert adapter is not None
    assert adapter.accepted(9) == 9
    assert adapter.accepted(6) is None


@pytest.mark.parametrize(
    "current, alt, az, state",
    [
        ("7", "Available once Aligned", "Available once Aligned", MODEL_UNKNOWN),
        ("7", "0.000000'' /0:00:00", "0.000000'' /0:00:00", MODEL_NONE),
        ("7", "-1800.000000'' /-0:30:00", "0.000000'' /0:00:00", MODEL_READY),
        ("3", "0.000000'' /0:00:00", "0.000000'' /0:00:00", MODEL_OPEN),
    ],
)
def test_the_driver_tells_the_state_of_the_model(current, alt, az, state):
    mount = _mount()
    mount.client.progress.update({"6": current, "7": "6"})
    mount.client.props["Align OnStep results"].elements.update({"0": alt, "1": az})
    info = mount._mount_model_info()
    assert info is not None and info.state == state
    if state == MODEL_READY:
        assert (info.tilt_alt_deg, info.tilt_az_deg) == (-0.5, 0.0)


def test_a_driver_without_the_control_has_no_model():
    mount = _mount()
    del mount.client.props["NewAlignStar"]
    info = mount._mount_model_info()
    assert info is not None and info.state == MODEL_UNSUPPORTED


def test_the_status_tells_why_the_build_failed():
    mount = _mount()
    _only_the_first_place(mount)
    _build(mount)
    assert mount.mount_status(time.monotonic()).build.reason == "Too few solves"
    mount = _mount()
    mount.client.homes = False
    _build(mount)
    assert mount.mount_status(time.monotonic()).build.reason == "Mount not at home"


def test_the_status_tells_when_the_mount_stored_the_model():
    mount = _mount()
    assert mount._mount_model_info().stored is None
    _build(mount)
    assert mount._mount_model_info().stored is False
    mount._model_store_at = 0.0
    mount.periodic_mount_task()
    assert mount._mount_model_info().stored is True
