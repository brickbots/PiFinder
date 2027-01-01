"""The alignment of a Nexus DSC with plate solves (mount_client/nexus.py)."""

import time
from queue import Queue
from unittest.mock import Mock

import pytest

from PiFinder.mount_client import indi_drivers, nexus
from PiFinder.mount_client.control import MountControlPhases
from PiFinder.mount_client.control_indi import MountControlIndi
from PiFinder.mount_client.settings import MountSettings
from PiFinder.state import Location, SharedStateObj
from PiFinder.timez import utc_now
from PiFinder.types.mount import (
    BUILD_DONE,
    BUILD_FAILED,
    BUILD_RUNNING,
    BUILD_STOPPED,
    WAIT_LOWER,
    WAIT_PUSH,
    WAIT_SOLVE,
    WAIT_STILL,
)
from tests.mount_client.lx200_fake import FakeNexus

pytestmark = pytest.mark.unit


class Sky:
    """The telescope that the user pushes. Its declination is the altitude and
    its RA the azimuth, which the alignment only compares."""

    def __init__(self, mount: MountControlIndi):
        self.az, self.alt = 10.0, 45.0
        self.solves = True
        self._solve = None
        mount.latest_solve = self.latest_solve  # type: ignore[method-assign]
        mount.altaz_deg = lambda ra, dec, alt_only=False: (dec, ra)  # type: ignore

    def latest_solve(self):
        if self.solves:
            self._solve = (self.az, self.alt, time.monotonic())
        return self._solve


class Rig:
    def __init__(self, syncs_to_align=2, **settings):
        self.fake = FakeNexus(syncs_to_align)
        shared_state = Mock(spec=SharedStateObj)
        shared_state.location.return_value = Location(lat=50.0, lon=4.0, lock=True)
        shared_state.datetime.side_effect = utc_now
        shared_state.solution.return_value = None
        values = {
            "enabled": True,
            "model": indi_drivers.NEXUS,
            "setup": indi_drivers.ALTAZ,
            "connection": "wifi",
            "address": self.fake.address,
        }
        self.mount = MountControlIndi(
            Queue(),
            Queue(),
            shared_state,
            None,
            MountSettings(**{**values, **settings}),
        )
        self.mount.state = MountControlPhases.MOUNT_UNKNOWN
        self.sky = Sky(self.mount)
        self._step = None

    def command(self, name: str) -> None:
        for _step in self.mount._process_command({"type": name}):
            pass

    def run(self, until, timeout=5.0) -> None:
        """Run the phase steps as the main loop does."""
        end = time.monotonic() + timeout
        while not until():
            assert time.monotonic() < end, self.status()
            self._step = self._step or self.mount._process_phase()
            try:
                next(self._step)
            except StopIteration:
                self._step = None
            time.sleep(0.002)

    def status(self):
        return self.mount.mount_status().nexus_align

    def run_to(self, place: int, wait: str) -> None:
        self.run(lambda: (self.status().place, self.status().wait) == (place, wait))

    def run_to_end(self):
        self.run(lambda: self.status().state != BUILD_RUNNING)
        return self.status()


@pytest.fixture
def rig(monkeypatch):
    monkeypatch.setattr(nexus, "SETTLE_S", 0.01)
    monkeypatch.setattr(nexus, "REPLY_TIMEOUT_S", 0.3)
    rigs = []

    def make(*args, **kwargs) -> Rig:
        rigs.append(Rig(*args, **kwargs))
        return rigs[-1]

    yield make
    for made in rigs:
        made.fake.close()


