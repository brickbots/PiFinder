"""Tests for the PiFinder INDI telescope device.

The messages from the client are the ones that SkySafari 7 sends: a GoTo is
ON_COORD_SET=TRACK and then EQUATORIAL_EOD_COORD, Stop is
TELESCOPE_ABORT_MOTION, and a direction button sends the full motion vector
with On and then Off.
"""

import datetime
import socket
import threading
import xml.etree.ElementTree as ET
from queue import Queue
from typing import Optional
from unittest.mock import MagicMock

import pytest

from PiFinder import calc_utils, indi_device
from PiFinder.indi_device import DEVICE, IndiDevice
from PiFinder.types.mount import MountStatus

NOW = 1_800_000_000.0
DT = datetime.datetime(2026, 12, 1, 22, 0, 0, tzinfo=datetime.timezone.utc)
SOLVE_RA_DEG = 83.8
SOLVE_DEC_DEG = -5.4


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> float:
        return self.now


def mount_status(
    phase: str,
    now: float = NOW,
    error: str = "",
    error_count: int = 0,
    ra_deg: Optional[float] = None,
    dec_deg: Optional[float] = None,
    parked: bool = False,
    tracking_off: bool = False,
) -> MountStatus:
    return MountStatus(
        phase=phase,
        text="",
        distance_deg=None,
        step_deg=0.1,
        model="Telescope Simulator",
        updated=now,
        error=error,
        error_count=error_count,
        parked=parked,
        tracking_off=tracking_off,
        ra_deg=ra_deg,
        dec_deg=dec_deg,
    )


class FakeConfig:
    def __init__(self) -> None:
        self.options: dict = {}

    def set_option(self, option, value) -> None:
        self.options[option] = value


def make_shared_state(phase="MOUNT_STOPPED", solved=True):
    shared_state = MagicMock()
    solution = MagicMock()
    solution.has_pointing.return_value = solved
    solution.pointing.aligned.estimate.RA = SOLVE_RA_DEG
    solution.pointing.aligned.estimate.Dec = SOLVE_DEC_DEG
    shared_state.solution.return_value = solution
    shared_state.datetime.return_value = DT
    shared_state.location.return_value = MagicMock(
        lat=50.85, lon=-4.35, altitude=60.0, lock=True
    )
    shared_state.mount_status.return_value = (
        None if phase is None else mount_status(phase)
    )
    return shared_state


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def device(clock):
    return IndiDevice(make_shared_state(), Queue(), Queue(), clock=clock)


def parse(messages: list[str]) -> list[ET.Element]:
    return [ET.fromstring(m) for m in messages]


def new_vector(kind: str, name: str, values: dict[str, str]) -> ET.Element:
    ones = "".join(
        f'<one{kind} name="{element}">{value}</one{kind}>'
        for element, value in values.items()
    )
    return ET.fromstring(
        f'<new{kind}Vector device="{DEVICE}" name="{name}">{ones}</new{kind}Vector>'
    )


def goto(device: IndiDevice, ra_hours: float, dec_deg: float) -> list[ET.Element]:
    device.handle(new_vector("Switch", "ON_COORD_SET", {"TRACK": "On"}))
    return parse(
        device.handle(
            new_vector(
                "Number",
                "EQUATORIAL_EOD_COORD",
                {"RA": str(ra_hours), "DEC": str(dec_deg)},
            )
        )
    )


def drain(queue: Queue) -> list:
    items = []
    while not queue.empty():
        items.append(queue.get_nowait())
    return items


def values(elem: ET.Element) -> dict[str, str]:
    return {child.get("name", ""): (child.text or "").strip() for child in elem}


@pytest.mark.unit
def test_get_properties_defines_a_telescope(device):
    defs = parse(device.handle(ET.fromstring('<getProperties version="1.7"/>')))
    names = {d.get("name") for d in defs}
    assert {
        "CONNECTION",
        "DRIVER_INFO",
        "EQUATORIAL_EOD_COORD",
        "ON_COORD_SET",
        "TELESCOPE_ABORT_MOTION",
        "TELESCOPE_MOTION_NS",
        "TELESCOPE_MOTION_WE",
        "TELESCOPE_SLEW_RATE",
        "TELESCOPE_TRACK_STATE",
    } <= names
    assert all(d.get("device") == DEVICE for d in defs)
    info = next(d for d in defs if d.get("name") == "DRIVER_INFO")
    assert int(values(info)["DRIVER_INTERFACE"]) & 1


