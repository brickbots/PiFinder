"""The mount status report: MountInfo from the mount process, the rows of
the report, and the lines of the mount status page."""

import datetime
from dataclasses import replace
from queue import Queue
from unittest.mock import Mock

import pytest

from PiFinder.mount_client import pointing_model
from PiFinder.mount_client.indi_client import IndiProperty
from PiFinder.mount_client.learning_model import ModelLearner
from PiFinder.mount_client.report import _clock, format_duration, report_sections
from PiFinder.mount_client.settings import (
    MIN_ALT_OFF,
    MODEL_MOUNT,
    MODEL_PIFINDER,
    MountSettings,
)
from PiFinder.mount_client.control_indi import MountControlIndi
from PiFinder.mount_client.control import (
    INFO_PERIOD_S,
    MountControlBase,
    MountControlPhases,
)
from PiFinder.state import SharedStateObj
from PiFinder.state_snapshot import StateSnapshot
from PiFinder.types.mount import (
    BUILD_FAILED,
    BUILD_RUNNING,
    MODEL_LEARNING,
    MODEL_NONE,
    MODEL_NO_LOCATION,
    MODEL_OPEN,
    MODEL_READY,
    MODEL_UNSUPPORTED,
    ModelBuild,
    MountInfo,
    MountModelInfo,
    MountStatus,
    PointingModelInfo,
)
from PiFinder.ui.mount_status import row_lines

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _unix_clock(monkeypatch):
    """The times of these tests are also the unix times of the report."""
    monkeypatch.setattr("PiFinder.mount_client.report.unix_time", lambda mono: mono)


NOW = 1_000_000.0
ON = MountSettings(enabled=True, model="LX200 OnStep", min_alt=10)

# An OnStep driver with every optional property of the report.
FULL_DRIVER = {
    "CONNECTION": ("switch", {"CONNECT": True, "DISCONNECT": False}),
    "CONNECTION_MODE": (
        "switch",
        {"CONNECTION_SERIAL": True, "CONNECTION_TCP": False},
    ),
    "DEVICE_PORT": ("text", {"PORT": "/dev/ttyACM0"}),
    "DEVICE_BAUD_RATE": ("switch", {"9600": True, "19200": False}),
    "DRIVER_INFO": (
        "text",
        {
            "DRIVER_NAME": "LX200 OnStep",
            "DRIVER_EXEC": "indi_lx200_OnStep",
            "DRIVER_VERSION": "1.24",
        },
    ),
    "Firmware Info": (
        "text",
        {"Name": "OnStepX", "Number": "10.24c", "Date": "Mar 10 2025"},
    ),
    "TELESCOPE_MOUNT_TYPE": ("switch", {"ALTAZ": False, "EQ_GEM": True}),
    "TELESCOPE_TRACK_STATE": ("switch", {"TRACK_ON": True, "TRACK_OFF": False}),
    "TELESCOPE_TRACK_MODE": (
        "switch",
        {"TRACK_SIDEREAL": False, "TRACK_LUNAR": True, "TRACK_CUSTOM": False},
    ),
    "TELESCOPE_PIER_SIDE": ("switch", {"PIER_WEST": True, "PIER_EAST": False}),
}

# The telescope simulator: no connection properties, no firmware, no mount
# type and no pier side.
SMALL_DRIVER = {
    "CONNECTION": ("switch", {"CONNECT": True, "DISCONNECT": False}),
    "DRIVER_INFO": ("text", {"DRIVER_NAME": "Telescope Simulator"}),
}


class Client:
    """The cache part of IndiClient. Every read is recorded."""

    def __init__(self, props: dict):
        self.props = {
            name: IndiProperty("Mount", name, kind, elements=dict(elements))
            for name, (kind, elements) in props.items()
        }
        self.reads = 0

    def is_connected(self):
        return True

    def get_property(self, device, name):
        self.reads += 1
        prop = self.props.get(name)
        return None if prop is None else prop.copy()

    def get_value(self, device, name, element):
        self.reads += 1
        prop = self.props.get(name)
        return None if prop is None else prop.elements.get(element)


