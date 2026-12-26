"""The position of the observer stays out of the log (PiFinder.location_log)."""

import ast
import asyncio
import logging
from pathlib import Path
from queue import Queue
from unittest.mock import MagicMock

import pytest

# Installs the _() gettext builtin the UI modules rely on; must precede ui imports.
import PiFinder.i18n  # noqa: F401
from PiFinder import gps_ubx, location_log, multiproclogging
from PiFinder.telescope_server import lx200
from PiFinder.ui import callbacks

pytestmark = pytest.mark.unit

FIX = {
    "class": "NAV-PVT",
    "mode": 3,
    "lat": 51.4321,
    "lon": 4.8765,
    "altHAE": 63.21,
    "hMSL": 18.21,
    "hAcc": 2.5,
    "vAcc": 4.5,
    "numSV": 9,
}
POSITION = ("51.4321", "4.8765", "63.21", "18.21")


@pytest.fixture
def records():
    """The records of the location file."""
    result: list = []
    handler = logging.Handler()
    handler.emit = lambda record: result.append(record.getMessage())  # type: ignore
    saved = location_log.location_logger.handlers
    location_log.location_logger.handlers = [handler]
    yield result
    location_log.location_logger.handlers = saved


def log_text(caplog) -> str:
    """The text of the log. caplog also gets the records of the location
    file, because pytest adds its handler to loggers that do not propagate."""
    return "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name != location_log.LOGGER_NAME
    )


def test_quality_keeps_only_known_fields():
    msg = {
        "class": "SKY",
        "hdop": 1.1,
        "ecefx": 3950000.0,
        "newField": 1,
        "satellites": [{"PRN": 5, "ss": 40, "used": True, "el": 30, "az": 120}],
    }
    assert location_log.quality(msg) == {
        "class": "SKY",
        "hdop": 1.1,
        "satellites": [{"PRN": 5, "ss": 40, "used": True}],
    }


def test_quality_leaves_out_the_name_of_a_saved_location():
    assert location_log.quality({"source": "CONFIG: Home"}) == {"source": "CONFIG"}


def test_the_level_of_the_logger_decides_for_both_files(records, caplog):
    logger = logging.getLogger("test_location_log")
    logger.setLevel(logging.INFO)
    location_log.log_position(logger, logging.DEBUG, "fix", FIX)
    assert records == [] and caplog.text == ""


def test_a_gps_fix_logs_the_accuracy_but_not_the_position(records, caplog):
    async def messages():
        yield FIX

    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.DEBUG, logger="GPS.parser")
    asyncio.run(
        gps_ubx.process_messages(
            messages, Queue(), Queue(), {"error_2d": 999, "error_3d": 999}
        )
    )
    log = log_text(caplog)
    assert "'hAcc': 2.5" in log and "'numSV': 9" in log
    assert not any(text in log for text in POSITION)
    assert len(records) == 1 and "51.4321" in records[0]


def test_a_manual_location_is_not_in_the_log(records, caplog):
    caplog.set_level(logging.DEBUG)
    ui_module = MagicMock()
    ui_module.item_definition = {"lat": 51.4321, "lon": 4.8765, "alt": 63.21}
    callbacks.set_location(ui_module)
    log = log_text(caplog)
    assert "MANUAL" in log
    assert not any(text in log for text in POSITION)
    assert "51.4321" in records[0]


@pytest.mark.parametrize(
    "text, expected",
    [
        (
            "Site location updated to Lat 51:25:00 - Long 4:52:00",
            "Site location updated to Lat ...",
        ),
        (
            "Observer location updated: Latitude -51.4",
            "Observer location updated: Latitude ...",
        ),
        ("Mount longitude 4.8 latitude 51.4", "Mount longitude ..."),
        (
            "Slewing to RA: 5:35:17 - DEC: -5:23:28",
            "Slewing to RA: 5:35:17 - DEC: -5:23:28",
        ),
        ("Site location updated", "Site location updated"),
    ],
)
def test_a_driver_text_has_no_site_in_the_log(text, expected):
    assert location_log.without_site(text) == expected


def test_a_position_alone_gives_only_the_text_in_the_log(records, caplog):
    logger = logging.getLogger("test_location_log")
    logger.setLevel(logging.INFO)
    location_log.log_position(logger, logging.INFO, "Goto refused", {"alt": 9.5})
    assert log_text(caplog) == "Goto refused"
    assert records == ["Goto refused: {'alt': 9.5}"]


def test_the_site_of_a_planetarium_app_has_no_value_in_the_log():
    text = lx200._SITE_VALUE_PATTERN.sub(r"\1...", "#:St+51*25#:Sg355*07#:GR#")
    assert text == "#:St...#:Sg...#:GR#"


def test_the_sink_writes_the_position_to_its_own_file(tmp_path):
    log_file = tmp_path / "pifinder.log"
    script_log = multiproclogging.MultiprocLogging(out_file=log_file)
    queue = script_log.get_queue()
    root = logging.getLogger()
    saved = (root.level, root.handlers[:], location_log.location_logger.handlers)
    try:
        script_log.start(queue)
        logger = logging.getLogger("GPS")
        logger.setLevel(logging.DEBUG)
        location_log.log_position(logger, logging.INFO, "fix", FIX)
        script_log.join()
    finally:
        logging.getLogger("GPS").setLevel(logging.NOTSET)
        root.setLevel(saved[0])
        root.handlers[:] = saved[1]
        location_log.location_logger.handlers = saved[2]
    log = log_file.read_text()
    assert "'hAcc': 2.5" in log
    assert not any(text in log for text in POSITION)
    assert "51.4321" in (tmp_path / location_log.FILE_NAME).read_text()


# Names that hold a position. A log call must not use them. The altitude and
# the azimuth of a target give the position, together with its RA and Dec.
_POSITION_NAMES = {"lat", "lon", "latitude", "longitude", "ecefX", "ecefY", "ecefZ"}
_POSITION_NAMES |= {"alt", "az", "altitude", "azimuth", "observer_lat"}
_LOG_METHODS = set("debug info warning error exception critical log write".split())


def _position_in_log_calls(source: str) -> list:
    """The lines of the log, print and console calls that use a position."""
    lines = []
    for call in ast.walk(ast.parse(source)):
        if not isinstance(call, ast.Call):
            continue
        func = call.func
        if isinstance(func, ast.Attribute):
            owner = ast.unparse(func.value)
            is_log = func.attr in _LOG_METHODS and (
                "log" in owner.lower() or owner.endswith("console")
            )
        else:
            is_log = isinstance(func, ast.Name) and func.id == "print"
        if not is_log:
            continue
        for arg in call.args:
            for node in ast.walk(arg):
                name = getattr(node, "attr", getattr(node, "id", None))
                if name in _POSITION_NAMES:
                    lines.append(call.lineno)
    return lines


def test_the_scan_finds_a_position_in_a_log_call():
    assert _position_in_log_calls('logger.info(f"at {loc.lat}")\nprint(lon)') == [1, 2]


def test_no_log_call_uses_a_position():
    package = Path(location_log.__file__).parent
    found = [
        f"{path.relative_to(package)}:{line}"
        for path in package.rglob("*.py")
        for line in _position_in_log_calls(path.read_text())
    ]
    assert found == []