@pytest.mark.unit
def test_get_properties_for_one_property_or_another_device(device):
    one = device.handle(
        ET.fromstring(f'<getProperties device="{DEVICE}" name="ON_COORD_SET"/>')
    )
    assert [e.get("name") for e in parse(one)] == ["ON_COORD_SET"]
    assert device.handle(ET.fromstring('<getProperties device="Other"/>')) == []


@pytest.mark.unit
def test_position_is_the_solve_in_jnow(device):
    position = parse(device.updates())[0]
    assert position.get("name") == "EQUATORIAL_EOD_COORD"
    assert position.get("state") == "Ok"
    ra_deg, dec_deg = calc_utils.j2000_to_jnow(SOLVE_RA_DEG, SOLVE_DEC_DEG, DT)
    got = values(position)
    assert float(got["RA"]) == pytest.approx(ra_deg / 15.0, abs=1e-6)
    assert float(got["DEC"]) == pytest.approx(dec_deg, abs=1e-6)


@pytest.mark.unit
def test_unchanged_position_goes_out_once_per_heartbeat(device, clock):
    assert device.updates()
    clock.now += indi_device.UPDATE_PERIOD_S
    assert device.updates() == []
    clock.now += indi_device.POSITION_HEARTBEAT_S
    assert [e.get("name") for e in parse(device.updates())] == ["EQUATORIAL_EOD_COORD"]
    # A new position goes out at once.
    device.shared_state.solution().pointing.aligned.estimate.RA = 84.0
    clock.now += indi_device.UPDATE_PERIOD_S
    assert [e.get("name") for e in parse(device.updates())] == ["EQUATORIAL_EOD_COORD"]


@pytest.mark.unit
def test_position_is_idle_without_a_solve(clock):
    shared_state = make_shared_state(solved=False)
    device = IndiDevice(shared_state, Queue(), Queue(), clock=clock)
    assert parse(device.updates())[0].get("state") == "Idle"


def shown(device: IndiDevice) -> tuple[float, float]:
    vector = device.vectors["EQUATORIAL_EOD_COORD"]
    device.updates()
    return float(vector.values["RA"]) * 15.0, float(vector.values["DEC"])


@pytest.mark.unit
def test_position_follows_the_mount_while_it_moves(device, clock):
    # The mount reports 0.5 deg east and 0.2 deg north of the solve.
    solve = calc_utils.j2000_to_jnow(SOLVE_RA_DEG, SOLVE_DEC_DEG, DT)
    state = device.shared_state
    state.solution().last_solve_success = NOW - 1.0
    state.mount_status.return_value = mount_status(
        "MOUNT_TRACKING", ra_deg=solve[0] + 0.5, dec_deg=solve[1] + 0.2
    )
    assert shown(device) == pytest.approx(solve, abs=1e-6)
    # A slew: no solve, the mount moves 10 deg. The position is the mount
    # position with the offset of the last solve.
    state.mount_status.return_value = mount_status(
        "MOUNT_TARGET_ACQUISITION_MOVE", ra_deg=solve[0] + 10.5, dec_deg=solve[1] + 3.2
    )
    clock.now += indi_device.UPDATE_PERIOD_S
    assert shown(device) == pytest.approx((solve[0] + 10.0, solve[1] + 3.0), abs=1e-6)
    # The mount stops at the target: still the mount, until a new solve.
    state.mount_status.return_value = mount_status(
        "MOUNT_TRACKING", ra_deg=solve[0] + 10.5, dec_deg=solve[1] + 3.2
    )
    assert shown(device) == pytest.approx((solve[0] + 10.0, solve[1] + 3.0), abs=1e-6)
    # A new solve while the mount stands still: the solve again.
    state.solution().pointing.aligned.estimate.RA = SOLVE_RA_DEG + 10.0
    state.solution().pointing.aligned.estimate.Dec = SOLVE_DEC_DEG + 3.0
    state.solution().last_solve_success = NOW + 5.0
    new_solve = calc_utils.j2000_to_jnow(SOLVE_RA_DEG + 10.0, SOLVE_DEC_DEG + 3.0, DT)
    assert shown(device) == pytest.approx(new_solve, abs=1e-6)


