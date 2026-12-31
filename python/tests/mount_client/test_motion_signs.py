"""The held arrow on an alt-az mount: sky directions as axis directions, and
the learned directions of the motion switches."""

import datetime
import math
import time
from queue import Queue
from unittest.mock import Mock

import pytest

from PiFinder.mount_client.control_indi import MOTION_SETTLE_S, MountControlIndi
from PiFinder.mount_client.motion_signs import (
    STORE_KEY,
    MotionSigns,
    axis_directions,
)
from PiFinder.mount_client.pointing_model import Frame
from PiFinder.mount_client.rate_signs import RateSignStore
from PiFinder.mount_client.settings import MountSettings
from PiFinder.state import Location, SharedStateObj

pytestmark = pytest.mark.unit

MODEL = "AZ-GTi Alt-Az WiFi"
FRAME = Frame(altaz=True, lat=50.0, lst=120.0)
STEP = 0.02


def _directions(az: float, alt: float, north: float, east: float) -> tuple[int, int]:
    """The axis directions of a sky direction at an azimuth and altitude."""
    ra, dec = FRAME.to_radec(az, alt)
    end = (ra + east * STEP / math.cos(math.radians(dec)), dec + north * STEP)
    return axis_directions(FRAME, (ra, dec), end)


@pytest.mark.parametrize(
    "az, alt, north, east, expected",
    [
        # South: north is up, and east is to the left (a lower azimuth).
        (180.0, 30.0, 1.0, 0.0, (1, 0)),
        (180.0, 30.0, -1.0, 0.0, (-1, 0)),
        (180.0, 30.0, 0.0, 1.0, (0, -1)),
        (180.0, 30.0, 0.0, -1.0, (0, 1)),
        (180.0, 30.0, 0.7, 0.7, (1, -1)),
        # North, below the pole: north is up, and east is to the left. The
        # stars move from left to right here.
        (0.0, 20.0, 1.0, 0.0, (1, 0)),
        (0.0, 20.0, 0.0, 1.0, (0, -1)),
        # North, above the pole: north is down, and east is to the right.
        (0.0, 75.0, 1.0, 0.0, (-1, 0)),
        (0.0, 75.0, 0.0, 1.0, (0, 1)),
        # East and west: north goes to the side of the pole and up.
        (90.0, 20.0, 1.0, 0.0, (1, -1)),
        (270.0, 20.0, 1.0, 0.0, (1, 1)),
    ],
)
def test_a_sky_direction_selects_the_axes(az, alt, north, east, expected):
    assert _directions(az, alt, north, east) == expected


@pytest.mark.parametrize("alt", [10.0, 40.0, 65.0])
@pytest.mark.parametrize("az", range(0, 360, 30))
def test_the_move_goes_close_to_the_sky_direction(az, alt):
    """Both axes turn at the same rate, so 8 directions are possible: the
    angle to the requested direction stays small."""
    ra, dec = FRAME.to_radec(az, alt)
    cos_dec = math.cos(math.radians(dec))
    for north, east in ((1, 0), (0, 1), (-1, 0), (0, -1)):
        d_alt, d_az = _directions(az, alt, north, east)
        ra1, dec1 = FRAME.to_radec(az + d_az * STEP, alt + d_alt * STEP)
        moved = (dec1 - dec, (ra1 - ra) * cos_dec)
        cos_angle = (moved[0] * north + moved[1] * east) / math.hypot(*moved)
        assert math.degrees(math.acos(min(1.0, cos_angle))) < 35.0


PARTS = (0.5, 0.25, 0.125)


