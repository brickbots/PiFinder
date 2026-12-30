"""The user backup of the device (sys_utils_base): the user files and the
settings outside PiFinder_data, a restore that writes only the user files,
and the apply of the settings through the Network methods."""

import io
import json
import zipfile

import pytest

from PiFinder import data_packs, sys_utils_base, utils

pytestmark = pytest.mark.unit


@pytest.fixture
def device(tmp_path, monkeypatch):
    """A device in tmp_path: the root folder is tmp_path / "root"."""
    root = tmp_path / "root"
    data = root / "home" / "pifinder" / "PiFinder_data"
    (data / "obslists").mkdir(parents=True)
    (data / "config.json").write_text('{"version": 1}')
    (data / "observations.db").write_bytes(b"observations")
    (data / "obslists" / "galaxies.txt").write_text("M31\n")
    var = tmp_path / "var"
    var.mkdir()
    monkeypatch.setattr(utils, "data_dir", data)
    monkeypatch.setattr(sys_utils_base, "BACKUP_PATH", str(data / "backup.zip"))
    monkeypatch.setattr(sys_utils_base, "AP_NAME_FILE", var / "ap_name")
    monkeypatch.setattr(sys_utils_base, "HOSTNAME_FILE", var / "hostname")
    monkeypatch.setattr(sys_utils_base, "WIFI_COUNTRY_FILE", var / "wifi-country")
    monkeypatch.setattr(data_packs, "SELECTION_FILE", var / "pack-selection.json")
    monkeypatch.setattr(sys_utils_base, "ROOT", root)
    return root, data, var


DATA = "home/pifinder/PiFinder_data"


