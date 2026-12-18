"""Request-level tests of the Dev pages: the sky simulator page and its
API."""

import queue
import time

import pytest

from PiFinder import main, sky_sim, utils
from PiFinder import server as server_module
from PiFinder.types.mount import MountStatus

pytestmark = pytest.mark.unit


@pytest.fixture
def dev_client(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(utils, "data_dir", tmp_path)
    monkeypatch.setattr(sky_sim, "USER_SCENARIO_DIR", tmp_path / "sky_sim")
    server = server_module.Server()
    server.app.testing = True
    client = server.app.test_client()
    with client.session_transaction() as session:
        session["authenticated"] = True
    return server, client


def _queued(server) -> list:
    items = []
    while True:
        try:
            items.append(server.ui_queue.get(timeout=0.5))
        except queue.Empty:
            return items


def test_the_page_and_the_menu(dev_client):
    _server, client = dev_client
    page = client.get("/dev/skysim")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert 'id="sky-map"' in html
    assert 'href="/dev/skysim"' in html
    assert "/js/skysim.js" in html


def test_the_page_needs_a_login(dev_client):
    _server, client = dev_client
    with client.session_transaction() as session:
        session.clear()
    assert client.get("/dev/skysim").status_code == 302
    assert client.post("/dev/skysim/api/stop").status_code == 302


def test_the_sky_map_data(dev_client):
    _server, client = dev_client
    sky = client.get("/dev/api/sky").get_json()
    assert len(sky["stars"]) > 1000
    assert len(sky["lines"]) > 500
    assert len(sky["messier"]) == 110
    vega = [n for n in sky["named"] if n[2] == "Vega"][0]
    assert vega[0] == pytest.approx(279.2, abs=0.2)
    assert vega[1] == pytest.approx(38.8, abs=0.2)


def test_start_and_stop_go_through_the_main_process(dev_client):
    server, client = dev_client
    assert (
        client.post("/dev/skysim/api/start", json={"name": "tour_summer"}).status_code
        == 200
    )
    point = {"source": "fixed_radec", "ra_deg": 83.8, "dec_deg": -5.4}
    assert (
        client.post(
            "/dev/skysim/api/start", json={"name": "point", "settings": point}
        ).status_code
        == 200
    )
    assert client.post("/dev/skysim/api/stop").status_code == 200
    assert _queued(server) == [
        ("sky_sim_start", {"name": "tour_summer"}),
        ("sky_sim_start", {"name": "point", "settings": point}),
        ("sky_sim_stop", None),
    ]


@pytest.mark.parametrize(
    "body",
    [
        {"name": "no_such_tour"},
        {"name": "point", "settings": {"source": "fixed_radec"}},
        {"name": "point", "settings": {"source": "warp"}},
        ["not", "an", "object"],
    ],
)
def test_a_bad_start_is_refused(dev_client, body):
    server, client = dev_client
    response = client.post("/dev/skysim/api/start", json=body)
    assert response.status_code == 400
    assert response.get_json()["error"]
    assert _queued(server) == []


def test_save_list_and_delete_a_tour(dev_client):
    _server, client = dev_client
    path = {
        "source": "path",
        "path": [{"t": 0, "ra": 1.0, "dec": 2.0}, {"t": 5, "ra": 3.0, "dec": 2.0}],
    }
    assert (
        client.post(
            "/dev/skysim/api/tours", json={"name": "web_tour", "settings": path}
        ).status_code
        == 200
    )
    refused = client.post(
        "/dev/skysim/api/tours", json={"name": "clouds", "settings": path}
    )
    assert refused.status_code == 400
    tours = client.get("/dev/skysim/api/tours").get_json()
    assert [t["name"] for t in tours if t["saved"]] == ["web_tour"]
    assert client.delete("/dev/skysim/api/tours/web_tour").status_code == 200
    assert client.delete("/dev/skysim/api/tours/web_tour").status_code == 404


def test_the_state_without_a_simulator(dev_client):
    _server, client = dev_client
    state = client.get("/dev/skysim/api/state").get_json()
    assert state["sim"] is None
    assert state["pointing"] is None
    assert state["utc"]


def _connected_mount(server, parked=False):
    status = MountStatus(
        "MOUNT_STOPPED",
        "Stopped",
        None,
        0.25,
        "SAL-33",
        time.time(),
        parked=parked,
    )
    server.shared_state.mount_status = lambda: status


def test_a_goto_needs_a_connected_mount(dev_client):
    server, client = dev_client
    response = client.post("/dev/skysim/api/goto", json={"ra": 83.8, "dec": -5.4})
    assert response.status_code == 409
    assert _queued(server) == []


@pytest.mark.parametrize(
    "body", [{"ra": 83.8}, {"ra": "x", "dec": 1}, {"ra": 400, "dec": 0}, [1, 2]]
)
def test_a_bad_goto_is_refused(dev_client, body):
    server, client = dev_client
    _connected_mount(server)
    assert client.post("/dev/skysim/api/goto", json=body).status_code == 400
    assert _queued(server) == []


def test_goto_and_stop_go_through_the_main_process(dev_client):
    server, client = dev_client
    _connected_mount(server)
    goto = client.post("/dev/skysim/api/goto", json={"ra": 83.8, "dec": -5.4})
    assert goto.status_code == 200
    assert client.post("/dev/skysim/api/mount_stop").status_code == 200
    assert _queued(server) == [
        ("mount_goto", {"ra": 83.8, "dec": -5.4}),
        ("mount_stop", None),
    ]
    state = client.get("/dev/skysim/api/state").get_json()
    assert state["mount"]["connected"] is True


def test_main_sends_the_page_commands_on():
    integrator_queue, mount_queue = queue.Queue(), queue.Queue()
    for command in [
        ("sky_sim_start", {"name": "clouds"}),
        ("mount_goto", {"ra": 83.8, "dec": -5.4}),
        ("mount_stop", None),
        ("unknown", None),
    ]:
        main.forward_dev_command(command, integrator_queue, mount_queue)
    assert integrator_queue.get_nowait() == ("sky_sim_start", {"name": "clouds"})
    assert integrator_queue.empty()
    assert mount_queue.get_nowait() == {
        "type": "goto_target",
        "ra": 83.8,
        "dec": -5.4,
        "epoch": "J2000",
    }
    assert mount_queue.get_nowait() == {"type": "stop_movement"}
    assert mount_queue.empty()
