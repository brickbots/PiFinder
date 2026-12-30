"""The Network page of the web interface: access point and WiFi country."""

import io

import pytest
from werkzeug.datastructures import FileStorage

from PiFinder import server as server_module
from PiFinder import sys_utils_fake, wifi_spec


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

    def add_wifi_network(self, ssid, key_mgmt, psk=None, activate=True):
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


def saved(ssid=b"Home"):
    """A saved network as get_wifi_networks gives it."""
    return {
        "id": 0,
        "ssid": wifi_spec.ssid_text(ssid),
        "ssid_hex": ssid.hex(),
        "key_mgmt": "WPA-PSK",
    }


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
    network.saved = [saved()]
    page = client.get("/network?add_new=1").get_data(as_text=True)
    assert f'data-ssid="Home" data-ssid-hex="{b"Home".hex()}" data-password="1"' in page
    assert 'data-ssid="Cafe Guest"' in page and 'data-password="0"' in page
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
    network.saved = [saved()]
    assert 'id="new_network_form"' not in client.get("/network").get_data(as_text=True)


@pytest.mark.unit
def test_a_network_name_is_escaped(web):
    client, network = web
    # Any neighbour can choose the name of a network.
    network.scan = {
        "time": network.scan["time"],
        "networks": [
            {
                "ssid": '"><script>x()</script>',
                "ssid_hex": b'"><script>x()</script>'.hex(),
                "signal": 50,
                "password": False,
            }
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
    assert network.calls == [("add", b"Home", "WPA-PSK", "password123")]

    network.calls.clear()
    resp = client.post("/network/add", data={"ssid": "Cafe", "psk": ""})
    assert resp.status_code == 302
    assert network.calls == [("add", b"Cafe", "NONE", "")]

    # Missing psk field must not crash and saves as open network.
    network.calls.clear()
    resp = client.post("/network/add", data={"ssid": "Airport"})
    assert resp.status_code == 302
    assert network.calls == [("add", b"Airport", "NONE", "")]


@pytest.mark.unit
@pytest.mark.parametrize(
    "data, ssid, psk",
    [
        # The standard permits any name of 1 to 32 bytes.
        ({"ssid": " Home ", "psk": "password123"}, b" Home ", "password123"),
        ({"ssid": "   "}, b"   ", ""),
        ({"ssid": "é" * 16}, "é".encode() * 16, ""),
        ({"ssid": "x" * 32}, b"x" * 32, ""),
        ({"ssid": "Home", "psk": "a1B2" * 16}, b"Home", "a1B2" * 16),
        ({"ssid": "Home", "psk": " ~" * 4}, b"Home", " ~" * 4),
        ({"ssid": "Home", "psk": "x" * 63}, b"Home", "x" * 63),
    ],
)
def test_add_network_accepts_what_the_standard_permits(web, data, ssid, psk):
    client, network = web
    resp = client.post("/network/add", data=data)
    assert resp.status_code == 302
    assert network.calls == [("add", ssid, "WPA-PSK" if psk else "NONE", psk)]


@pytest.mark.unit
def test_a_seen_name_that_is_not_utf8_is_saved_with_its_bytes(web):
    client, network = web
    latin1 = "Café".encode("iso-8859-1")
    data = {"ssid": "Café", "ssid_hex": latin1.hex(), "psk": "password123"}
    assert client.post("/network/add", data=data).status_code == 302
    assert network.calls == [("add", latin1, "WPA-PSK", "password123")]


@pytest.mark.unit
def test_the_bytes_do_not_apply_to_a_changed_name(web):
    client, network = web
    data = {"ssid": "Cafe 2", "ssid_hex": "Café".encode("iso-8859-1").hex()}
    assert client.post("/network/add", data=data).status_code == 302
    assert network.calls == [("add", b"Cafe 2", "NONE", "")]


@pytest.mark.unit
def test_a_rejected_form_keeps_the_name(web):
    client, _network = web
    latin1 = "Café".encode("iso-8859-1")
    data = {"ssid": "Café", "ssid_hex": latin1.hex(), "psk": "short"}
    page = client.post("/network/add", data=data).get_data(as_text=True)
    assert 'id="ssid" type="text" name="ssid" value="Café"' in page
    assert f'name="ssid_hex" value="{latin1.hex()}"' in page
    assert "short" not in page


@pytest.mark.unit
@pytest.mark.parametrize(
    "data",
    [
        {"ssid": "", "psk": "password123"},
        {"psk": "password123"},
        {"ssid": "x" * 33, "psk": "password123"},
        {"ssid": "é" * 17},
        {"ssid": "", "ssid_hex": "", "psk": ""},
        {"ssid": "x" * 33, "ssid_hex": ("x" * 33).encode().hex()},
        {"ssid": "Home", "psk": "short"},
        {"ssid": "Home", "psk": "1234567"},
        {"ssid": "Home", "psk": "x" * 64},
        {"ssid": "Home", "psk": "a" * 65},
        {"ssid": "Home", "psk": "pässword1"},
        {"ssid": "Home", "psk": "pass\nword1"},
        {"ssid": "Home", "psk": "pass\x7fword1"},
    ],
)
def test_add_network_rejects_invalid_ssid_or_password(web, data):
    client, network = web
    network.saved = [saved()]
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

    network.saved = [saved()]
    page = client.get("/network?add_new=1").get_data(as_text=True)
    assert 'href="/network" class="btn modal-trigger"' in page


@pytest.mark.unit
def test_seen_network_click_clears_password_on_ssid_change(web):
    client, _network = web
    page = client.get("/network?add_new=1").get_data(as_text=True)
    assert (
        "if (ssid.value !== item.dataset.ssid || item.dataset.password !== '1')" in page
    )


@pytest.mark.unit
def test_a_restore_reads_the_upload_and_applies_its_settings(web, monkeypatch):
    client, network = web
    read = []

    def restore(upload):
        read.append(upload.read())
        return {"hostname": "dob\n"}

    monkeypatch.setattr(server_module.sys_utils, "restore_userdata", restore)
    applied = []
    monkeypatch.setattr(
        server_module.sys_utils,
        "apply_settings",
        lambda net, settings: applied.append((net, settings)),
    )
    monkeypatch.setattr(
        FileStorage, "save", lambda self, dst: pytest.fail("upload saved to disk")
    )
    data = {"backup_file": (io.BytesIO(b"zip"), "backup.zip")}
    resp = client.post("/tools/restore", data=data, content_type="multipart/form-data")
    assert resp.status_code == 200
    assert read == [b"zip"]
    assert applied == [(network, {"hostname": "dob\n"})]


@pytest.mark.unit
def test_a_restore_of_a_file_that_is_not_a_zip_shows_an_error(web, monkeypatch):
    client, network = web
    monkeypatch.setattr(
        server_module.sys_utils,
        "apply_settings",
        lambda net, settings: pytest.fail("settings applied"),
    )
    data = {"backup_file": (io.BytesIO(b"not a zip"), "backup.zip")}
    resp = client.post("/tools/restore", data=data, content_type="multipart/form-data")
    assert resp.status_code == 200
    assert "The file is not a PiFinder backup." in resp.get_data(as_text=True)
    assert network.calls == []


@pytest.mark.unit
def test_the_backup_download_is_made_in_memory(web, monkeypatch):
    client, _network = web
    networks = []

    def write_backup(out, network):
        networks.append(network)
        out.write(b"zip data")

    monkeypatch.setattr(server_module.sys_utils, "write_backup", write_backup)
    monkeypatch.setattr(
        server_module.sys_utils,
        "backup_userdata",
        lambda: pytest.fail("backup written to the share"),
    )
    resp = client.get("/tools/backup")
    assert resp.status_code == 200
    assert resp.data == b"zip data"
    assert resp.mimetype == "application/zip"
    assert "PiFinder_backup.zip" in resp.headers["Content-Disposition"]
    # The network gives the WiFi secrets: only this backup has them.
    assert networks == [_network]


@pytest.mark.unit
def test_the_tools_page_warns_that_the_backup_has_the_wifi_passwords(web):
    client, _network = web
    page = client.get("/tools").get_data(as_text=True)
    assert "The backup file holds your WiFi passwords" in page