@pytest.mark.unit
def test_solve_during_a_slew_does_not_set_the_offset(device):
    solve = calc_utils.j2000_to_jnow(SOLVE_RA_DEG, SOLVE_DEC_DEG, DT)
    state = device.shared_state
    state.mount_status.return_value = mount_status(
        "MOUNT_TARGET_ACQUISITION_MOVE", ra_deg=solve[0] + 5.0, dec_deg=solve[1]
    )
    # No offset yet: the solve.
    assert shown(device) == pytest.approx(solve, abs=1e-6)


@pytest.mark.unit
def test_position_is_the_mount_without_a_solve(clock):
    shared_state = make_shared_state(solved=False)
    shared_state.mount_status.return_value = mount_status(
        "MOUNT_TRACKING", ra_deg=120.0, dec_deg=30.0
    )
    device = IndiDevice(shared_state, Queue(), Queue(), clock=clock)
    position = parse(device.updates())[0]
    assert position.get("state") == "Ok"
    assert shown(device) == pytest.approx((120.0, 30.0), abs=1e-6)


@pytest.mark.unit
def test_goto_with_mount_goes_to_mount_control(device, clock):
    answer = goto(device, 5.5, 22.0)
    assert answer[0].get("state") == "Busy"
    commands = drain(device.mount_queue)
    assert commands == [{"type": "goto_target", "ra": 82.5, "dec": 22.0}]
    # The PiFinder shows the target too, in J2000.
    ra_j2000, dec_j2000 = calc_utils.jnow_to_j2000(82.5, 22.0, DT)
    assert drain(device.ui_queue) == [
        ("push_target", pytest.approx(ra_j2000), pytest.approx(dec_j2000))
    ]

    # Busy while the mount moves, Ok when the mount process is done.
    shared_state = device.shared_state
    clock.now += 10
    shared_state.mount_status.return_value = mount_status(
        "MOUNT_TARGET_ACQUISITION_REFINE", clock.now
    )
    assert parse(device.updates())[0].get("state") == "Busy"
    clock.now += 10
    shared_state.mount_status.return_value = mount_status(
        "MOUNT_DRIFT_COMPENSATION", clock.now
    )
    assert parse(device.updates())[0].get("state") == "Ok"


@pytest.mark.unit
def test_goto_that_fails_shows_alert(device, clock):
    goto(device, 5.5, 22.0)
    clock.now += 10
    device.shared_state.mount_status.return_value = mount_status(
        "MOUNT_STOPPED", clock.now, error="Goto failed!", error_count=1
    )
    assert parse(device.updates())[0].get("state") == "Alert"


@pytest.mark.unit
def test_an_old_fault_does_not_fail_a_new_goto(device, clock):
    """A fault stays in the status until the next good connect. A goto
    after it that ends well is Ok."""
    device.shared_state.mount_status.return_value = mount_status(
        "MOUNT_TRACKING", clock.now, error="Cannot sync mount!", error_count=3
    )
    goto(device, 5.5, 22.0)
    clock.now += 10
    device.shared_state.mount_status.return_value = mount_status(
        "MOUNT_DRIFT_COMPENSATION",
        clock.now,
        error="Cannot sync mount!",
        error_count=3,
    )
    assert parse(device.updates())[0].get("state") == "Ok"
    # The same fault again during the next goto: Alert.
    goto(device, 5.5, 22.0)
    clock.now += 10
    device.shared_state.mount_status.return_value = mount_status(
        "MOUNT_STOPPED", clock.now, error="Cannot sync mount!", error_count=4
    )
    assert parse(device.updates())[0].get("state") == "Alert"