def _indi(driver: dict, label: str = "LX200 OnStep") -> MountControlIndi:
    shared_state = Mock(spec=SharedStateObj)
    settings = MountSettings(True, label)
    mount = MountControlIndi(Queue(), Queue(), shared_state, None, settings)
    mount.client = Client(driver)  # type: ignore[assignment]
    mount.device = "Mount"
    mount.state = MountControlPhases.MOUNT_TRACKING
    mount._connected_at = NOW - 3725
    return mount


def _status(phase="MOUNT_TRACKING", **values) -> MountStatus:
    fields = dict(
        phase=phase,
        text="Tracking",
        distance_deg=None,
        step_deg=0.25,
        model="LX200 OnStep",
        updated=NOW,
        ra_deg=None,
        dec_deg=None,
    )
    fields.update(values)
    return MountStatus(**fields)  # type: ignore[arg-type]


def _rows(sections) -> dict:
    return {
        section.header: dict((label, value) for label, value in section.rows)
        for section in sections
    }


def test_the_info_of_a_full_driver_comes_from_the_cache():
    mount = _indi(FULL_DRIVER)
    info = mount.mount_info()
    assert info == MountInfo(
        connected_at=NOW - 3725,
        connection="serial",
        port="/dev/ttyACM0",
        baud="9600",
        driver="indi_lx200_OnStep",
        driver_version="1.24",
        firmware_name="OnStepX",
        firmware_number="10.24c",
        firmware_date="Mar 10 2025",
        mount_type="equatorial",
        tracking=True,
        track_mode="TRACK_LUNAR",
        pier_side="PIER_WEST",
    )


def test_the_info_of_a_network_link():
    driver = dict(FULL_DRIVER)
    driver["CONNECTION_MODE"] = (
        "switch",
        {"CONNECTION_SERIAL": False, "CONNECTION_TCP": True},
    )
    driver["DEVICE_ADDRESS"] = ("text", {"ADDRESS": "192.168.0.1", "PORT": "9999"})
    info = _indi(driver).mount_info()
    assert (info.connection, info.port, info.baud) == ("tcp", "192.168.0.1:9999", "")


def test_a_small_driver_leaves_the_values_empty():
    info = _indi(SMALL_DRIVER, "Telescope Simulator").mount_info()
    assert info.driver == "Telescope Simulator"
    assert info.port == "" and info.firmware_name == "" and info.mount_type == ""
    assert info.tracking is None and info.track_mode == "" and info.pier_side == ""


@pytest.mark.parametrize(
    "kind, reported, shown",
    [
        (pointing_model.ALTAZ, "EQ_GEM", ("altaz", "ALTAZ")),
        (pointing_model.EQUATORIAL, "ALTAZ", ("equatorial", "EQ_GEM")),
        (pointing_model.EQUATORIAL_FLIPS, "ALTAZ", ("equatorial", "EQ_GEM")),
    ],
)
def test_the_measured_mount_type_wins(kind, reported, shown):
    """The plate solves show another type than the driver."""
    types = {name: name == reported for name in ("ALTAZ", "EQ_FORK", "EQ_GEM")}
    mount = _indi({**SMALL_DRIVER, "TELESCOPE_MOUNT_TYPE": ("switch", types)})
    mount.settings = replace(mount.settings, pointing_model=MODEL_PIFINDER)
    mount.shared_state.location.return_value = None
    mount.shared_state.datetime.return_value = None
    learner = ModelLearner(kind == pointing_model.ALTAZ, 51.0)
    learner.kind, learner.driver_altaz = kind, reported == "ALTAZ"
    mount._learner = learner
    info = mount.mount_info()
    assert (info.mount_type, mount.mount_type()) == shown
    assert info.mount_type_measured
    rows = _rows(report_sections(_status(), info, ON, _location(), None, None, NOW))
    assert rows["Driver"]["Type from"] == "Plate solves"


def test_no_driver_values_without_a_connected_mount():
    mount = _indi(FULL_DRIVER)
    mount.state = MountControlPhases.MOUNT_UNKNOWN
    assert mount.mount_info() == MountInfo()


