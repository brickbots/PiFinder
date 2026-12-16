"""The Network page of the web interface: access point and WiFi country."""

import pytest

from PiFinder import server as server_module
from PiFinder import sys_utils_fake


class RecordingNetwork(sys_utils_fake.Network):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.passphrase = "secret-pass-word"
        self.ap_ok = True
        self.scan = sys_utils_fake.Network.get_last_scan(self)
        self.saved = []

    def get_last_scan(self):
        return self.scan

    def get_wifi_networks(self):
        return self.saved

    def get_ap_passphrase(self):
        return self.passphrase

    def set_access_point(self, ap_name, passphrase=None, reactivate=True):
        self.calls.append(("ap", ap_name, passphrase, reactivate))
        return self.ap_ok

    def set_wifi_country(self, country):
        self.calls.append(("country", country))
        return True

    def set_wifi_mode(self, mode):
        self.calls.append(("mode", mode))

    def set_host_name(self, hostname):
        self.calls.append(("host", hostname))

    def add_wifi_network(self, ssid, key_mgmt, psk=None):
        self.calls.append(("add", ssid, key_mgmt, psk))


@pytest.fixture
def web():
    server = server_module.Server()
    server.network = RecordingNetwork()
    server.app.testing = True
    client = server.app.test_client()
    with client.session_transaction() as session:
        session["authenticated"] = True
    return client, server.network


def form(**overrides):
    values = {
        "wifi_mode": "AP",
        "ap_name": "Dob",
        "ap_password": "",
        "wifi_country": "",
        "host_name": "pifinder",
    }
    values.update(overrides)
    return values


@pytest.mark.unit
def test_the_page_does_not_contain_the_passphrase(web):
    client, network = web
    page = client.get("/network").get_data(as_text=True)
    assert network.passphrase not in page
    assert 'name="ap_password"' in page


@pytest.mark.unit
def test_an_empty_password_keeps_the_old_one(web):
    client, network = web
    client.post("/network/update", data=form())
    assert ("ap", "Dob", None, True) in network.calls


@pytest.mark.unit
def test_the_access_point_is_set_before_the_mode(web):
    client, network = web
    client.post(
        "/network/update", data=form(ap_password="new pass#;", wifi_country="BE")
    )
    assert network.calls == [
        ("country", "BE"),
        ("ap", "Dob", "new pass#;", True),
        ("mode", "AP"),
        ("host", "pifinder"),
    ]


@pytest.mark.unit
def test_switching_to_client_does_not_reactivate_ap(web):
    client, network = web
    client.post(
        "/network/update",
        data=form(wifi_mode="Client", ap_name="Dob", ap_password="new pass#;"),
    )
    assert ("ap", "Dob", "new pass#;", False) in network.calls
    assert ("mode", "Client") in network.calls


@pytest.mark.unit
@pytest.mark.parametrize(
    "values",
    [
        {"ap_password": "short"},
        {"ap_password": "x" * 64},
        {"ap_password": "pässword1"},
        {"ap_password": "password\nssid=evil"},
        {"ap_name": ""},
        {"ap_name": "x" * 33},
        {"ap_name": "a\nb"},
        {"wifi_country": "XX"},
    ],
)
def test_a_wrong_value_changes_nothing(web, values):
    client, network = web
    response = client.post("/network/update", data=form(**values))
    assert network.calls == []
    assert 'id="network_error"' in response.get_data(as_text=True)


@pytest.mark.unit
def test_a_failed_access_point_change_shows_an_error(web):
    client, network = web
    network.ap_ok = False
    response = client.post("/network/update", data=form())
    assert ("mode", "AP") not in network.calls
    assert 'id="network_error"' in response.get_data(as_text=True)


@pytest.mark.unit
def test_the_add_form_lists_the_seen_networks(web):
    client, network = web
    network.saved = [{"id": 0, "ssid": "Home", "key_mgmt": "WPA-PSK"}]
    page = client.get("/network?add_new=1").get_data(as_text=True)
    assert 'data-ssid="Home" data-password="1"' in page
    assert 'data-ssid="Cafe Guest" data-password="0"' in page
    assert page.index("Home") < page.index("Cafe Guest")
    assert "(Saved)" in page
    assert "Last scan: 2 min ago" in page


