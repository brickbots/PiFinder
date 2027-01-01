"""Request-level tests of the Mount web page: the park buttons and the
altitude limit fields."""

import queue
import re
import time

import pytest

from PiFinder import config, utils
from PiFinder.app.handlers.ui_commands import MOUNT_UI_COMMANDS
from PiFinder import server as server_module
from PiFinder.types.mount import MountInfo, MountStatus

pytestmark = pytest.mark.unit


@pytest.fixture
def mount_client(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    # The config file of the test, not the one of the user.
    monkeypatch.setattr(utils, "data_dir", tmp_path)
    server = server_module.Server()
    server.app.testing = True
    client = server.app.test_client()
    with client.session_transaction() as session:
        session["authenticated"] = True
    return server, client


def _status(parked: bool) -> MountStatus:
    return MountStatus(
        "MOUNT_STOPPED",
        "Stopped",
        None,
        0.25,
        "SAL-33",
        time.monotonic(),
        parked=parked,
    )


def _queued(server) -> list:
    items = []
    while True:
        try:
            items.append(server.ui_queue.get(timeout=0.5))
        except queue.Empty:
            return items


def test_park_and_unpark_go_through_the_main_process(mount_client):
    server, client = mount_client
    assert client.post("/mount/park").status_code == 200
    assert client.post("/mount/unpark").status_code == 200
    commands = _queued(server)
    assert commands == ["mount_park", "mount_unpark"]
    # The main process sends them to the mount process.
    assert [MOUNT_UI_COMMANDS[c] for c in commands] == ["park", "unpark"]


@pytest.mark.parametrize(
    "parked, button, other",
    [(False, "mount_park", "mount_unpark"), (True, "mount_unpark", "mount_park")],
)
def test_the_page_shows_park_or_unpark_with_a_confirm(
    mount_client, parked, button, other
):
    server, client = mount_client
    server.shared_state.mount_status = lambda: _status(parked)
    html = client.get("/mount").get_data(as_text=True)
    assert f'id="{button}"' in html
    assert f'id="{other}"' not in html
    assert "return confirm(" in html


def test_no_park_button_without_a_connected_mount(mount_client):
    _server, client = mount_client
    html = client.get("/mount").get_data(as_text=True)
    assert 'id="mount_park"' not in html
    assert 'id="mount_unpark"' not in html


def test_the_page_has_the_limit_fields(mount_client):
    _server, client = mount_client
    html = client.get("/mount").get_data(as_text=True)
    assert 'name="min_alt"' in html
    assert 'name="max_alt"' in html
    assert re.search(r'id="min_alt" min="0" max="90" step="1".* value="0"', html)
    # Off is an empty field.
    assert re.search(r'id="max_alt" min="0" max="90" step="1".* value=""', html)
    assert 'name="limit_override"' in html
    assert '<option value="auto">' in html


def test_the_page_has_the_tracking_checkbox_on_by_default(mount_client):
    _server, client = mount_client
    html = client.get("/mount").get_data(as_text=True)
    assert 'name="tracking" id="tracking" checked' in html


def _report(html: str) -> str:
    start = html.index('id="mount_report"')
    return html[start : html.index('id="mount_report_all"', start)]


def test_the_status_table_says_when_mount_control_is_off(mount_client):
    _server, client = mount_client
    report = _report(client.get("/mount").get_data(as_text=True))
    assert "Mount control off" in report
    assert "<details" not in report


def test_the_status_table_shows_the_report(mount_client):
    server, client = mount_client
    config.Config().set_option("mount_control", True)
    now = time.monotonic()
    server.shared_state.mount_status = lambda: MountStatus(
        "MOUNT_TRACKING",
        "Tracking",
        None,
        0.25,
        "LX200 OnStep",
        now,
        ra_deg=83.8,
        dec_deg=-5.4,
    )
    server.shared_state.mount_info = lambda: MountInfo(
        connected_at=now - 75,
        driver="indi_lx200_OnStep",
        tracking=False,
        pier_side="PIER_EAST",
    )
    report = _report(client.get("/mount").get_data(as_text=True))
    for text in (
        "<details><summary><b>Connection</b> Connected</summary>",
        "<td>Uptime</td><td>1m 15s</td>",
        "<td>Driver</td><td>indi_lx200_OnStep</td>",
        "<td>Pier side</td><td>East</td>",
        "<td>RA</td><td>05h35m12s</td>",
    ):
        assert text in report, text
    # The values that the driver does not have give no row.
    for label in ("Version", "Firmware", "Link", "Baud", "Mode", "Alt", "Faults"):
        assert f"<td>{label}</td>" not in report and f"<b>{label}</b>" not in report


def test_the_page_asks_for_a_missing_setup(mount_client):
    _server, client = mount_client
    cfg = config.Config()
    cfg.set_option("mount_control", True)
    cfg.set_option("mount_control_model", "LX200 OnStep")
    html = client.get("/mount").get_data(as_text=True)
    assert 'id="mount_type_missing"' in html
    # No answer is selected.
    assert re.search(r'id="setup_altaz" *(checked)?/>', html).group(1) is None
    assert re.search(r'id="setup_equatorial" *(checked)?/>', html).group(1) is None
    # Alt/Az is the default of the Push-To numbers, which is not an answer.
    assert cfg.get_option("mount_type") == "Alt/Az"
    config.Config().set_option("mount_type_answered", True)
    html = client.get("/mount").get_data(as_text=True)
    assert 'id="mount_type_missing"' not in html
    assert re.search(r'id="setup_altaz" *(checked)?/>', html).group(1) == "checked"
