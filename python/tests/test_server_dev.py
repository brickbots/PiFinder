"""Request-level tests of the Dev pages: the sky simulator page and its
API."""

import json
import queue
import time

import pytest

from PiFinder import sky_sim, utils
from PiFinder import server as server_module
from PiFinder.app.handlers.sky_sim_tour import select_tour_object
from PiFinder.app.handlers.ui_commands import forward_dev_command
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
        client.post("/dev/skysim/api/start", json={"name": "clouds"}).status_code == 200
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
        ("sky_sim_start", {"name": "clouds"}),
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
    points = [{"ra": 1.0, "dec": 2.0}, {"ra": 3.0, "dec": 2.0}]
    saved = client.post(
        "/dev/skysim/api/tours", json={"name": "web_tour", "objects": points}
    )
    assert saved.status_code == 200
    refused = client.post(
        "/dev/skysim/api/tours", json={"name": "clouds", "objects": points}
    )
    assert refused.status_code == 400
    tours = client.get("/dev/skysim/api/tours").get_json()
    assert [t["id"] for t in tours if t["deletable"]] == ["sky_sim:web_tour.pifinder"]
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
        time.monotonic(),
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
        forward_dev_command(command, integrator_queue, mount_queue)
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


def test_the_list_tours_have_their_objects(dev_client):
    _server, client = dev_client
    tours = client.get("/dev/skysim/api/tours").get_json()
    summer = [t for t in tours if t.get("id") == "repo:tour_summer.pifinder"][0]
    assert summer["kind"] == "tour"
    assert not summer["deletable"]
    names = [obj["name"] for obj in summer["objects"]]
    assert names == ["Vega", "M 57", "M 13", "M 92", "Albireo", "M 27"]
    ring = summer["objects"][1]
    assert ring["ra"] == pytest.approx(283.4, abs=0.1)
    assert ring["dec"] == pytest.approx(33.0, abs=0.1)


def test_an_observing_list_of_the_user_is_a_tour(dev_client, tmp_path):
    _server, client = dev_client
    folder = tmp_path / "obslists" / "lists"
    folder.mkdir(parents=True)
    (folder / "mine.pifinder").write_text(
        '{"version": 1, "name": "Mine", "objects": ['
        '{"catalog_code": "M", "sequence": 31}, '
        '{"catalog_code": "M", "sequence": 9999}]}'
    )
    tours = client.get("/dev/skysim/api/tours").get_json()
    mine = [t for t in tours if t.get("id") == "obslists:lists/mine.pifinder"][0]
    assert mine["origin"] == "obslists"
    # An observing list of the user is never deleted from this page.
    assert not mine["deletable"]
    # M 9999 has no position: it is not on the path.
    assert [obj["name"] for obj in mine["objects"]] == ["M 31"]


def test_a_list_tour_loads_the_list_and_starts_the_path(dev_client):
    server, client = dev_client
    response = client.post(
        "/dev/skysim/api/start_tour",
        json={
            "tour": "repo:tour_winter.pifinder",
            "settings": {"noise_arcsec": 5},
            "dwell_s": 10,
            "slew_deg_s": 2,
        },
    )
    assert response.status_code == 200
    (load, path_file), (start, argument) = _queued(server)
    assert load == "load_obslist"
    assert path_file.endswith("sky_sim/tour_winter.pifinder")
    assert start == "sky_sim_start"
    settings = argument["settings"]
    assert settings["source"] == "path"
    assert settings["noise_arcsec"] == 5
    path = settings["path"]
    # Two waypoints per object: arrive, and leave after the stop.
    assert len(path) == 10
    assert path[1]["t"] - path[0]["t"] == pytest.approx(10)
    # M42 to Betelgeuse is about 14 degrees: 7 s at 2 degrees per second.
    assert path[2]["t"] - path[1]["t"] == pytest.approx(7.0, abs=0.5)


@pytest.mark.parametrize(
    "list_id",
    ["repo:nothing.pifinder", "repo:clouds.json", "obslists:../x.pifinder"],
)
def test_an_unknown_tour_is_refused(dev_client, list_id):
    server, client = dev_client
    response = client.post("/dev/skysim/api/start_tour", json={"tour": list_id})
    assert response.status_code == 400
    assert _queued(server) == []