def test_two_places_align_the_nexus_and_then_the_driver_connects(rig):
    r = rig()
    r.command("align_nexus")
    assert r.mount.state == MountControlPhases.MOUNT_NEXUS_ALIGN
    r.run_to(2, WAIT_PUSH)
    assert r.fake.syncs == [pytest.approx((10.0, 45.0), abs=0.01)]

    # 50° is not enough: no sync, and the page shows the angle.
    r.sky.az = 60.0
    r.run(lambda: r.status().azimuth_deg == 50)
    for _pass in range(20):
        r.run(lambda: True)
    assert len(r.fake.syncs) == 1

    r.sky.az = 330.0  # 40° to the other side of north
    r.run(lambda: r.status().azimuth_deg == 40)
    r.sky.az = 300.0
    end = r.run_to_end()
    assert (end.state, end.place, end.confirmed) == (BUILD_DONE, 2, True)
    assert r.fake.syncs[1] == pytest.approx((300.0, 45.0), abs=0.01)
    assert r.mount.state == MountControlPhases.MOUNT_INIT_TELESCOPE


def test_no_sync_while_the_telescope_moves_or_points_too_high(rig):
    r = rig()
    r.sky.alt = 80.0
    r.command("align_nexus")
    r.run_to(1, WAIT_LOWER)
    r.sky.alt = 45.0
    latest = r.sky.latest_solve

    def moving():
        r.sky.az += 0.5
        return latest()

    r.mount.latest_solve = moving
    r.run_to(1, WAIT_STILL)
    for _pass in range(20):
        next(r._step)
    assert r.fake.syncs == []
    r.mount.latest_solve = latest
    r.run_to(2, WAIT_PUSH)


def test_near_the_zenith_a_large_azimuth_angle_is_not_enough():
    first = nexus.Place(0.0, 74.0, 74.0, 0.0)
    assert nexus.azimuth_from([first], nexus.Place(70.0, 74.0, 74.0, 70.0)) == 70.0
    assert not nexus.far_enough([first], nexus.Place(70.0, 74.0, 74.0, 70.0))
    assert nexus.far_enough([first], nexus.Place(70.0, 40.0, 40.0, 70.0))


def test_the_page_tells_that_the_plate_solves_stopped(rig, monkeypatch):
    monkeypatch.setattr("PiFinder.mount_client.control_indi.GOTO_SYNC_MAX_AGE_S", 0.05)
    r = rig()
    r.command("align_nexus")
    r.run_to(2, WAIT_PUSH)
    r.sky.solves = False
    r.run_to(2, WAIT_SOLVE)


def test_the_method_with_three_stars_gets_a_third_place(rig):
    r = rig(syncs_to_align=3)
    r.command("align_nexus")
    for place, az in ((2, 130.0), (3, 250.0)):
        r.run_to(place, WAIT_PUSH)
        r.sky.az = az
    end = r.run_to_end()
    assert (end.state, end.place) == (BUILD_DONE, 3)


def test_a_nexus_that_does_not_align_is_a_failure(rig):
    r = rig(syncs_to_align=9)
    r.command("align_nexus")
    for place, az in ((2, 130.0), (3, 250.0)):
        r.run_to(place, WAIT_PUSH)
        r.sky.az = az
    end = r.run_to_end()
    assert (end.state, end.reason) == (BUILD_FAILED, "Check Align Method")
    assert r.mount.state == MountControlPhases.MOUNT_UNKNOWN


def test_a_nexus_that_does_not_tell_its_state_gets_two_syncs(rig):
    r = rig(syncs_to_align=None)
    r.command("align_nexus")
    r.run_to(2, WAIT_PUSH)
    r.sky.az = 130.0
    end = r.run_to_end()
    assert (end.state, end.place, end.confirmed) == (BUILD_DONE, 2, False)
    assert r.mount._nexus_ready()


def test_an_aligned_nexus_gets_no_sync(rig):
    r = rig(syncs_to_align=0)
    r.command("align_nexus")
    end = r.run_to_end()
    assert (end.state, end.place) == (BUILD_DONE, 0)
    assert r.fake.syncs == []


def test_stop_ends_the_alignment(rig):
    r = rig()
    r.command("align_nexus")
    r.run_to(2, WAIT_PUSH)
    r.command("stop_movement")
    assert r.mount.state == MountControlPhases.MOUNT_UNKNOWN
    assert r.status().state == BUILD_STOPPED