def entries(path):
    with zipfile.ZipFile(path) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def make_zip(path, files):
    with zipfile.ZipFile(path, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return str(path)


class TestBackup:
    def test_the_backup_has_the_user_files_and_the_settings(self, device):
        _root, data, var = device
        (data / "wifi_mode").write_text("AP")
        (data / "sqm_calibration_imx296.json").write_text("{}")
        (var / "ap_name").write_text(" Dob 12 \n")
        (var / "hostname").write_text("dob\n")
        (var / "wifi-country").write_text("BE\n")
        (var / "pack-selection.json").write_text('{"gaia": true}')
        assert entries(sys_utils_base.backup_userdata()) == {
            f"{DATA}/config.json": b'{"version": 1}',
            f"{DATA}/observations.db": b"observations",
            f"{DATA}/wifi_mode": b"AP",
            f"{DATA}/sqm_calibration_imx296.json": b"{}",
            f"{DATA}/obslists/galaxies.txt": b"M31\n",
            "pifinder-settings/ap_name": b" Dob 12 \n",
            "pifinder-settings/hostname": b"dob\n",
            "pifinder-settings/wifi_country": b"BE\n",
            "pifinder-settings/pack_selection": b'{"gaia": true}',
        }

    def test_the_backup_has_no_secrets_and_no_other_files(self, device):
        _root, data, var = device
        (var / "passphrase").write_text("secret-passphrase\n")
        (data / "sqm_calibration_report_imx296_20261217.json").write_text("{}")
        (data / "camera-type").write_text("imx477")
        (data / "PiFinder_backup.zip").write_bytes(b"old")
        names = set(entries(sys_utils_base.backup_userdata()))
        assert names == {
            f"{DATA}/config.json",
            f"{DATA}/observations.db",
            f"{DATA}/obslists/galaxies.txt",
        }

    def test_a_setting_that_the_user_did_not_set_is_not_in_the_backup(self, device):
        _root, _data, var = device
        (var / "hostname").write_text("\n")
        backup = entries(sys_utils_base.backup_userdata())
        assert not any(name.startswith("pifinder-settings/") for name in backup)

    def test_the_backup_does_not_follow_a_link_in_the_share(self, device, tmp_path):
        _root, data, _var = device
        secret = tmp_path / "shadow"
        secret.write_text("root:hash\n")
        (data / "wifi_mode").symlink_to(secret)
        (data / "obslists" / "shadow.txt").symlink_to(secret)
        backup = entries(sys_utils_base.backup_userdata())
        assert b"root:hash\n" not in backup.values()

    def test_a_link_at_the_backup_path_is_replaced_not_followed(self, device, tmp_path):
        _root, data, _var = device
        target = tmp_path / "authorized_keys"
        target.write_text("ssh-ed25519 key\n")
        (data / "backup.zip").symlink_to(target)
        path = sys_utils_base.backup_userdata()
        assert target.read_text() == "ssh-ed25519 key\n"
        assert zipfile.is_zipfile(path)
        assert not (data / "backup.zip").is_symlink()

    def test_the_web_backup_has_the_wifi_secrets(self, device):
        network = FakeNetwork(
            passphrase="ap-pass-word",
            secrets=[
                {"ssid_hex": "486f6d65", "key_mgmt": "WPA-PSK", "psk": "pw-12345"}
            ],
        )
        out = io.BytesIO()
        sys_utils_base.write_backup(out, network)
        backup = entries(out)
        assert backup["pifinder-settings/ap_passphrase"] == b"ap-pass-word\n"
        assert json.loads(backup["pifinder-settings/wifi_networks"]) == network.secrets

    def test_an_open_ap_gives_no_passphrase_entry(self, device):
        out = io.BytesIO()
        sys_utils_base.write_backup(out, FakeNetwork())
        backup = entries(out)
        assert "pifinder-settings/ap_passphrase" not in backup
        assert backup["pifinder-settings/wifi_networks"] == b"[]"

    def test_the_backup_in_the_share_has_no_secrets(self, device):
        names = set(entries(sys_utils_base.backup_userdata()))
        assert "pifinder-settings/ap_passphrase" not in names
        assert "pifinder-settings/wifi_networks" not in names

    def test_write_backup_writes_to_an_open_file(self, device):
        _root, data, _var = device
        out = io.BytesIO()
        sys_utils_base.write_backup(out)
        assert f"{DATA}/config.json" in entries(out)
        assert not (data / "backup.zip").exists()


class TestRestore:
    def test_restore_writes_the_user_files_and_gives_the_settings(
        self, device, tmp_path
    ):
        _root, data, _var = device
        zip_path = make_zip(
            tmp_path / "in.zip",
            {
                f"{DATA}/config.json": '{"version": 2}',
                f"{DATA}/wifi_mode": "AP",
                f"{DATA}/sqm_calibration_hq.json": "{}",
                f"{DATA}/obslists/new.txt": "M33\n",
                "pifinder-settings/ap_name": " Dob 12 \nsecond line\n",
                "pifinder-settings/wifi_country": "BE\n",
            },
        )
        assert sys_utils_base.restore_userdata(zip_path) == {
            "ap_name": " Dob 12 \nsecond line\n",
            "wifi_country": "BE\n",
        }
        assert (data / "config.json").read_text() == '{"version": 2}'
        assert (data / "wifi_mode").read_text() == "AP"
        assert (data / "sqm_calibration_hq.json").read_text() == "{}"
        assert (data / "obslists" / "new.txt").read_text() == "M33\n"
        assert (data / "observations.db").read_bytes() == b"observations"

    def test_restore_reads_an_open_file(self, device):
        _root, data, _var = device
        upload = io.BytesIO()
        with zipfile.ZipFile(upload, "w") as zf:
            zf.writestr(f"{DATA}/config.json", '{"version": 3}')
        upload.seek(0)
        assert sys_utils_base.restore_userdata(upload) == {}
        assert (data / "config.json").read_text() == '{"version": 3}'

    def test_a_backup_and_a_restore_give_the_same_data(self, device):
        _root, data, var = device
        (var / "hostname").write_text("dob\n")
        zip_path = sys_utils_base.backup_userdata()
        (data / "config.json").write_text("changed")
        assert sys_utils_base.restore_userdata(zip_path) == {"hostname": "dob\n"}
        assert (data / "config.json").read_text() == '{"version": 1}'

    def test_restore_replaces_a_link_and_does_not_follow_it(self, device, tmp_path):
        _root, data, _var = device
        target = tmp_path / "authorized_keys"
        target.write_text("ssh-ed25519 key\n")
        (data / "config.json").unlink()
        (data / "config.json").symlink_to(target)
        zip_path = make_zip(tmp_path / "in.zip", {f"{DATA}/config.json": "{}"})
        sys_utils_base.restore_userdata(zip_path)
        assert target.read_text() == "ssh-ed25519 key\n"
        assert (data / "config.json").read_text() == "{}"
        assert not (data / "config.json").is_symlink()

    def test_a_large_setting_is_not_restored(self, device, tmp_path):
        big = "x" * (sys_utils_base.SETTING_MAX_BYTES + 1)
        zip_path = make_zip(tmp_path / "in.zip", {"pifinder-settings/hostname": big})
        assert sys_utils_base.restore_userdata(zip_path) == {}

    @pytest.mark.parametrize(
        "entry",
        [
            "home/pifinder/.ssh/authorized_keys",
            f"{DATA}/../.ssh/authorized_keys",
            f"{DATA}/obslists/../../.ssh/authorized_keys",
            f"{DATA}/obslists/sub/list.txt",
            f"{DATA}/other.json",
            f"{DATA}/sqm_calibration_../../x.json",
            f"{DATA}/sqm_calibration_report_hq_1.json",
            "etc/shadow",
            "var/lib/pifinder/ap/passphrase",
            "pifinder-settings/passphrase",
            "pifinder-settings/sub/hostname",
        ],
    )
    def test_restore_writes_nothing_outside_the_user_files(
        self, device, tmp_path, entry
    ):
        root, _data, _var = device
        before = sorted(p for p in root.rglob("*"))
        zip_path = make_zip(tmp_path / "in.zip", {entry: "evil"})
        assert sys_utils_base.restore_userdata(zip_path) == {}
        assert sorted(p for p in root.rglob("*")) == before

    def test_a_file_that_is_not_a_zip_raises(self, device):
        with pytest.raises(zipfile.BadZipFile):
            sys_utils_base.restore_userdata(io.BytesIO(b"not a zip"))


class FakeNetwork:
    def __init__(self, passphrase=None, secrets=()):
        self.calls = []
        self.passphrase = passphrase
        self.secrets = list(secrets)

    def get_ap_name(self):
        return "PiFinderAP"

    def get_ap_passphrase(self):
        return self.passphrase

    def get_wifi_secrets(self):
        return self.secrets

    def add_wifi_network(self, ssid, key_mgmt, psk=None, activate=True):
        self.calls.append(("add", ssid, key_mgmt, psk, activate))

    def set_host_name(self, hostname):
        self.calls.append(("host", hostname))

    def set_access_point(self, ap_name, passphrase=None, reactivate=True):
        self.calls.append(("ap", ap_name, passphrase, reactivate))

    def set_wifi_country(self, country):
        self.calls.append(("country", country))
        return True


class TestApplySettings:
    @pytest.fixture
    def packs(self, monkeypatch):
        requests = []
        monkeypatch.setattr(
            data_packs, "request_selections", lambda changes: requests.append(changes)
        )
        return requests

    @pytest.mark.parametrize(
        "settings, calls",
        [
            ({}, []),
            ({"hostname": "dob\n"}, [("host", "dob")]),
            ({"hostname": "\n"}, []),
            ({"ap_name": " Dob 12 \nsecond\n"}, [("ap", " Dob 12 ", None, False)]),
            ({"ap_name": "x" * 33}, []),
            ({"ap_name": "Dob\x07"}, []),
            ({"wifi_country": "BE\n"}, [("country", "BE")]),
            ({"wifi_country": "XX\n"}, []),
            ({"wifi_country": "be"}, []),
            (
                {"ap_name": "Dob", "hostname": "dob", "wifi_country": "NL"},
                [("host", "dob"), ("ap", "Dob", None, False), ("country", "NL")],
            ),
        ],
    )
    def test_the_network_settings(self, packs, settings, calls):
        network = FakeNetwork()
        sys_utils_base.apply_settings(network, settings)
        assert network.calls == calls
        assert packs == []

    def test_the_ap_passphrase_keeps_the_ap_name(self, packs):
        network = FakeNetwork()
        sys_utils_base.apply_settings(network, {"ap_passphrase": "ap-pass-word\n"})
        assert network.calls == [("ap", "PiFinderAP", "ap-pass-word", False)]

    def test_the_ap_name_and_the_passphrase_in_one_change(self, packs):
        network = FakeNetwork()
        sys_utils_base.apply_settings(
            network, {"ap_name": "Dob\n", "ap_passphrase": "ap-pass-word\n"}
        )
        assert network.calls == [("ap", "Dob", "ap-pass-word", False)]

    @pytest.mark.parametrize("passphrase", ["short", "x" * 64, "pass\x07word", ""])
    def test_a_passphrase_that_is_not_valid_is_skipped(self, packs, passphrase):
        network = FakeNetwork()
        sys_utils_base.apply_settings(network, {"ap_passphrase": passphrase})
        assert network.calls == []

    @pytest.mark.parametrize(
        "entry, call",
        [
            (
                {"ssid_hex": b"Home".hex(), "key_mgmt": "WPA-PSK", "psk": "pw-12345"},
                ("add", b"Home", "WPA-PSK", "pw-12345", False),
            ),
            (
                {"ssid_hex": b"Caf\xe9".hex(), "key_mgmt": "WPA-PSK", "psk": "a" * 64},
                ("add", b"Caf\xe9", "WPA-PSK", "a" * 64, False),
            ),
            (
                {"ssid_hex": b"Open".hex(), "key_mgmt": "NONE", "psk": ""},
                ("add", b"Open", "NONE", None, False),
            ),
            ({"ssid_hex": b"Home".hex(), "key_mgmt": "WPA-PSK", "psk": "short"}, None),
            ({"ssid_hex": b"Home".hex(), "key_mgmt": "WPA-PSK"}, None),
            (
                {"ssid_hex": b"Home".hex(), "key_mgmt": "WPA-EAP", "psk": "pw-12345"},
                None,
            ),
            ({"ssid_hex": (b"x" * 33).hex(), "key_mgmt": "NONE"}, None),
            ({"ssid_hex": "0000", "key_mgmt": "NONE"}, None),
            ({"ssid_hex": "", "key_mgmt": "NONE"}, None),
            ({"ssid_hex": "zz", "key_mgmt": "NONE"}, None),
            ({"ssid_hex": 12, "key_mgmt": "NONE"}, None),
            ("Home", None),
        ],
    )
    def test_the_saved_networks(self, packs, entry, call):
        network = FakeNetwork()
        sys_utils_base.apply_settings(network, {"wifi_networks": json.dumps([entry])})
        assert network.calls == ([call] if call else [])

    @pytest.mark.parametrize("text", ["not json", '{"a": 1}', "null"])
    def test_a_network_list_that_is_not_valid_is_skipped(self, packs, text):
        network = FakeNetwork()
        sys_utils_base.apply_settings(network, {"wifi_networks": text})
        assert network.calls == []

    def test_a_web_backup_and_an_apply_give_the_same_secrets(self, device, packs):
        secrets = [
            {"ssid_hex": b"Home".hex(), "key_mgmt": "WPA-PSK", "psk": "pw-12345"}
        ]
        out = io.BytesIO()
        sys_utils_base.write_backup(out, FakeNetwork("ap-pass-word", secrets))
        out.seek(0)
        network = FakeNetwork()
        sys_utils_base.apply_settings(network, sys_utils_base.restore_userdata(out))
        assert network.calls == [
            ("ap", "PiFinderAP", "ap-pass-word", False),
            ("add", b"Home", "WPA-PSK", "pw-12345", False),
        ]

    @pytest.mark.parametrize(
        "text, requests",
        [
            ('{"gaia": true, "poss": false}', [{"gaia": True, "poss": False}]),
            ('{"gaia": true, "poss": "yes"}', [{"gaia": True}]),
            ('{"poss": 1}', []),
            ("[true]", []),
            ("not json", []),
        ],
    )
    def test_the_pack_selection(self, packs, text, requests):
        sys_utils_base.apply_settings(FakeNetwork(), {"pack_selection": text})
        assert packs == requests

    def test_a_backup_and_an_apply_give_the_same_settings(self, device, packs):
        _root, _data, var = device
        (var / "ap_name").write_text("Dob\n")
        (var / "wifi-country").write_text("BE\n")
        (var / "pack-selection.json").write_text(json.dumps({"gaia": True}))
        settings = sys_utils_base.restore_userdata(sys_utils_base.backup_userdata())
        network = FakeNetwork()
        sys_utils_base.apply_settings(network, settings)
        assert network.calls == [("ap", "Dob", None, False), ("country", "BE")]
        assert packs == [{"gaia": True}]