def test_the_state_has_the_running_path(dev_client):
    server, client = dev_client
    client.post(
        "/dev/skysim/api/start_tour", json={"tour": "repo:tour_summer.pifinder"}
    )
    server.shared_state.sky_sim = lambda: {
        "name": "tour_summer",
        "source": "path",
        "started": time.monotonic(),
    }
    run = client.get("/dev/skysim/api/state").get_json()["run"]
    assert run["settings"]["source"] == "path"
    assert [p["name"] for p in run["settings"]["path"][:3]] == ["Vega", "Vega", "M 57"]
    # A run of the --sky-sim option: the tour with the default timing.
    server.shared_state.sky_sim = lambda: {
        "name": "tracking_m31",
        "source": "path",
        "started": time.monotonic(),
    }
    run = client.get("/dev/skysim/api/state").get_json()["run"]
    assert run["settings"]["path"][0]["name"] == "M 31"
    # A scenario: its file.
    server.shared_state.sky_sim = lambda: {
        "name": "dobsonian",
        "source": "fixed_altaz",
        "started": time.monotonic(),
    }
    run = client.get("/dev/skysim/api/state").get_json()["run"]
    assert run["settings"]["alt_deg"] == 45.0


def test_a_scenario_can_run_without_tracking(dev_client):
    server, client = dev_client
    response = client.post(
        "/dev/skysim/api/start", json={"name": "clouds", "tracking": False}
    )
    assert response.status_code == 200
    ((_name, argument),) = _queued(server)
    assert argument["settings"]["tracking"] is False
    assert argument["settings"]["events"]


def test_the_list_path_has_the_object_names(dev_client):
    server, client = dev_client
    client.post(
        "/dev/skysim/api/start_tour",
        json={
            "tour": "repo:tour_summer.pifinder",
            "settings": {"select_objects": True, "tracking": False},
        },
    )
    _load, (_start, argument) = _queued(server)
    settings = argument["settings"]
    assert settings["select_objects"] is True
    assert settings["tracking"] is False
    assert [p["name"] for p in settings["path"][:3]] == ["Vega", "Vega", "M 57"]


class _Object:
    def __init__(self, name, ra, dec):
        self.display_name, self.ra, self.dec = name, ra, dec


class _UIState:
    def __init__(self, objects):
        self.objects = objects

    def observing_list(self):
        return self.objects


class _Screen:
    def __init__(self, item_definition):
        self.item_definition = item_definition


class _MenuManager:
    def __init__(self):
        self.stack = [_Screen({"label": "obs_list"})]

    def add_to_stack(self, item):
        self.stack.append(_Screen(item))

    def remove_from_stack(self):
        self.stack.pop()


def test_main_opens_the_tour_object_with_the_tour_list():
    m57, m13 = _Object("M 57", 283.4, 33.03), _Object("M 13", 250.42, 36.46)
    ui_state = _UIState([m57, m13])
    menu = _MenuManager()
    assert select_tour_object(
        {"name": "M 57", "ra": 283.396, "dec": 33.029}, ui_state, menu
    )
    assert select_tour_object(
        {"name": "M 13", "ra": 250.4235, "dec": 36.4613}, ui_state, menu
    )
    # The second object screen replaces the first one.
    assert len(menu.stack) == 2
    item = menu.stack[-1].item_definition
    assert item["object"] is m13
    assert item["object_index"] == 1
    # Next and Prev of the mount page walk the tour list.
    assert item["object_list"] == [m57, m13]
    far = {"name": "Vega", "ra": 279.23, "dec": 38.78}
    assert not select_tour_object(far, ui_state, menu)
    assert len(menu.stack) == 2


def test_the_page_switches_win_over_the_sim_file(dev_client):
    server, client = dev_client
    response = client.post(
        "/dev/skysim/api/start_tour",
        json={
            "tour": "repo:pushto_m13.pifinder",
            "settings": {"tracking": False, "noise_arcsec": 50},
            "slew_deg_s": 0.5,
        },
    )
    assert response.status_code == 200
    _load, (_start, argument) = _queued(server)
    settings = argument["settings"]
    assert settings["tracking"] is False
    # The "sky_sim" settings of the tour win over the other values of the page.
    assert settings["noise_arcsec"] == 10
    assert settings["path"][2]["t"] - settings["path"][1]["t"] == pytest.approx(
        7.5, abs=0.3
    )


def test_a_saved_trajectory_keeps_its_timing(dev_client, tmp_path):
    _server, client = dev_client
    response = client.post(
        "/dev/skysim/api/tours",
        json={
            "name": "timed",
            "objects": [{"ra": 1.0, "dec": 2.0}, {"ra": 3.0, "dec": 2.0}],
            "sky_sim": {"slew_deg_s": 0.5, "dwell_s": 2},
        },
    )
    assert response.status_code == 200
    saved = json.loads((tmp_path / "sky_sim" / "timed.pifinder").read_text())
    assert saved["sky_sim"] == {"slew_deg_s": 0.5, "dwell_s": 2}