def test_a_lost_nexus_is_a_failure(rig):
    r = rig()
    r.fake.close()
    r.command("align_nexus")
    end = r.run_to_end()
    assert (end.state, end.reason) == (BUILD_FAILED, "Mount not found")


@pytest.mark.parametrize(
    "settings, reason",
    [
        ({"model": "LX200 Basic"}, "Only for a Nexus"),
        ({"connection": "usb"}, "Nexus needs WiFi"),
        ({"enabled": False}, "Mount control off"),
    ],
)
def test_a_refused_start_tells_why(rig, settings, reason):
    r = rig(**settings)
    r.command("align_nexus")
    status = r.mount.mount_status()
    assert (status.error, status.nexus_align) == (reason, None)
    assert r.mount.state == MountControlPhases.MOUNT_UNKNOWN


def test_no_location_no_alignment(rig):
    r = rig()
    r.mount.shared_state.location.return_value = Location(lat=0.0, lon=0.0, lock=False)
    r.command("align_nexus")
    assert r.mount.mount_status().error == "No location"


def test_the_driver_connects_only_to_an_aligned_nexus(rig):
    r = rig(syncs_to_align=1)
    assert not r.mount._nexus_ready()
    assert r.mount._last_error == "Align the Nexus"
    assert r.mount.init_final
    r.fake.syncs.append((0.0, 0.0))
    assert r.mount._nexus_ready()


def test_the_coordinates_have_the_lx200_format():
    assert nexus.ra_text(359.9999) == "00:00:00"
    assert nexus.ra_text(82.5) == "05:30:00"
    assert nexus.dec_text(-0.5) == "-00*30:00"
    assert nexus.dec_text(20.25) == "+20*15:00"


def _align_by_hand(r) -> None:
    """The user aligns with the menu of the Nexus."""
    r.fake.syncs.extend([(0.0, 0.0), (90.0, 0.0)])


def test_pifinder_connects_after_an_alignment_on_the_nexus(rig, monkeypatch):
    monkeypatch.setattr(nexus, "ASK_PERIOD_S", 0.0)
    r = rig()
    r.mount.periodic_mount_task()
    assert not r.mount._nexus_ready()
    r.mount.periodic_mount_task()
    assert r.mount.state == MountControlPhases.MOUNT_UNKNOWN
    _align_by_hand(r)
    r.mount.periodic_mount_task()
    assert r.mount.state == MountControlPhases.MOUNT_INIT_TELESCOPE


def test_it_also_connects_after_a_stop_of_the_alignment(rig, monkeypatch):
    monkeypatch.setattr(nexus, "ASK_PERIOD_S", 0.0)
    r = rig()
    r.command("align_nexus")
    r.run_to(2, WAIT_PUSH)
    r.command("stop_movement")
    _align_by_hand(r)
    r.mount.periodic_mount_task()
    assert r.mount.state == MountControlPhases.MOUNT_INIT_TELESCOPE


def test_it_asks_only_a_nexus_that_was_not_aligned(rig, monkeypatch):
    """A failed connect or a user without mount control gets no new connect."""
    monkeypatch.setattr(nexus, "ASK_PERIOD_S", 0.0)
    r = rig(syncs_to_align=0)
    assert r.mount._nexus_ready()
    r.mount.periodic_mount_task()
    assert r.mount.state == MountControlPhases.MOUNT_UNKNOWN


def test_the_fake_mount_goes_the_short_way_through_0h():
    fake = FakeNexus()
    fake.ra_deg, fake.dec_deg = 359.0, 20.0
    for command in ("Sr00:04:00", "Sd+20*00:00", "MS"):
        fake._reply(command)
    fake._read_at -= 0.02  # 1.2 of the 2 degrees
    fake._move()
    assert fake.ra_deg > 359.0 or fake.ra_deg < 1.0
    fake._read_at -= 1.0
    fake._move()
    assert fake.ra_deg == 1.0 and not fake.moving()
    fake.close()