def _base() -> MountControlBase:
    mount = MountControlBase(Queue(), Queue(), Mock(spec=SharedStateObj))
    mount.notify = Mock()  # type: ignore[method-assign]
    return mount


def test_the_info_has_the_field_of_view():
    mount = _base()
    assert mount.mount_info().tfov_deg is None
    mount.tfov_deg = 0.7
    assert mount.mount_info().tfov_deg == 0.7


def test_the_info_is_read_once_a_second_and_written_when_it_changes():
    mount = _base()
    write = mount.shared_state.set_mount_info
    mount.publish_info(now=10.0)
    assert write.call_count == 1
    # Nothing changed: no write.
    mount.publish_info(now=10.0 + INFO_PERIOD_S)
    assert write.call_count == 1
    # A sync changes it, and the next read after INFO_PERIOD_S writes it.
    mount.mount_synced()
    mount.publish_info(now=10.0 + INFO_PERIOD_S + 0.1)
    assert write.call_count == 1
    mount.publish_info(now=10.0 + 2 * INFO_PERIOD_S)
    assert write.call_count == 2
    assert write.call_args.args[0].synced_at is not None


def test_the_fault_time_is_the_time_the_fault_came(monkeypatch):
    mount = _base()
    clock = [500.0]
    monkeypatch.setattr(
        "PiFinder.mount_client.control.time.monotonic", lambda: clock[0]
    )
    mount.publish_status()
    assert mount.mount_info().fault_at is None
    mount.warn("Mount not found")
    clock[0] = 510.0
    mount.publish_status()
    clock[0] = 520.0
    mount.publish_status()
    assert mount.mount_info().fault_at == 510.0


def test_the_uptime_counts_from_the_last_good_connect():
    mount = _base()
    mount._connected_at = NOW
    mount.state = MountControlPhases.MOUNT_TRACKING
    assert mount.mount_info().connected_at == NOW
    mount.state = MountControlPhases.MOUNT_INIT_TELESCOPE
    assert mount.mount_info().connected_at is None


def test_the_status_has_the_mount_position():
    mount = _base()
    mount.current_ra, mount.current_dec = 83.8, -5.4
    status = mount.mount_status(now=NOW)
    assert (status.ra_deg, status.dec_deg) == (83.8, -5.4)


def test_the_snapshot_slot():
    assert StateSnapshot().mount_info() is None
    info = MountInfo(driver="x")
    assert StateSnapshot({"mount_info": info}).mount_info() is info


def test_format_duration():
    assert format_duration(35) == "35s"
    assert format_duration(252) == "4m 12s"
    assert format_duration(3725) == "1h 02m"
    assert format_duration(-5) == "0s"


def _location():
    return Mock(lock=True, lat=50.0, lon=4.0)


def test_the_report_of_a_full_driver():
    info = _indi(FULL_DRIVER).mount_info()
    info = MountInfo(**{**info.__dict__, "synced_at": NOW - 310})
    status = _status(ra_deg=83.82, dec_deg=-5.39, distance_deg=0.5, slew_rate="16x")
    utc = datetime.datetime.fromtimestamp(NOW, datetime.timezone.utc)
    sections = report_sections(status, info, ON, _location(), utc, None, NOW)
    # The overview: one line per group.
    assert [(section.header, section.summary) for section in sections] == [
        ("Connection", "Connected"),
        ("Driver", "OnStepX"),
        ("Tracking", "Lunar"),
        ("Position", sections[3].summary),
        ("Point model", "Off"),
        ("Settings", ""),
    ]
    assert sections[3].summary.startswith("Alt ")
    rows = _rows(sections)
    assert rows["Connection"] == {
        "State": "Connected",
        "Uptime": "1h 02m",
        "Mount": "LX200 OnStep",
        "Link": "ttyACM0",
        "Baud": "9600",
    }
    assert rows["Driver"] == {
        "Driver": "indi_lx200_OnStep",
        "Version": "1.24",
        "Firmware": "OnStepX 10.24c",
        "FW date": "Mar 10 2025",
        "Type": "Equatorial",
        "Type from": "Driver",
    }
    assert rows["Tracking"] == {"State": "On", "Mode": "Lunar", "Pier side": "West"}
    position = rows["Position"]
    assert position["RA"] == "05h35m17s"
    assert position["Dec"] == "-05°23'24\""
    assert set(position) == {
        "RA",
        "Dec",
        "Alt",
        "Az",
        "To target",
        "Last sync",
        "Sync age",
    }
    assert position["To target"] == "30'"
    assert position["Sync age"] == "5m 10s"
    assert position["Last sync"] == datetime.datetime.fromtimestamp(
        NOW - 310, datetime.timezone.utc
    ).strftime("%H:%M:%S")
    assert rows["Settings"] == {
        "Min alt": "10°",
        "Max alt": "Off",
        "Mount limit": "Off",
        "Keep centred": "Off",
        "Mount sync": "On",
        "Point model": "Off",
        "Arrow rate": "16x",
    }


