"""Tests for the PiFinder INDI telescope device.

The messages from the client are the ones that SkySafari 7 sends: a GoTo is
ON_COORD_SET=TRACK and then EQUATORIAL_EOD_COORD, Stop is
TELESCOPE_ABORT_MOTION, and a direction button sends the full motion vector
with On and then Off.
"""

import logging
import datetime
import socket
import threading
import xml.etree.ElementTree as ET
from queue import Queue
from typing import Optional
from unittest.mock import MagicMock

import pytest

from PiFinder import calc_utils

from PiFinder.telescope_server import indi_device
from PiFinder.telescope_server.indi_device import DEVICE, IndiDevice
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
    track_rate: str = "sidereal",
    target_ra_deg: Optional[float] = None,
    target_dec_deg: Optional[float] = None,
    mount_type: str = "",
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
        track_rate=track_rate,
        ra_deg=ra_deg,
        dec_deg=dec_deg,
        target_ra_deg=target_ra_deg,
        target_dec_deg=target_dec_deg,
        mount_type=mount_type,
    )


class FakeConfig:
    def __init__(self) -> None:
        self.options: dict = {}

    def set_option(self, option, value) -> None:
        self.options[option] = value

    def get_option(self, option, default=None):
        return self.options.get(option, default)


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
    return IndiDevice(
        make_shared_state(), Queue(), Queue(), clock=clock, load_config=FakeConfig
    )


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
        "TELESCOPE_TRACK_MODE",
        "TELESCOPE_PARK",
        "TARGET_EOD_COORD",
    } <= names
    assert all(d.get("device") == DEVICE for d in defs)
    info = next(d for d in defs if d.get("name") == "DRIVER_INFO")
    assert int(values(info)["DRIVER_INTERFACE"]) & 1
    perms = {d.get("name"): d.get("perm") for d in defs}
    assert perms["TELESCOPE_PARK"] == "rw"
    assert perms["TELESCOPE_TRACK_MODE"] == "rw"
    assert perms["TARGET_EOD_COORD"] == "ro"
    # The mount type of this status is not known.
    assert "TELESCOPE_MOUNT_TYPE" not in names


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
def test_an_update_reads_the_mount_status_one_time(device):
    device.updates()
    assert device.shared_state.mount_status.call_count == 1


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
    assert commands == [
        {
            "type": "goto_target",
            "ra": 82.5,
            "dec": 22.0,
            "track_rate": "sidereal",
        }
    ]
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
@pytest.mark.parametrize(
    "ra_hours, dec_deg",
    [(24.5, 0.0), (-0.1, 0.0), (5.5, 90.5), (5.5, -91.0)],
)
def test_goto_out_of_range_is_refused(device, ra_hours, dec_deg):
    answer = goto(device, ra_hours, dec_deg)
    assert answer[0].get("state") == "Alert"
    assert answer[0].get("message") == "RA or DEC is out of range"
    assert drain(device.mount_queue) == []
    assert drain(device.ui_queue) == []


@pytest.mark.unit
@pytest.mark.parametrize("ra_hours, dec_deg", [("nan", 0.0), (5.5, "inf")])
def test_goto_to_a_value_that_is_not_a_number_is_refused(device, ra_hours, dec_deg):
    answer = goto(device, ra_hours, dec_deg)
    assert answer[0].get("message", "").startswith("Bad number")
    assert drain(device.mount_queue) == []
    assert drain(device.ui_queue) == []


@pytest.mark.unit
@pytest.mark.parametrize("ra_hours, dec_deg", [(0.0, -90.0), (24.0, 90.0)])
def test_goto_at_the_range_limits_runs(device, ra_hours, dec_deg):
    assert goto(device, ra_hours, dec_deg)[0].get("state") == "Busy"
    assert [c["type"] for c in drain(device.mount_queue)] == ["goto_target"]


@pytest.mark.unit
@pytest.mark.parametrize("phase", ["MOUNT_RA_ROTATION", "MOUNT_TARGET_FOLLOW"])
def test_position_is_busy_while_the_mount_turns_or_follows(device, clock, phase):
    goto(device, 5.5, 22.0)
    clock.now += 10
    device.shared_state.mount_status.return_value = mount_status(phase, clock.now)
    assert parse(device.updates())[0].get("state") == "Busy"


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
        {
            "type": "goto_target",
            "ra": 82.5,
            "dec": 22.0,
            "track_rate": "sidereal",
        }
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
        {
            "type": "goto_target",
            "ra": 82.5,
            "dec": 22.0,
            "track_rate": "sidereal",
        }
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
def test_abort_off_does_not_stop_the_mount(device):
    answer = parse(
        device.handle(new_vector("Switch", "TELESCOPE_ABORT_MOTION", {"ABORT": "Off"}))
    )
    assert answer[0].get("state") == "Ok"
    assert drain(device.mount_queue) == []