@pytest.mark.unit
def test_goto_of_a_parked_mount_is_refused(device):
    device.shared_state.mount_status.return_value = mount_status(
        "MOUNT_STOPPED", parked=True
    )
    answer = goto(device, 5.5, 22.0)
    assert answer[0].get("state") == "Alert"
    assert answer[0].get("message") == "Mount parked"
    # Mount control refuses it too, and shows why on the PiFinder.
    assert drain(device.mount_queue) == [
        {"type": "goto_target", "ra": 82.5, "dec": 22.0}
    ]


@pytest.mark.unit
def test_goto_without_mount_pushes_the_target(clock):
    device = IndiDevice(make_shared_state(phase=None), Queue(), Queue(), clock=clock)
    answer = goto(device, 5.5, 22.0)
    assert answer[0].get("state") == "Ok"
    assert drain(device.mount_queue) == []
    ra_j2000, dec_j2000 = calc_utils.jnow_to_j2000(82.5, 22.0, DT)
    assert drain(device.ui_queue) == [
        ("push_target", pytest.approx(ra_j2000), pytest.approx(dec_j2000))
    ]


@pytest.mark.unit
def test_goto_with_mount_and_no_time_still_moves_the_mount(device):
    device.shared_state.datetime.return_value = None
    answer = goto(device, 5.5, 22.0)
    assert answer[0].get("state") == "Busy"
    assert drain(device.mount_queue) == [
        {"type": "goto_target", "ra": 82.5, "dec": 22.0}
    ]
    assert drain(device.ui_queue) == []


def align(device: IndiDevice, ra_hours: float, dec_deg: float) -> ET.Element:
    """SkySafari Align: ON_COORD_SET=SYNC, then the object."""
    device.handle(new_vector("Switch", "ON_COORD_SET", {"SYNC": "On"}))
    return parse(
        device.handle(
            new_vector(
                "Number",
                "EQUATORIAL_EOD_COORD",
                {"RA": str(ra_hours), "DEC": str(dec_deg)},
            )
        )
    )[0]


@pytest.mark.unit
def test_align_near_the_camera_center_aligns_the_pifinder(device):
    device.shared_state.solution().pointing.camera.estimate.RA = SOLVE_RA_DEG
    device.shared_state.solution().pointing.camera.estimate.Dec = SOLVE_DEC_DEG
    # An object 1 degree from the camera center, in JNow as SkySafari sends it.
    ra_jnow, dec_jnow = calc_utils.j2000_to_jnow(SOLVE_RA_DEG + 1.0, SOLVE_DEC_DEG, DT)
    answer = align(device, ra_jnow / 15.0, dec_jnow)
    assert answer.get("state") == "Ok"
    (command,) = drain(device.ui_queue)
    assert command[0] == "align_on_radec"
    assert command[1:] == pytest.approx((SOLVE_RA_DEG + 1.0, SOLVE_DEC_DEG), abs=1e-6)
    # The mount is not synced.
    assert drain(device.mount_queue) == []


@pytest.mark.unit
def test_align_far_from_the_camera_center_is_refused(device):
    device.shared_state.solution().pointing.camera.estimate.RA = SOLVE_RA_DEG
    device.shared_state.solution().pointing.camera.estimate.Dec = SOLVE_DEC_DEG
    answer = align(device, 3.127, 0.99)
    assert answer.get("state") == "Alert"
    assert "from the PiFinder camera center" in answer.get("message", "")
    assert drain(device.ui_queue) == []
    assert drain(device.mount_queue) == []


@pytest.mark.unit
def test_align_without_a_solve_is_refused(clock):
    device = IndiDevice(make_shared_state(solved=False), Queue(), Queue(), clock=clock)
    answer = align(device, 5.5, 22.0)
    assert answer.get("state") == "Alert"
    assert drain(device.ui_queue) == []


@pytest.mark.unit
def test_abort_stops_the_mount(device):
    answer = parse(
        device.handle(new_vector("Switch", "TELESCOPE_ABORT_MOTION", {"ABORT": "On"}))
    )
    assert answer[0].get("state") == "Ok"
    assert values(answer[0])["ABORT"] == "Off"
    assert drain(device.mount_queue) == [{"type": "stop_movement"}]