def test_a_driver_without_the_optional_properties_gives_fewer_lines():
    info = _indi(SMALL_DRIVER, "Telescope Simulator").mount_info()
    status = _status(model="Telescope Simulator", ra_deg=10.0, dec_deg=20.0)
    sections = report_sections(status, info, ON, None, None, None, NOW)
    rows = _rows(sections)
    # No link, no version, no firmware, no mount type, no tracking group,
    # no altitude without a location, no target and no sync.
    assert rows["Connection"] == {
        "State": "Connected",
        "Uptime": "1h 02m",
        "Mount": "Telescope Simulator",
    }
    assert rows["Driver"] == {"Driver": "Telescope Simulator"}
    assert "Tracking" not in rows
    assert set(rows["Position"]) == {"RA", "Dec"}
    assert "Arrow rate" not in rows["Settings"]
    assert all(value != "n/a" for section in rows.values() for value in section)


def test_the_report_of_a_mount_that_is_not_connected():
    status = _status("MOUNT_UNKNOWN", text="Not connected", error="Mount not found")
    info = MountInfo(fault_at=NOW - 60, driver="stale")
    sections = report_sections(status, info, ON, None, None, None, NOW)
    rows = _rows(sections)
    assert [section.header for section in sections] == [
        "Connection",
        "Settings",
        "Faults",
    ]
    assert rows["Connection"] == {"State": "Not connected", "Mount": "LX200 OnStep"}
    assert sections[-1].rows[-1] == ("", "Mount not found")
    assert "Time" in rows["Faults"]
    connecting = _status("MOUNT_INIT_TELESCOPE", text="Connecting")
    assert report_sections(connecting, None, ON, now=NOW)[0].rows[0] == (
        "State",
        "Connecting",
    )


def test_the_report_of_a_parked_mount():
    sections = report_sections(_status(parked=True), MountInfo(), ON, now=NOW)
    assert sections[0].rows[0] == ("State", "Parked")


def test_the_report_with_mount_control_off():
    assert report_sections(_status(), MountInfo(), MountSettings(), now=NOW) == [
        ("", "", [("Mount control off", "")])
    ]


def test_the_report_without_a_current_status():
    for status in (None, _status(updated=NOW - 60)):
        sections = report_sections(status, None, ON, now=NOW)
        assert sections[0] == ("", "", [("No mount status", "")])
        assert sections[1].header == "Settings"


def test_the_min_alt_off():
    settings = MountSettings(enabled=True, min_alt=MIN_ALT_OFF)
    rows = _rows(report_sections(_status(), None, settings, now=NOW))
    assert rows["Settings"]["Min alt"] == "Off"


def test_the_max_alt():
    settings = MountSettings(enabled=True, max_alt=70)
    rows = _rows(report_sections(_status(), None, settings, now=NOW))
    assert rows["Settings"]["Max alt"] == "70°"


def test_the_mount_limit_on():
    settings = MountSettings(enabled=True, limit_override=True)
    rows = _rows(report_sections(_status(), None, settings, now=NOW))
    assert rows["Settings"]["Mount limit"] == "On"