@pytest.mark.unit
def test_abort_turns_the_direction_switches_off(device):
    """After an abort during a move north, the east button moves only
    east, and its release stops the mount."""
    device.handle(new_vector("Switch", "TELESCOPE_MOTION_NS", {"MOTION_NORTH": "On"}))
    answer = parse(
        device.handle(new_vector("Switch", "TELESCOPE_ABORT_MOTION", {"ABORT": "On"}))
    )
    assert [a.get("name") for a in answer] == [
        "TELESCOPE_ABORT_MOTION",
        "TELESCOPE_MOTION_NS",
    ]
    assert answer[1].get("state") == "Ok"
    assert values(answer[1]) == {"MOTION_NORTH": "Off", "MOTION_SOUTH": "Off"}
    drain(device.mount_queue)
    device.handle(new_vector("Switch", "TELESCOPE_MOTION_WE", {"MOTION_EAST": "On"}))
    device.handle(new_vector("Switch", "TELESCOPE_MOTION_WE", {"MOTION_EAST": "Off"}))
    find = 2 / 3
    assert drain(device.mount_queue) == [
        {"type": "motion_start", "north": 0.0, "east": 1.0, "rate": find},
        {"type": "motion_stop"},
    ]


@pytest.mark.unit
def test_one_direction_switch_on_turns_the_opposite_one_off(device):
    """A client that sends only the switch that changes: south after
    north moves south."""
    device.handle(new_vector("Switch", "TELESCOPE_MOTION_NS", {"MOTION_NORTH": "On"}))
    answer = parse(
        device.handle(
            new_vector("Switch", "TELESCOPE_MOTION_NS", {"MOTION_SOUTH": "On"})
        )
    )
    assert values(answer[0]) == {"MOTION_NORTH": "Off", "MOTION_SOUTH": "On"}
    find = 2 / 3
    assert drain(device.mount_queue) == [
        {"type": "motion_start", "north": 1.0, "east": 0.0, "rate": find},
        {"type": "motion_start", "north": -1.0, "east": 0.0, "rate": find},
    ]


@pytest.mark.unit
def test_a_one_of_many_vector_keeps_one_switch_on(device):
    before = dict(device.vectors["TELESCOPE_SLEW_RATE"].values)
    assert list(before.values()).count(True) == 1
    on = next(element for element, value in before.items() if value)
    answer = parse(
        device.handle(new_vector("Switch", "TELESCOPE_SLEW_RATE", {on: "Off"}))
    )
    assert values(answer[0])[on] == "On"
    assert device.vectors["TELESCOPE_SLEW_RATE"].values == before


@pytest.mark.unit
def test_a_closed_connection_stops_a_direction_move(device):
    """The relay connection ends while a client holds a direction button:
    the mount stops, and the next connection sees the switches off."""
    ours, theirs = socket.socketpair()
    server = threading.Thread(
        target=indi_device.serve_connection, args=(ours, device), daemon=True
    )
    server.start()
    theirs.sendall(
        ET.tostring(new_vector("Switch", "TELESCOPE_MOTION_NS", {"MOTION_NORTH": "On"}))
    )
    theirs.settimeout(5)
    received = b""
    while b"setSwitchVector" not in received:
        received += theirs.recv(65536)
    theirs.close()
    server.join(timeout=5)
    ours.close()
    assert not server.is_alive()
    assert [c["type"] for c in drain(device.mount_queue)] == [
        "motion_start",
        "motion_stop",
    ]
    motion = device.vectors["TELESCOPE_MOTION_NS"]
    assert motion.state == "Ok"
    assert not any(motion.values.values())


@pytest.mark.unit
def test_a_closed_connection_without_a_move_sends_no_stop(device):
    device.connection_closed()
    assert drain(device.mount_queue) == []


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
def test_client_location_is_answered_with_pifinder_location(device, caplog):
    caplog.set_level(logging.INFO)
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
    assert "GEOGRAPHIC_COORD" in caplog.text
    assert "LAT" not in caplog.text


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


def named(messages: list[str], name: str) -> list[ET.Element]:
    return [e for e in parse(messages) if e.get("name") == name]


def set_park(device: IndiDevice, park: bool) -> ET.Element:
    elements = {"PARK": "On", "UNPARK": "Off"}
    if not park:
        elements = {"PARK": "Off", "UNPARK": "On"}
    return parse(device.handle(new_vector("Switch", "TELESCOPE_PARK", elements)))[0]


