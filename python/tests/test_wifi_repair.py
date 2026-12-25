"""The WiFi repair of a device that came from Pi OS."""

import os
import re

import pytest

from PiFinder import pios_wifi, wifi_repair
from PiFinder.pios_wifi import WpaNetwork
from PiFinder.wifi_repair import Keyfile, read_keyfile

pytestmark = pytest.mark.unit

AP_KEYFILE = b"[connection]\nid=PiFinder-AP\nuuid=ap-1\ntype=wifi\n\n[wifi]\nmode=ap\nssid=PiFinder\n"
WIRED_KEYFILE = b"[connection]\nid=Wired\nuuid=wired-1\ntype=ethernet\n"


class FakeNetworkManager:
    """nmcli and iw, with the keyfiles of a folder."""

    def __init__(self, connections, up=True, loaded=()):
        self.connections = connections
        self.up = up
        self.loaded = set(loaded)
        self.calls = []

    def __call__(self, argv):
        argv = list(argv)
        self.calls.append(argv)
        if argv[0] == "iw":
            return 0, b""
        if not self.up:
            return 8, b""
        if argv == ["nmcli", "-t", "general", "status"]:
            return 0, b"connected\n"
        if argv == ["nmcli", "-t", "-f", "UUID", "connection", "show"]:
            return 0, "".join(f"{u}\n" for u in sorted(self.loaded)).encode()
        if argv[:3] == ["nmcli", "connection", "delete"]:
            for path in self.connections.glob("*.nmconnection"):
                if read_keyfile(path.read_bytes()).uuid in argv[3:]:
                    path.unlink()
            self.loaded -= set(argv[3:])
            return 0, b""
        if argv == ["nmcli", "connection", "reload"]:
            for path in self.connections.glob("*.nmconnection"):
                self.loaded.add(read_keyfile(path.read_bytes()).uuid)
            return 0, b""
        raise AssertionError(f"command not expected: {argv}")

    def called(self, *start):
        return [c for c in self.calls if c[: len(start)] == list(start)]


class Card:
    """The folders and the files of one repair."""

    def __init__(self, tmp_path):
        self.wpa = tmp_path / "wpa_supplicant.conf"
        self.hostapd = tmp_path / "hostapd.conf"
        self.state = tmp_path / "state"
        self.connections = tmp_path / "system-connections"
        self.connections.mkdir()
        self.lines = []
        self.sleeps = []

    def keyfile(self, name, body):
        (self.connections / name).write_bytes(body)

    def repair(self, run):
        return wifi_repair.repair(
            self.wpa,
            self.hostapd,
            self.state,
            self.connections,
            self.lines.append,
            run,
            self.sleeps.append,
        )

    def networks(self):
        """The keyfile of each client network on the card, by its name."""
        found = {}
        for path in self.connections.glob("*.nmconnection"):
            keyfile = read_keyfile(path.read_bytes())
            if keyfile.is_wifi and not keyfile.is_ap:
                found[keyfile.ssid] = path
        return found


@pytest.fixture
def card(tmp_path):
    return Card(tmp_path)


class TestReadKeyfile:
    def test_keyfile_of_the_converter(self):
        body = pios_wifi.keyfile(WpaNetwork(b"Caf\xe9 #1", "password1"), "u-1")
        assert read_keyfile(body) == Keyfile("u-1", True, False, b"Caf\xe9 #1")

    def test_name_as_text(self):
        body = b"[connection]\nuuid=u\ntype=wifi\n[wifi]\nssid=Caf\xc3\xa9\n"
        assert read_keyfile(body).ssid == "Café".encode()

    def test_name_as_text_with_escapes(self):
        body = b"[connection]\nuuid=u\ntype=wifi\n[wifi]\nssid=\\sa\\\\b\\\\;c\n"
        assert read_keyfile(body).ssid == b" a\\b;c"

    def test_name_as_text_with_trailing_space(self):
        # NetworkManager writes a trailing space as it is, without an escape.
        body = b"[connection]\nuuid=u\ntype=wifi\n[wifi]\nssid=\\sHome \r\n"
        assert read_keyfile(body) == Keyfile("u", True, False, b" Home ")

    def test_name_that_networkmanager_cannot_read(self):
        # GLib refuses a backslash and a ';' in a text value.
        body = b"[connection]\nuuid=u\ntype=wifi\n[wifi]\nssid=a\\;b\n"
        assert read_keyfile(body).ssid is None

    def test_digits_without_a_semicolon_are_text(self):
        body = b"[connection]\nuuid=u\ntype=wifi\n[wifi]\nssid=12345\n"
        assert read_keyfile(body).ssid == b"12345"

    def test_number_above_255_is_text(self):
        body = b"[connection]\nuuid=u\ntype=wifi\n[wifi]\nssid=300;\n"
        assert read_keyfile(body).ssid == b"300;"

    def test_access_point(self):
        assert read_keyfile(AP_KEYFILE) == Keyfile("ap-1", True, True, b"PiFinder")

    def test_other_type(self):
        assert read_keyfile(WIRED_KEYFILE) == Keyfile("wired-1", False, False, None)

    def test_long_section_names(self):
        body = (
            b"[connection]\nuuid = u\ntype = 802-11-wireless\n"
            b"[802-11-wireless]\nmode = ap\nssid = 65;80;\n"
        )
        assert read_keyfile(body) == Keyfile("u", True, True, b"AP")

    def test_key_of_another_section(self):
        body = b"[connection]\ntype=wifi\n[wifi-security]\nuuid=x\nssid=65;\n"
        assert read_keyfile(body) == Keyfile("", True, False, None)

    def test_no_text(self):
        assert read_keyfile(b"\xff\x00") == Keyfile("", False, False, None)