def _direction_error(az, alt, north, east, parts) -> float:
    """The angle on the sky between a request and its move, in degrees."""
    ra, dec = FRAME.to_radec(az, alt)
    cos_dec = math.cos(math.radians(dec))
    end = (ra + east * STEP / cos_dec, dec + north * STEP)
    d_alt, d_az = axis_directions(FRAME, (ra, dec), end, parts)
    ra1, dec1 = FRAME.to_radec(az + d_az * STEP, alt + d_alt * STEP)
    moved = (dec1 - dec, (ra1 - ra) * cos_dec)
    cos_angle = (moved[0] * north + moved[1] * east) / math.hypot(*moved)
    return math.degrees(math.acos(min(1.0, cos_angle)))


@pytest.mark.parametrize("alt", [10.0, 40.0, 65.0])
def test_a_slower_axis_makes_the_direction_better(alt):
    requests = [
        (az, alt, math.cos(math.radians(angle)), math.sin(math.radians(angle)))
        for az in range(0, 360, 30)
        for angle in range(0, 360, 15)
    ]
    one_rate = max(_direction_error(*request, ()) for request in requests)
    two_rates = max(_direction_error(*request, PARTS) for request in requests)
    assert one_rate > 20.0
    assert two_rates < 11.0


def test_no_direction_without_a_distance():
    assert axis_directions(FRAME, (10.0, 20.0), (10.0, 20.0)) == (0, 0)


def test_a_confirmed_sign_is_stored_for_the_model(tmp_path):
    store = RateSignStore(tmp_path / "signs.json", keys=(STORE_KEY,))
    signs = MotionSigns(store)
    signs.load("Mount A")
    assert (signs.alt.sign, signs.az.sign) == (1.0, -1.0)
    # One measurement against an unconfirmed sign turns it.
    assert signs.measure(0, -1)
    assert signs.az.sign == 1.0 and signs.alt.sign == 1.0
    assert not signs.measure(0, 1)
    assert not signs.measure(0, 1)
    assert signs.az.confirmed and not signs.alt.confirmed
    again = MotionSigns(store)
    again.load("Mount A")
    assert again.az.sign == 1.0 and again.az.confirmed
    assert again.alt.sign == 1.0 and not again.alt.confirmed
    # A confirmed sign turns after two measurements against it.
    assert not again.measure(0, -1)
    assert again.measure(0, -1)
    # Another model has the default signs.
    again.load("Mount B")
    assert again.az.sign == -1.0 and not again.az.confirmed


class SwitchClient:
    """A driver that keeps the motion switches that are on. Its switches
    turn the axes with the given signs."""

    def __init__(self, alt_sign: float, az_sign: float):
        self.signs = {"NORTH": alt_sign, "SOUTH": -alt_sign}
        self.signs.update(EAST=az_sign, WEST=-az_sign)
        self.on: dict[str, str] = {}
        self.starts = 0
        self.driver = ""
        self.rate = 1.0
        self.axis_rate: dict[str, float] = {}

    def set_switch(self, device, name, element, on=True):
        if name == "TELESCOPE_SLEW_RATE":
            self.rate = float(element.removesuffix("x"))
        if name.startswith("TELESCOPE_MOTION"):
            self.on[name] = element.removeprefix("MOTION_")
            self.axis_rate[name] = self.rate
            self.starts += 1
        return True

    def set_switch_off(self, device, name):
        self.on.pop(name, None)
        return True

    def get_property(self, device, name):
        return Mock() if name.startswith("TELESCOPE_MOTION") else None

    def get_value(self, device, name, element):
        if (name, element) == ("DRIVER_INFO", "DRIVER_EXEC"):
            return self.driver
        return (name, element) == ("TELESCOPE_MOUNT_TYPE", "ALTAZ") or None

    def axis_rates(self) -> tuple[float, float]:
        ns, we = self.on.get("TELESCOPE_MOTION_NS"), self.on.get("TELESCOPE_MOTION_WE")
        return self.signs[ns] if ns else 0.0, self.signs[we] if we else 0.0