@pytest.mark.unit
@pytest.mark.parametrize(
    "status, park, unpark, state",
    [
        (mount_status("MOUNT_TRACKING"), "Off", "On", "Ok"),
        (mount_status("MOUNT_STOPPED", parked=True), "On", "Off", "Ok"),
        (mount_status("MOUNT_INIT_TELESCOPE"), "Off", "Off", "Idle"),
        (None, "Off", "Off", "Idle"),
    ],
)
def test_park_shows_the_park_state_of_the_mount(device, status, park, unpark, state):
    device.shared_state.mount_status.return_value = status
    (vector,) = named(device.updates(), "TELESCOPE_PARK")
    assert values(vector) == {"PARK": park, "UNPARK": unpark}
    assert vector.get("state") == state


@pytest.mark.unit
def test_client_park_parks_the_mount(device, clock):
    device.updates()
    answer = set_park(device, True)
    assert answer.get("state") == "Busy"
    assert values(answer) == {"PARK": "On", "UNPARK": "Off"}
    # No confirmation: the command goes to mount control at once.
    assert drain(device.mount_queue) == [{"type": "park"}]
    # Busy until the mount status shows the park, and no repeat meanwhile.
    clock.now += 1
    assert named(device.updates(), "TELESCOPE_PARK") == []
    device.shared_state.mount_status.return_value = mount_status(
        "MOUNT_STOPPED", clock.now, parked=True
    )
    (vector,) = named(device.updates(), "TELESCOPE_PARK")
    assert vector.get("state") == "Ok"
    assert values(vector)["PARK"] == "On"
    assert named(device.updates(), "TELESCOPE_PARK") == []
    # Unpark.
    answer = set_park(device, False)
    assert answer.get("state") == "Busy"
    assert drain(device.mount_queue) == [{"type": "unpark"}]
    device.shared_state.mount_status.return_value = mount_status(
        "MOUNT_TRACKING", clock.now
    )
    (vector,) = named(device.updates(), "TELESCOPE_PARK")
    assert vector.get("state") == "Ok"
    assert values(vector) == {"PARK": "Off", "UNPARK": "On"}


@pytest.mark.unit
def test_client_park_of_a_parked_mount_sends_nothing(device):
    device.shared_state.mount_status.return_value = mount_status(
        "MOUNT_STOPPED", parked=True
    )
    answer = set_park(device, True)
    assert answer.get("state") == "Ok"
    assert drain(device.mount_queue) == []


@pytest.mark.unit
def test_client_park_without_mount_is_refused(clock):
    device = IndiDevice(make_shared_state(phase=None), Queue(), Queue(), clock=clock)
    answer = set_park(device, True)
    assert answer.get("state") == "Alert"
    assert answer.get("message") == "No mount"
    assert values(answer) == {"PARK": "Off", "UNPARK": "Off"}
    assert drain(device.mount_queue) == []
    # The Alert stays until the park state changes.
    assert named(device.updates(), "TELESCOPE_PARK") == []


@pytest.mark.unit
def test_client_park_that_fails_shows_alert(device, clock):
    """A new fault (Cannot park, Mount has no park) ends the Busy with an
    Alert and the fault as message. An older fault does not count."""
    device.shared_state.mount_status.return_value = mount_status(
        "MOUNT_TRACKING", clock.now, error="Mount not found", error_count=2
    )
    device.updates()
    set_park(device, True)
    clock.now += 1
    assert named(device.updates(), "TELESCOPE_PARK") == []
    device.shared_state.mount_status.return_value = mount_status(
        "MOUNT_TRACKING", clock.now, error="Cannot park", error_count=3
    )
    (vector,) = named(device.updates(), "TELESCOPE_PARK")
    assert vector.get("state") == "Alert"
    assert vector.get("message") == "Cannot park"
    assert values(vector) == {"PARK": "Off", "UNPARK": "On"}
    assert named(device.updates(), "TELESCOPE_PARK") == []


@pytest.mark.unit
def test_client_park_times_out_with_alert(device, clock):
    set_park(device, True)
    clock.now += indi_device.PARK_TIMEOUT_S - 1
    device.shared_state.mount_status.return_value = mount_status(
        "MOUNT_TRACKING", clock.now
    )
    assert device.vectors["TELESCOPE_PARK"].state == "Busy"
    device.updates()
    clock.now += 2
    device.shared_state.mount_status.return_value = mount_status(
        "MOUNT_TRACKING", clock.now
    )
    (vector,) = named(device.updates(), "TELESCOPE_PARK")
    assert vector.get("state") == "Alert"
    assert vector.get("message") == "Mount did not park"