class TestCountry:
    def test_country_without_networks_file(self, card):
        card.hostapd.write_bytes(b"country_code=nl\n")
        run = FakeNetworkManager(card.connections)
        assert card.repair(run) == 0
        assert (card.state / "wifi-country").read_text() == "NL\n"
        assert run.calls == [["iw", "reg", "set", "NL"]]
        assert card.lines == ["WiFi country NL"]

    def test_country_of_wpa_supplicant(self, card):
        card.wpa.write_bytes(b"country=BE\n")
        card.hostapd.write_bytes(b"country_code=NL\n")
        run = FakeNetworkManager(card.connections)
        assert card.repair(run) == 0
        assert (card.state / "wifi-country").read_text() == "BE\n"

    def test_iw_fails(self, card):
        card.hostapd.write_bytes(b"country_code=NL\n")
        assert card.repair(lambda argv: (1, b"")) == 0
        assert card.lines == ["iw reg set NL failed", "WiFi country NL"]
        assert (card.state / "wifi-country").read_text() == "NL\n"

    def test_no_file(self, card):
        run = FakeNetworkManager(card.connections)
        assert card.repair(run) == 0
        assert run.calls == []
        assert not card.state.exists()


class TestRepair:
    WPA = (
        b"country=BE\n"
        b'network={\n ssid="Caf#1"\n psk="Sterren#2024;x"\n scan_ssid=1\n priority=5\n}\n'
        b'network={\n ssid="Home"\n psk="password1"\n}\n'
    )

    def test_networkmanager_does_not_answer(self, card):
        card.wpa.write_bytes(self.WPA)
        run = FakeNetworkManager(card.connections, up=False)
        assert card.repair(run) == wifi_repair.EXIT_RETRY
        assert len(card.sleeps) == wifi_repair.NM_WAIT_SECONDS
        assert (card.state / "wifi-country").read_text() == "BE\n"
        assert list(card.connections.iterdir()) == []
        assert "NetworkManager does not answer" in card.lines[-1]

    def test_converted_networks_are_replaced(self, card):
        card.wpa.write_bytes(self.WPA)
        # Release 2.6.4 cut the name and the password at the '#'.
        card.keyfile(
            "Caf.nmconnection",
            pios_wifi.keyfile(WpaNetwork(b'"Caf', '"Sterren'), "old-1"),
        )
        card.keyfile(
            "Home.nmconnection",
            pios_wifi.keyfile(WpaNetwork(b"Home", "password1"), "old-2"),
        )
        # NetworkManager did not load this one.
        card.keyfile(
            "Bad.nmconnection",
            pios_wifi.keyfile(WpaNetwork(b"Bad", "password1"), "old-3"),
        )
        # These stay: a network that is not in the file, the access point, a
        # connection that is not WiFi.
        card.keyfile(
            "Other.nmconnection",
            pios_wifi.keyfile(WpaNetwork(b"Other", "password1"), "other-1"),
        )
        card.keyfile("PiFinder-AP.nmconnection", AP_KEYFILE)
        card.keyfile("Wired.nmconnection", WIRED_KEYFILE)
        run = FakeNetworkManager(
            card.connections, loaded=["old-1", "old-2", "other-1", "ap-1"]
        )

        assert card.repair(run) == 0

        assert run.called("nmcli", "connection", "delete") == [
            ["nmcli", "connection", "delete", "old-1", "old-2"]
        ]
        networks = card.networks()
        assert set(networks) == {b"Caf#1", b"Home", b"Other"}
        assert (card.connections / "PiFinder-AP.nmconnection").exists()
        assert (card.connections / "Wired.nmconnection").exists()
        body = networks[b"Caf#1"].read_text()
        assert "psk=Sterren#2024;x\n" in body
        assert "hidden=true\n" in body
        assert "autoconnect-priority=5\n" in body
        for ssid in (b"Caf#1", b"Home"):
            path = networks[ssid]
            assert path.stat().st_mode & 0o777 == 0o600
            assert re.fullmatch(r"[0-9a-f-]{36}\.nmconnection", path.name)
            assert read_keyfile(path.read_bytes()).uuid == path.stem
        assert card.lines[-1] == (
            "replaced 2 converted connections and 1 unread keyfiles with 2 networks"
        )
        assert run.calls[-2] == ["nmcli", "connection", "reload"]

    def test_file_without_networks(self, card):
        card.wpa.write_bytes(b"country=BE\n")
        card.keyfile(
            "Other.nmconnection",
            pios_wifi.keyfile(WpaNetwork(b"Other", "password1"), "other-1"),
        )
        run = FakeNetworkManager(card.connections, loaded=["other-1"])
        assert card.repair(run) == 0
        assert set(card.networks()) == {b"Other"}
        assert run.called("nmcli", "connection", "delete") == []
        assert card.lines[-1] == (
            "replaced 0 converted connections and 0 unread keyfiles with 0 networks"
        )

    def test_network_outside_the_wifi_rules(self, card):
        card.wpa.write_bytes(
            b'network={\n ssid="' + b"x" * 33 + b'"\n psk="password1"\n}\n'
            b'network={\n ssid="Home"\n psk="short"\n}\n'
        )
        run = FakeNetworkManager(card.connections)
        assert card.repair(run) == 0
        assert set(card.networks()) == {b"Home"}
        assert any("33 bytes" in line for line in card.lines)
        assert any("the password of the network Home" in line for line in card.lines)

    @pytest.mark.skipif(os.geteuid() == 0, reason="root can write to each folder")
    def test_no_keyfile_can_be_written(self, card):
        card.wpa.write_bytes(self.WPA)
        old = pios_wifi.keyfile(WpaNetwork(b"Home", "password1"), "old-2")
        card.keyfile("Home.nmconnection", old)
        run = FakeNetworkManager(card.connections, loaded=["old-2"])
        card.connections.chmod(0o500)
        try:
            assert card.repair(run) == wifi_repair.EXIT_RETRY
        finally:
            card.connections.chmod(0o700)
        assert (card.connections / "Home.nmconnection").read_bytes() == old
        assert run.called("nmcli", "connection") == []
        assert any("no keyfile for Home:" in line for line in card.lines)
        assert card.lines[-1] == (
            f"no keyfile could be written for 2 networks in {card.connections};"
            " the converted networks stay and the next start tries again"
        )

    def test_networkmanager_refuses_a_keyfile(self, card):
        card.wpa.write_bytes(self.WPA)

        class Refuses(FakeNetworkManager):
            def __call__(self, argv):
                result = super().__call__(argv)
                if list(argv) == ["nmcli", "connection", "reload"]:
                    home = card.networks()[b"Home"]
                    self.loaded.discard(home.stem)
                return result

        assert card.repair(Refuses(card.connections)) == 0
        assert "NetworkManager refuses the network Home" in card.lines