@pytest.mark.unit
def test_direction_button_starts_and_stops_a_move(device):
    device.handle(
        new_vector(
            "Switch",
            "TELESCOPE_MOTION_NS",
            {"MOTION_NORTH": "On", "MOTION_SOUTH": "Off"},
        )
    )
    device.handle(
        new_vector(
            "Switch", "TELESCOPE_MOTION_WE", {"MOTION_WEST": "On", "MOTION_EAST": "Off"}
        )
    )
    device.handle(
        new_vector(
            "Switch",
            "TELESCOPE_MOTION_NS",
            {"MOTION_NORTH": "Off", "MOTION_SOUTH": "Off"},
        )
    )
    device.handle(
        new_vector(
            "Switch",
            "TELESCOPE_MOTION_WE",
            {"MOTION_WEST": "Off", "MOTION_EAST": "Off"},
        )
    )
    # The default Slew Rate is Find, the third of four.
    find = 2 / 3
    assert drain(device.mount_queue) == [
        {"type": "motion_start", "north": 1.0, "east": 0.0, "rate": find},
        {"type": "motion_start", "north": 1.0, "east": -1.0, "rate": find},
        {"type": "motion_start", "north": 0.0, "east": -1.0, "rate": find},
        {"type": "motion_stop"},
    ]


@pytest.mark.unit
@pytest.mark.parametrize("element, rate", [("1x", 0.0), ("2x", 1 / 3), ("4x", 1.0)])
def test_direction_button_sends_the_slew_rate(device, element, rate):
    device.handle(
        new_vector(
            "Switch",
            "TELESCOPE_SLEW_RATE",
            {e: "On" if e == element else "Off" for e in ("1x", "2x", "3x", "4x")},
        )
    )
    device.handle(new_vector("Switch", "TELESCOPE_MOTION_NS", {"MOTION_NORTH": "On"}))
    assert drain(device.mount_queue) == [
        {"type": "motion_start", "north": 1.0, "east": 0.0, "rate": rate}
    ]


@pytest.mark.unit
def test_direction_button_without_mount_is_refused(clock):
    device = IndiDevice(make_shared_state(phase=None), Queue(), Queue(), clock=clock)
    answer = parse(
        device.handle(
            new_vector("Switch", "TELESCOPE_MOTION_NS", {"MOTION_NORTH": "On"})
        )
    )
    assert answer[0].get("state") == "Alert"
    assert values(answer[0])["MOTION_NORTH"] == "Off"
    assert drain(device.mount_queue) == []


@pytest.mark.unit
def test_direction_button_of_a_parked_mount_is_refused(device):
    device.shared_state.mount_status.return_value = mount_status(
        "MOUNT_STOPPED", parked=True
    )
    answer = parse(
        device.handle(
            new_vector("Switch", "TELESCOPE_MOTION_NS", {"MOTION_NORTH": "On"})
        )
    )
    assert answer[0].get("state") == "Alert"
    assert answer[0].get("message") == "Mount parked"
    assert values(answer[0])["MOTION_NORTH"] == "Off"


@pytest.mark.unit
def test_client_location_is_answered_with_pifinder_location(device):
    answer = parse(
        device.handle(
            new_vector(
                "Number",
                "GEOGRAPHIC_COORD",
                {"LAT": "10", "LONG": "20", "ELEV": "30"},
            )
        )
    )
    got = values(answer[0])
    assert float(got["LAT"]) == pytest.approx(50.85)
    assert float(got["LONG"]) == pytest.approx(355.65)


@pytest.mark.unit
def test_tracking_state_follows_the_mount(device, clock):
    tracking = [
        e for e in parse(device.updates()) if e.get("name") == "TELESCOPE_TRACK_STATE"
    ]
    assert values(tracking[0])["TRACK_ON"] == "On"
    device.shared_state.mount_status.return_value = None
    tracking = [
        e for e in parse(device.updates()) if e.get("name") == "TELESCOPE_TRACK_STATE"
    ]
    assert values(tracking[0])["TRACK_ON"] == "Off"