def set_track_mode(device: IndiDevice, element: str) -> ET.Element:
    modes = ("TRACK_SIDEREAL", "TRACK_LUNAR", "TRACK_SOLAR")
    return parse(
        device.handle(
            new_vector(
                "Switch",
                "TELESCOPE_TRACK_MODE",
                {mode: "On" if mode == element else "Off" for mode in modes},
            )
        )
    )[0]


def on_elements(elem: ET.Element) -> list[str]:
    return [name for name, on in values(elem).items() if on == "On"]


@pytest.mark.unit
@pytest.mark.parametrize(
    "rate, element",
    [
        ("sidereal", "TRACK_SIDEREAL"),
        ("lunar", "TRACK_LUNAR"),
        ("solar", "TRACK_SOLAR"),
    ],
)
def test_track_mode_is_the_rate_of_the_mount(device, rate, element):
    device.shared_state.mount_status.return_value = mount_status(
        "MOUNT_TRACKING", track_rate=rate
    )
    (vector,) = named(device.updates(), "TELESCOPE_TRACK_MODE")
    assert on_elements(vector) == [element]
    assert vector.get("state") == "Ok"
    assert named(device.updates(), "TELESCOPE_TRACK_MODE") == []


@pytest.mark.unit
def test_track_mode_with_tracking_off_is_the_stored_rate(device):
    """The rate that tracking on uses. The state stays Ok: the Tracking
    switch shows Off."""
    device.shared_state.mount_status.return_value = mount_status(
        "MOUNT_TRACKING", tracking_off=True, track_rate="lunar"
    )
    out = device.updates()
    (vector,) = named(out, "TELESCOPE_TRACK_MODE")
    assert on_elements(vector) == ["TRACK_LUNAR"]
    assert vector.get("state") == "Ok"
    (tracking,) = named(out, "TELESCOPE_TRACK_STATE")
    assert values(tracking)["TRACK_ON"] == "Off"


@pytest.mark.unit
def test_track_mode_keeps_its_value_without_mount(device):
    device.shared_state.mount_status.return_value = mount_status(
        "MOUNT_TRACKING", track_rate="solar"
    )
    device.updates()
    device.shared_state.mount_status.return_value = None
    (vector,) = named(device.updates(), "TELESCOPE_TRACK_MODE")
    assert on_elements(vector) == ["TRACK_SOLAR"]
    assert vector.get("state") == "Idle"


@pytest.mark.unit
def test_client_track_mode_sets_the_track_rate_setting(clock):
    cfg = FakeConfig()
    cfg.options["mount_control_track_rate"] = "auto"
    device = IndiDevice(
        make_shared_state(), Queue(), Queue(), clock=clock, load_config=lambda: cfg
    )
    device.updates()
    answer = set_track_mode(device, "TRACK_LUNAR")
    assert answer.get("state") == "Ok"
    assert on_elements(answer) == ["TRACK_LUNAR"]
    # A fixed rate, through the same path as the PiFinder menu.
    assert cfg.options == {"mount_control_track_rate": "lunar"}
    assert drain(device.ui_queue) == ["reload_config"]
    assert drain(device.mount_queue) == [{"type": "set_track_rate", "rate": "lunar"}]
    # The client sees Lunar until the mount status shows it, at most
    # TRACKING_APPLY_S.
    assert named(device.updates(), "TELESCOPE_TRACK_MODE") == []
    clock.now += indi_device.TRACKING_APPLY_S + 1
    device.shared_state.mount_status.return_value = mount_status(
        "MOUNT_TRACKING", clock.now, track_rate="lunar"
    )
    assert named(device.updates(), "TELESCOPE_TRACK_MODE") == []
    # A client goto keeps the fixed rate.
    goto(device, 5.5, 22.0)
    assert drain(device.mount_queue)[0]["track_rate"] == "lunar"


@pytest.mark.unit
def test_client_track_mode_that_the_mount_does_not_take(clock):
    cfg = FakeConfig()
    device = IndiDevice(
        make_shared_state(), Queue(), Queue(), clock=clock, load_config=lambda: cfg
    )
    device.updates()
    set_track_mode(device, "TRACK_SOLAR")
    clock.now += indi_device.TRACKING_APPLY_S + 1
    device.shared_state.mount_status.return_value = mount_status(
        "MOUNT_TRACKING", clock.now, track_rate="sidereal"
    )
    (vector,) = named(device.updates(), "TELESCOPE_TRACK_MODE")
    assert on_elements(vector) == ["TRACK_SIDEREAL"]