class TestLog:
    def test_message_goes_to_the_output_and_to_the_file(self, tmp_path, capsys):
        log_file = tmp_path / "logs" / "network.log"
        log = wifi_repair.make_log(log_file)
        log("WiFi country BE")
        log("second")
        assert capsys.readouterr().out == (
            "wifi-repair: WiFi country BE\nwifi-repair: second\n"
        )
        lines = log_file.read_text().splitlines()
        assert len(lines) == 2
        assert re.fullmatch(
            r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d wifi-repair: WiFi country BE", lines[0]
        )

    def test_file_that_cannot_be_written(self, tmp_path, capsys):
        (tmp_path / "logs").write_text("a file, not a folder")
        wifi_repair.make_log(tmp_path / "logs" / "network.log")("message")
        assert capsys.readouterr().out == "wifi-repair: message\n"


class TestMain:
    def args(self, tmp_path):
        return [
            "--wpa-conf", str(tmp_path / "none.conf"),
            "--hostapd-conf", str(tmp_path / "none2.conf"),
            "--state", str(tmp_path / "state"),
            "--connections", str(tmp_path / "connections"),
            "--log", str(tmp_path / "network.log"),
        ]  # fmt: skip

    def test_no_pi_os_file(self, tmp_path):
        assert wifi_repair.main(self.args(tmp_path)) == 0
        assert not (tmp_path / "state").exists()

    def test_failure_goes_to_the_log(self, tmp_path, monkeypatch):
        def stop(*args, **kwargs):
            raise RuntimeError("stop")

        monkeypatch.setattr(wifi_repair, "repair", stop)
        assert wifi_repair.main(self.args(tmp_path)) == 1
        assert (
            "the repair stopped: RuntimeError('stop')"
            in (tmp_path / "network.log").read_text()
        )
