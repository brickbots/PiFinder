"""Request-level tests of the Mount web page: the park buttons and the
altitude limit fields."""

import queue
import time

import pytest

from PiFinder import main
from PiFinder import server as server_module
from PiFinder.types.mount import MountStatus

pytestmark = pytest.mark.unit


@pytest.fixture
def mount_client(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    server = server_module.Server()
    server.app.testing = True
    client = server.app.test_client()
    with client.session_transaction() as session:
        session["authenticated"] = True
    return server, client


def _status(parked: bool) -> MountStatus:
    return MountStatus(
        "MOUNT_STOPPED", "Stopped", None, 0.25, "SAL-33", time.time(), parked=parked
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
    assert [main.MOUNT_UI_COMMANDS[c] for c in commands] == ["park", "unpark"]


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
    assert '<option value="0" selected>' in html
    assert 'name="limit_override"' in html
    assert '<option value="auto">' in html


def test_the_page_has_the_tracking_checkbox_on_by_default(mount_client):
    _server, client = mount_client
    html = client.get("/mount").get_data(as_text=True)
    assert 'name="tracking" id="tracking" checked' in html