@pytest.mark.unit
def test_track_mode_without_mount(clock):
    cfg = FakeConfig()
    device = IndiDevice(
        make_shared_state(phase=None),
        Queue(),
        Queue(),
        clock=clock,
        load_config=lambda: cfg,
    )
    (vector,) = named(device.updates(), "TELESCOPE_TRACK_MODE")
    assert vector.get("state") == "Idle"
    answer = set_track_mode(device, "TRACK_LUNAR")
    assert answer.get("state") == "Alert"
    assert answer.get("message") == "No mount"
    assert cfg.options == {}
    assert drain(device.mount_queue) == []
    assert named(device.updates(), "TELESCOPE_TRACK_MODE") == []


@pytest.mark.unit
def test_target_appears_and_clears(device, clock):
    (vector,) = named(device.updates(), "TARGET_EOD_COORD")
    assert vector.get("state") == "Idle"
    device.shared_state.mount_status.return_value = mount_status(
        "MOUNT_TARGET_ACQUISITION_MOVE",
        clock.now,
        target_ra_deg=82.5,
        target_dec_deg=22.0,
    )
    (vector,) = named(device.updates(), "TARGET_EOD_COORD")
    assert vector.get("state") == "Ok"
    assert float(values(vector)["RA"]) == pytest.approx(5.5)
    assert float(values(vector)["DEC"]) == pytest.approx(22.0)
    # Unchanged: no update.
    clock.now += indi_device.POSITION_HEARTBEAT_S
    assert named(device.updates(), "TARGET_EOD_COORD") == []
    # No target, or no mount: Idle.
    device.shared_state.mount_status.return_value = mount_status(
        "MOUNT_STOPPED", clock.now
    )
    (vector,) = named(device.updates(), "TARGET_EOD_COORD")
    assert vector.get("state") == "Idle"
    device.shared_state.mount_status.return_value = mount_status(
        "MOUNT_TRACKING", clock.now, target_ra_deg=82.5, target_dec_deg=22.0
    )
    assert named(device.updates(), "TARGET_EOD_COORD")[0].get("state") == "Ok"
    device.shared_state.mount_status.return_value = None
    (vector,) = named(device.updates(), "TARGET_EOD_COORD")
    assert vector.get("state") == "Idle"


@pytest.mark.unit
def test_target_is_read_only(device):
    device.shared_state.mount_status.return_value = mount_status(
        "MOUNT_TRACKING", target_ra_deg=82.5, target_dec_deg=22.0
    )
    answer = parse(
        device.handle(new_vector("Number", "TARGET_EOD_COORD", {"RA": "1", "DEC": "2"}))
    )[0]
    assert float(values(answer)["RA"]) == pytest.approx(5.5)
    assert drain(device.mount_queue) == []


@pytest.mark.unit
@pytest.mark.parametrize("kind", ["ALTAZ", "EQ_GEM", "EQ_FORK"])
def test_mount_type_is_defined_once_known(device, clock, kind):
    assert named(device.updates(), "TELESCOPE_MOUNT_TYPE") == []
    device.shared_state.mount_status.return_value = mount_status(
        "MOUNT_TRACKING", clock.now, mount_type=kind
    )
    (vector,) = named(device.updates(), "TELESCOPE_MOUNT_TYPE")
    assert vector.tag == "defSwitchVector"
    assert vector.get("perm") == "ro"
    assert vector.get("state") == "Ok"
    assert [name for name, on in values(vector).items() if on == "On"] == [kind]
    assert named(device.updates(), "TELESCOPE_MOUNT_TYPE") == []
    # A new client gets it with the other properties.
    defs = device.handle(ET.fromstring('<getProperties version="1.7"/>'))
    assert len(named(defs, "TELESCOPE_MOUNT_TYPE")) == 1


@pytest.mark.unit
def test_mount_type_follows_the_mount(device, clock):
    device.shared_state.mount_status.return_value = mount_status(
        "MOUNT_TRACKING", clock.now, mount_type="EQ_GEM"
    )
    device.updates()
    device.shared_state.mount_status.return_value = mount_status(
        "MOUNT_TRACKING", clock.now, mount_type="ALTAZ"
    )
    (vector,) = named(device.updates(), "TELESCOPE_MOUNT_TYPE")
    assert vector.tag == "setSwitchVector"
    assert values(vector) == {"ALTAZ": "On", "EQ_FORK": "Off", "EQ_GEM": "Off"}
    # Without a mount the last type stays, Idle.
    device.shared_state.mount_status.return_value = None
    (vector,) = named(device.updates(), "TELESCOPE_MOUNT_TYPE")
    assert vector.get("state") == "Idle"
    assert values(vector)["ALTAZ"] == "On"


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