@pytest.mark.unit
def test_without_a_scan_the_user_types_the_name(web):
    client, network = web
    network.scan = None
    page = client.get("/network?add_new=1").get_data(as_text=True)
    assert "seen-network" not in page.split("<script>")[0]
    assert "has not seen any networks" in page


@pytest.mark.unit
def test_the_add_form_opens_without_saved_networks(web):
    client, network = web
    assert 'id="new_network_form"' in client.get("/network").get_data(as_text=True)
    network.saved = [{"id": 0, "ssid": "Home", "key_mgmt": "WPA-PSK"}]
    assert 'id="new_network_form"' not in client.get("/network").get_data(as_text=True)


@pytest.mark.unit
def test_a_network_name_is_escaped(web):
    client, network = web
    # Any neighbour can choose the name of a network.
    network.scan = {
        "time": network.scan["time"],
        "networks": [
            {"ssid": '"><script>x()</script>', "signal": 50, "password": False}
        ],
    }
    page = client.get("/network?add_new=1").get_data(as_text=True)
    assert "<script>x()" not in page
    assert 'data-ssid="&#34;&gt;&lt;script&gt;x()&lt;/script&gt;"' in page


@pytest.mark.unit
def test_add_network_saves_wpa_and_open_networks(web):
    client, network = web
    resp = client.post("/network/add", data={"ssid": "Home", "psk": "password123"})
    assert resp.status_code == 302
    assert ("add", "Home", "WPA-PSK", "password123") in network.calls

    network.calls.clear()
    resp = client.post("/network/add", data={"ssid": "Cafe", "psk": ""})
    assert resp.status_code == 302
    assert ("add", "Cafe", "NONE", "") in network.calls

    # Missing psk field must not crash and saves as open network.
    network.calls.clear()
    resp = client.post("/network/add", data={"ssid": "Airport"})
    assert resp.status_code == 302
    assert ("add", "Airport", "NONE", "") in network.calls


@pytest.mark.unit
@pytest.mark.parametrize(
    "data",
    [
        {"ssid": "", "psk": "password123"},
        {"ssid": "   ", "psk": "password123"},
        {"psk": "password123"},
        {"ssid": "x" * 33, "psk": "password123"},
        {"ssid": "Home\nEvil", "psk": "password123"},
        {"ssid": "Home", "psk": "short"},
        {"ssid": "Home", "psk": "1234567"},
        {"ssid": "Home", "psk": "x" * 64},
        {"ssid": "Home", "psk": "pässword1"},
        {"ssid": "Home", "psk": "pass\nword1"},
    ],
)
def test_add_network_rejects_invalid_ssid_or_password(web, data):
    client, network = web
    network.saved = [{"id": 0, "ssid": "Home", "key_mgmt": "WPA-PSK"}]
    resp = client.post("/network/add", data=data)
    assert resp.status_code == 200
    assert network.calls == []
    page = resp.get_data(as_text=True)
    assert 'id="network_error"' in page
    assert 'id="new_network_form"' in page


@pytest.mark.unit
def test_cancel_button_hidden_without_saved_networks(web):
    client, network = web
    page = client.get("/network").get_data(as_text=True)
    assert 'href="/network" class="btn modal-trigger"' not in page

    network.saved = [{"id": 0, "ssid": "Home", "key_mgmt": "WPA-PSK"}]
    page = client.get("/network?add_new=1").get_data(as_text=True)
    assert 'href="/network" class="btn modal-trigger"' in page


@pytest.mark.unit
def test_seen_network_click_clears_password_on_ssid_change(web):
    client, _network = web
    page = client.get("/network?add_new=1").get_data(as_text=True)
    assert (
        "if (ssid.value !== item.dataset.ssid || item.dataset.password !== '1')" in page
    )