class Rig:
    """An alt-az mount on a fake driver, with a fake clock."""

    def __init__(self, monkeypatch, alt_sign=1.0, az_sign=-1.0, store=None):
        self.now = 1_800_000_000.0
        monkeypatch.setattr(time, "monotonic", lambda: self.now)
        shared_state = Mock(spec=SharedStateObj)
        shared_state.location.return_value = Location(
            lat=50.0, lon=4.0, altitude=0.0, lock=True
        )
        shared_state.datetime.side_effect = lambda: datetime.datetime.fromtimestamp(
            self.now, datetime.timezone.utc
        )
        self.mount = MountControlIndi(
            Queue(),
            Queue(),
            shared_state,
            None,
            MountSettings(True, MODEL, "wifi", setup="altaz"),
            motion_sign_store=store,
        )
        self.client = SwitchClient(alt_sign, az_sign)
        self.mount.client = self.client
        self.mount.device = "Mount"
        self.mount.motion_signs.load(MODEL)
        frame = self.mount._mount_frame()
        assert frame is not None and frame.altaz
        self._report(*frame.to_radec(180.0, 40.0))

    def _report(self, ra: float, dec: float) -> None:
        self.mount.current_time = self.now
        self.mount.mount_current_position(ra, dec)

    def send(self, command: dict) -> None:
        for _step in self.mount._process_command(command, 1, 0.0):
            pass

    def run(self, seconds: int, rate: float = 0.5) -> tuple[float, float]:
        """Move for some seconds, with one report a second. Return the
        movement in altitude and azimuth. The mount tracks."""
        moved = [0.0, 0.0]
        for _second in range(seconds):
            frame = self.mount._mount_frame()
            az, alt = frame.from_radec(self.mount.current_ra, self.mount.current_dec)
            d_alt, d_az = (rate * axis for axis in self.client.axis_rates())
            moved[0] += d_alt
            moved[1] += d_az
            position = frame.to_radec(az + d_az, alt + d_alt)
            self.now += 1.0
            self._report(*position)
            self.mount.note_motion()
            self.mount.check_motion_direction()
        return moved[0], moved[1]


NORTH = {"type": "motion_start", "north": 1.0, "east": 0.0}
EAST = {"type": "motion_start", "north": 0.0, "east": 1.0}
STOP = {"type": "motion_stop"}


def test_a_held_arrow_moves_an_alt_az_mount_until_the_release(monkeypatch):
    rig = Rig(monkeypatch)
    rig.send(EAST)
    assert rig.mount._motion_started is not None
    # The telescope points south: east is a lower azimuth.
    assert rig.run(3) == (0.0, -1.5)
    assert rig.client.starts == 1
    rig.send(STOP)
    assert rig.client.on == {}
    assert rig.run(2) == (0.0, 0.0)


@pytest.mark.parametrize("command, axis, wanted", [(NORTH, 0, 1.0), (EAST, 1, -1.0)])
def test_a_switch_that_goes_the_wrong_way_is_turned_and_learned(
    monkeypatch, command, axis, wanted
):
    """A driver with both directions opposite to the default."""
    store = RateSignStore(keys=(STORE_KEY,))
    rig = Rig(monkeypatch, alt_sign=-1.0, az_sign=1.0, store=store)
    rig.send(command)
    assert rig.run(1)[axis] * wanted < 0
    # The same press now moves the right way, and stays so.
    assert rig.run(8)[axis] * wanted == pytest.approx(4.0)
    assert rig.client.starts == 2
    rig.send(STOP)
    # A new connection uses the stored direction from the start.
    rig.mount.motion_signs.load(MODEL)
    rig.run(3)
    rig.send(command)
    assert rig.run(3)[axis] * wanted == pytest.approx(1.5)
    assert rig.client.starts == 3