@pytest.mark.unit
@pytest.mark.parametrize(
    "status, on",
    [
        (mount_status("MOUNT_TRACKING"), "On"),
        (mount_status("MOUNT_TRACKING", tracking_off=True), "Off"),
        (mount_status("MOUNT_STOPPED", parked=True), "Off"),
        (mount_status("MOUNT_INIT_TELESCOPE"), "Off"),
    ],
)
def test_tracking_state_follows_the_setting_and_the_park(device, status, on):
    device.shared_state.mount_status.return_value = status
    tracking = [
        e for e in parse(device.updates()) if e.get("name") == "TELESCOPE_TRACK_STATE"
    ]
    assert values(tracking[0])["TRACK_ON"] == on


def set_tracking(device: IndiDevice, on: bool) -> ET.Element:
    elements = {"TRACK_ON": "On", "TRACK_OFF": "Off"}
    if not on:
        elements = {"TRACK_ON": "Off", "TRACK_OFF": "On"}
    return parse(
        device.handle(new_vector("Switch", "TELESCOPE_TRACK_STATE", elements))
    )[0]


@pytest.mark.unit
def test_client_tracking_sets_the_tracking_setting(clock):
    cfg = FakeConfig()
    device = IndiDevice(
        make_shared_state(), Queue(), Queue(), clock=clock, load_config=lambda: cfg
    )
    answer = set_tracking(device, False)
    assert values(answer)["TRACK_ON"] == "Off"
    assert cfg.options == {"mount_control_tracking": False}
    assert drain(device.ui_queue) == ["reload_config"]
    assert drain(device.mount_queue) == []

    def shown() -> str:
        device.updates()
        return (
            "On"
            if device.vectors["TELESCOPE_TRACK_STATE"].values["TRACK_ON"]
            else "Off"
        )

    # The client sees Off until the mount status shows it, at most
    # TRACKING_APPLY_S.
    assert shown() == "Off"
    clock.now += indi_device.TRACKING_APPLY_S + 1
    device.shared_state.mount_status.return_value = mount_status(
        "MOUNT_TRACKING", clock.now, tracking_off=True
    )
    assert shown() == "Off"
    # A mount without a tracking switch keeps its own tracking.
    device.shared_state.mount_status.return_value = mount_status(
        "MOUNT_TRACKING", clock.now
    )
    assert shown() == "On"
    set_tracking(device, False)
    assert shown() == "Off"
    clock.now += indi_device.TRACKING_APPLY_S + 1
    device.shared_state.mount_status.return_value = mount_status(
        "MOUNT_TRACKING", clock.now
    )
    assert shown() == "On"


@pytest.mark.unit
def test_client_tracking_of_a_parked_mount_applies_at_unpark(clock):
    cfg = FakeConfig()
    shared_state = make_shared_state()
    shared_state.mount_status.return_value = mount_status("MOUNT_STOPPED", parked=True)
    device = IndiDevice(
        shared_state, Queue(), Queue(), clock=clock, load_config=lambda: cfg
    )
    answer = set_tracking(device, True)
    assert values(answer)["TRACK_ON"] == "Off"
    assert "parked" in answer.get("message", "")
    assert cfg.options == {"mount_control_tracking": True}
    assert drain(device.ui_queue) == ["reload_config"]


@pytest.mark.unit
def test_client_tracking_without_mount_is_refused(clock):
    cfg = FakeConfig()
    device = IndiDevice(
        make_shared_state(phase=None),
        Queue(),
        Queue(),
        clock=clock,
        load_config=lambda: cfg,
    )
    answer = set_tracking(device, True)
    assert answer.get("state") == "Alert"
    assert values(answer)["TRACK_ON"] == "Off"
    assert cfg.options == {}
    assert drain(device.ui_queue) == []


@pytest.mark.unit
def test_serve_connection_answers_over_a_socket(device):
    ours, theirs = socket.socketpair()
    server = threading.Thread(
        target=indi_device.serve_connection, args=(ours, device), daemon=True
    )
    server.start()
    theirs.sendall(b'<getProperties version="1.7"/>')
    theirs.settimeout(5)
    received = b""
    while received.count(b"</defTextVector>") < 2 * 2:
        received += theirs.recv(65536)
    theirs.close()
    server.join(timeout=5)
    ours.close()
    assert b'name="EQUATORIAL_EOD_COORD"' in received
    assert not server.is_alive()