def test_the_lines_of_a_row():
    assert row_lines(("State", "Connected"), 20) == ["State      Connected"]
    assert row_lines(("Driver", "indi_lx200_OnStep"), 20) == [
        "Driver",
        "   indi_lx200_OnStep",
    ]
    assert row_lines(("", "Mount not found"), 20) == ["Mount not found"]
    assert row_lines(("Mount control off", ""), 20) == ["Mount control off"]


def _point_model(info=None, choice=MODEL_PIFINDER, build=None):
    """The summary and the rows of the point model group."""
    settings = MountSettings(enabled=True, pointing_model=choice)
    utc = datetime.datetime.fromtimestamp(NOW, datetime.timezone.utc)
    sections = report_sections(
        _status(build=build), info or MountInfo(), settings, None, utc, None, NOW
    )
    name = "PiFinder model" if choice == MODEL_PIFINDER else "OnStep model"
    section = next(s for s in sections if s.header == name)
    return section.summary, dict(section.rows)


@pytest.mark.parametrize(
    "state, text",
    [
        (MODEL_NONE, "Not built"),
        (MODEL_READY, "Ready"),
        (MODEL_LEARNING, "Learning"),
        (MODEL_NO_LOCATION, "No location"),
        (MODEL_UNSUPPORTED, "Mount has none"),
    ],
)
def test_the_state_of_the_point_model(state, text):
    summary, rows = _point_model(MountInfo(model_state=state))
    assert summary == rows["State"] == text


def test_the_last_point_of_the_pifinder_model():
    model = PointingModelInfo(6, 0.05, 1.2, -0.3, 0.1, NOW - 3725, 0.3 / 3600)
    info = MountInfo(model_state=MODEL_READY, pointing_model=model, first_slew_deg=0.25)
    summary, rows = _point_model(info)
    assert summary == "Ready"
    assert rows["Last point"] == "1h 02m"
    assert rows["Expected"] == "6'"
    assert rows["Tracking"] == '+0.30"/s'
    assert rows["First slew"] == "15'"
    assert "Mount moved" not in rows


def test_a_moved_mount_shows_the_angle_and_the_time():
    info = MountInfo(model_state=MODEL_READY, moved_at=NOW, moved_deg=5.23)
    _summary, rows = _point_model(info)
    assert rows["Mount moved"] == "5.2°"
    assert rows["Moved at"] == _clock(NOW, None)


def test_the_model_in_the_mount():
    mount = MountModelInfo(MODEL_READY, 7, 6, 0.5, -0.25, stored=False)
    info = MountInfo(model_state=MODEL_READY, mount_model=mount)
    summary, rows = _point_model(info, MODEL_MOUNT)
    assert summary == "Ready"
    assert rows == {
        "State": "Ready",
        "Points": "6",
        "Tilt alt": "+0.50°",
        "Tilt az": "-0.25°",
        "Stored": "Not yet",
    }


def test_the_mount_waits_for_points():
    info = MountInfo(
        model_state=MODEL_OPEN, mount_model=MountModelInfo(MODEL_OPEN, 3, 6)
    )
    summary, rows = _point_model(info, MODEL_MOUNT)
    assert summary == "Not complete"
    assert rows["Waits for"] == "3/6"


def test_a_running_and_a_failed_build():
    running = ModelBuild(BUILD_RUNNING, 3, 6, NOW + 60, 2)
    summary, rows = _point_model(build=running)
    assert summary == rows["Building"] == "3/6"
    assert "Last build" not in rows
    failed = ModelBuild(BUILD_FAILED, solved=2, ended_at=NOW, reason="Too few solves")
    _summary, rows = _point_model(build=failed)
    assert rows["Last build"] == "Failed"
    assert rows["Reason"] == "Too few solves"
    assert rows["Solved"] == "2"
    assert "Ended" in rows


def test_a_long_fault_wraps():
    assert row_lines(("", "The mount refused the goto"), 12) == [
        "The mount",
        "refused the",
        "goto",
    ]