def test_a_motion_from_an_earlier_move_does_not_count(monkeypatch):
    """An axis turns on for a moment after a stop. A press in that time
    measures the direction later."""
    rig = Rig(monkeypatch)
    rig.send(NORTH)
    rig.run(1)
    rig.send(STOP)
    rig.send({"type": "motion_start", "north": -1.0, "east": 0.0})
    # The axis still goes up.
    frame = rig.mount._mount_frame()
    az, alt = frame.from_radec(rig.mount.current_ra, rig.mount.current_dec)
    rig.now += MOTION_SETTLE_S / 2
    rig._report(*frame.to_radec(az, alt + 0.3))
    rig.mount.check_motion_direction()
    assert rig.mount.motion_signs.alt.sign == 1.0
    assert rig.run(6)[0] == pytest.approx(-3.0)
    assert rig.mount.motion_signs.alt.sign == 1.0


def test_a_mount_that_does_not_track_teaches_no_direction(monkeypatch):
    """The mount stands still and the sky turns: the reported RA goes up at
    15" a second."""
    rig = Rig(monkeypatch)
    rig.send(EAST)
    for _second in range(20):
        rig.now += 1.0
        rig._report(rig.mount.current_ra + 15.04 / 3600, rig.mount.current_dec)
        rig.mount.check_motion_direction()
    assert rig.client.starts == 1
    assert not rig.mount.motion_signs.az.along
    assert not rig.mount.motion_signs.az.against


def test_a_held_arrow_makes_one_step_without_a_location(monkeypatch):
    """The axis directions need the location and the time."""
    rig = Rig(monkeypatch)
    rig.mount.shared_state.location.return_value = None
    rig.mount.move_mount_offset = Mock(return_value=True)
    rig.send(NORTH)
    assert rig.client.starts == 0
    rig.mount.move_mount_offset.assert_called_once()
    assert rig.mount._motion_started is None


RATES = ["1x", "2x", "4x", "8x", "16x", "32x", "64x", "128x", "600x", "800x"]


def _slow_axis_rig(monkeypatch, driver, confirmed=True) -> Rig:
    """The telescope points south-west: north is up and to the right."""
    rig = Rig(monkeypatch)
    rig.client.driver = driver
    rig.mount.available_slew_rates = list(RATES)
    if confirmed:
        rig.mount.motion_signs.alt.set(1.0)
        rig.mount.motion_signs.az.set(-1.0)
    frame = rig.mount._mount_frame()
    rig._report(*frame.to_radec(215.0, 35.0))
    return rig


# The rate 0.67 selects "64x".
HOLD_NORTH = {**NORTH, "rate": 6 / 9}


def test_one_axis_of_a_held_arrow_turns_slower(monkeypatch):
    rig = _slow_axis_rig(monkeypatch, "indi_skywatcherAltAzMount")
    rig.send(HOLD_NORTH)
    assert rig.client.on == {
        "TELESCOPE_MOTION_NS": "NORTH",
        "TELESCOPE_MOTION_WE": "WEST",
    }
    alt_rate = rig.client.axis_rate["TELESCOPE_MOTION_NS"]
    az_rate = rig.client.axis_rate["TELESCOPE_MOTION_WE"]
    assert max(alt_rate, az_rate) == 64.0
    assert min(alt_rate, az_rate) in (8.0, 16.0, 32.0)
    # The driver keeps the rate of the move.
    assert rig.client.rate == 64.0
    # The slower axis is not a wrong direction.
    rig.run(5)
    assert rig.client.starts == 2


@pytest.mark.parametrize(
    "driver, confirmed",
    [("indi_lx200_OnStep", True), ("indi_skywatcherAltAzMount", False)],
)
def test_both_axes_have_one_rate(monkeypatch, driver, confirmed):
    """With another driver, and until the directions of both axes are known."""
    rig = _slow_axis_rig(monkeypatch, driver, confirmed)
    rig.send(HOLD_NORTH)
    assert set(rig.client.axis_rate.values()) == {64.0}


def test_the_slowest_rate_has_no_slower_axis(monkeypatch):
    rig = _slow_axis_rig(monkeypatch, "indi_skywatcherAltAzMount")
    rig.send({**NORTH, "rate": 0.0})
    assert set(rig.client.axis_rate.values()) == {1.0}
