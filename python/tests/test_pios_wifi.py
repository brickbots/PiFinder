"""The Pi OS WiFi files, and the NetworkManager keyfile of a network."""

import re

import pytest

from PiFinder import pios_wifi
from PiFinder.pios_wifi import WpaNetwork

pytestmark = pytest.mark.unit

UUID_V4_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)


def parse(conf, **kwargs):
    return pios_wifi.parse(conf, **kwargs)


def keyfile(*args, **kwargs):
    return pios_wifi.keyfile(WpaNetwork(*args, **kwargs), "x").decode()


class TestParse:
    def test_empty(self):
        assert parse("") == []

    def test_single_wpa_network(self):
        conf = """
        ctrl_interface=DIR=/var/run/wpa_supplicant GROUP=netdev
        update_config=1
        country=BE

        network={
            ssid="APME"
            psk="hunter12"
        }
        """
        assert parse(conf) == [WpaNetwork(b"APME", "hunter12")]

    def test_open_network_has_no_psk(self):
        conf = """
        network={
            ssid="OpenNet"
            key_mgmt=NONE
        }
        """
        assert parse(conf) == [WpaNetwork(b"OpenNet", None, key_mgmt="NONE")]

    def test_sequence_of_the_file(self):
        conf = """
        network={
            ssid="first"
            psk="pw1"
        }
        network={
            ssid="second"
            psk="pw2"
        }
        network={
            ssid="third"
            psk="pw3"
        }
        """
        assert [n.ssid for n in parse(conf)] == [b"first", b"second", b"third"]

    def test_key_as_64_hex_digits(self):
        hex_psk = "a" * 64
        conf = f"""
        network={{
            ssid="HexPsk"
            psk={hex_psk}
        }}
        """
        assert parse(conf) == [WpaNetwork(b"HexPsk", hex_psk)]

    def test_ssid_without_quotes_that_is_not_hex(self):
        conf = """
        network={
            ssid=plain
            psk="pw"
        }
        """
        assert parse(conf) == [WpaNetwork(b"plain", "pw")]

    def test_hex_ssid(self):
        conf = """
        network={
            ssid=61706f6c6c6f
            psk="hunter12"
        }
        """
        assert parse(conf) == [WpaNetwork(b"apollo", "hunter12")]

    def test_hex_ssid_with_bytes_that_are_not_utf8(self):
        assert parse("network={\nssid=ff00\n}\n") == [WpaNetwork(b"\xff\x00")]

    def test_quoted_ssid_that_looks_like_hex(self):
        assert parse('network={\nssid="61706f"\n}\n') == [WpaNetwork(b"61706f")]

    def test_network_without_ssid_skipped(self):
        conf = """
        network={
            psk="orphan"
        }
        network={
            ssid="valid"
            psk="pw"
        }
        """
        assert parse(conf) == [WpaNetwork(b"valid", "pw")]

    def test_empty_ssid_skipped(self):
        conf = """
        network={
            ssid=""
            psk="password1"
        }
        """
        assert parse(conf) == []

    def test_comments_and_blank_lines_ignored(self):
        conf = """
        # global comment
        ctrl_interface=DIR=/var/run/wpa_supplicant GROUP=netdev

        network={
            # inner comment
            ssid="commented"
            psk="pw"  # trailing comment
        }
        """
        assert parse(conf) == [WpaNetwork(b"commented", "pw")]

    def test_hash_in_quoted_value_is_part_of_the_value(self):
        conf = """
        network={
            ssid="Caf#1"
            psk="Sterren#2024;x"
        }
        """
        assert parse(conf) == [WpaNetwork(b"Caf#1", "Sterren#2024;x")]

    def test_comment_after_a_value_with_a_hash(self):
        conf = """
        network={
            ssid="net"
            psk="pass#word" # the '#' in the password stays
        }
        """
        assert parse(conf) == [WpaNetwork(b"net", "pass#word")]

    def test_quote_in_password(self):
        conf = """
        network={
            ssid="net"
            psk="a"b#c"
        }
        """
        assert parse(conf) == [WpaNetwork(b"net", 'a"b#c')]

    def test_hidden_key_mgmt_and_priority(self):
        conf = """
        network={
            ssid="hidden"
            scan_ssid=1
            psk="password1"
            key_mgmt=WPA-PSK SAE
            priority=-3
        }
        network={
            ssid="visible"
            scan_ssid=0
            psk="password2"
            priority=high
        }
        """
        assert parse(conf) == [
            WpaNetwork(b"hidden", "password1", True, "WPA-PSK SAE", -3),
            WpaNetwork(b"visible", "password2"),
        ]

    def test_sae_password(self):
        conf = """
        network={
            ssid="wpa3"
            key_mgmt=SAE
            sae_password="password3"
        }
        """
        assert parse(conf) == [WpaNetwork(b"wpa3", "password3", key_mgmt="SAE")]

    def test_psk_wins_over_sae_password(self):
        conf = 'network={\nssid="n"\nsae_password="sae-pass"\npsk="psk-pass"\n}\n'
        assert parse(conf)[0].psk == "psk-pass"

    def test_windows_line_ends(self):
        conf = 'network={\r\n\tssid="net"\r\n\tpsk="password1"\r\n}\r\n'
        assert parse(conf) == [WpaNetwork(b"net", "password1")]

    def test_a_line_ends_at_a_line_feed_only(self):
        # U+2028 is a line end for str.splitlines, not for wpa_supplicant.
        conf = 'network={\nssid="a\u2028b"\n}\n'
        assert parse(conf) == [WpaNetwork("a\u2028b".encode())]

    def test_bytes_that_are_not_utf8(self):
        # "Café" in ISO 8859-1.
        data = b'network={\n ssid="Caf\xe9"\n psk="pass\xe9word"\n}\n'
        (network,) = parse(pios_wifi.decode(data))
        assert network.ssid == b"Caf\xe9"
        assert network.psk.encode("utf-8", "surrogateescape") == b"pass\xe9word"


class TestDecode:
    def test_utf8(self):
        assert pios_wifi.decode('ssid="Café"'.encode()) == 'ssid="Café"'

    def test_byte_order_mark_dropped(self):
        assert pios_wifi.decode(b"\xef\xbb\xbfnetwork={") == "network={"


class TestRelease264:
    """The names as the converter of release 2.6.4 read them."""

    def test_name_cut_at_the_hash(self):
        data = b'network={\n ssid="Caf#1"\n psk="password1"\n}\n'
        assert pios_wifi.ssids_of_2_6_4(data) == [b'"Caf']

    def test_name_without_hash_is_the_same(self):
        data = b'network={\n ssid="Home"\n}\nnetwork={\n ssid=486f6d6532\n}\n'
        assert pios_wifi.ssids_of_2_6_4(data) == [b"Home", b"Home2"]

    def test_name_that_starts_with_a_hash(self):
        data = b'network={\n ssid="#1"\n psk="password1"\n}\n'
        assert pios_wifi.ssids_of_2_6_4(data) == [b'"']


class TestClientNetworks:
    def networks(self, data):
        lines = []
        return pios_wifi.client_networks(data, lines.append), lines

    def test_good_networks_give_no_line(self):
        data = (
            b'network={\n ssid="Home"\n psk="password1"\n}\n'
            b'network={\n ssid="Open"\n key_mgmt=NONE\n}\n'
            b'network={\n ssid="Key"\n psk=' + b"0" * 64 + b"\n}\n"
        )
        networks, lines = self.networks(data)
        assert [n.ssid for n in networks] == [b"Home", b"Open", b"Key"]
        assert lines == []

    def test_last_block_of_a_name_applies(self):
        data = (
            b'network={\n ssid="Home"\n psk="old-password"\n}\n'
            b'network={\n ssid="Other"\n psk="password2"\n}\n'
            b'network={\n ssid="Home"\n psk="new-password"\n}\n'
        )
        networks, _ = self.networks(data)
        assert networks == [
            WpaNetwork(b"Home", "new-password"),
            WpaNetwork(b"Other", "password2"),
        ]

    def test_name_longer_than_32_bytes_is_left_out(self):
        data = b'network={\n ssid="' + b"x" * 33 + b'"\n psk="password1"\n}\n'
        networks, lines = self.networks(data)
        assert networks == []
        assert len(lines) == 1 and "33 bytes" in lines[0]

    def test_name_of_32_bytes_stays(self):
        data = b'network={\n ssid="' + b"x" * 32 + b'"\n psk="password1"\n}\n'
        networks, lines = self.networks(data)
        assert len(networks) == 1 and lines == []

    def test_name_of_zero_bytes_is_left_out(self):
        networks, lines = self.networks(b"network={\n ssid=0000\n}\n")
        assert networks == []
        assert len(lines) == 1

    @pytest.mark.parametrize(
        "psk",
        ['"short"', '"' + "x" * 64 + '"', '"Sterren\xe9#2024"', "0" * 63 + "g"],
    )
    def test_password_outside_the_standard_stays_with_a_line(self, psk):
        data = f'network={{\n ssid="Home"\n psk={psk}\n}}\n'.encode()
        networks, lines = self.networks(data)
        assert len(networks) == 1
        assert len(lines) == 1 and "Home" in lines[0]
        # The line does not show the password.
        assert psk.strip('"') not in lines[0]

    def test_sae_password_has_no_length_rule(self):
        data = b'network={\n ssid="W3"\n key_mgmt=SAE\n sae_password="short"\n}\n'
        networks, lines = self.networks(data)
        assert len(networks) == 1 and lines == []

    def test_no_report_function(self):
        data = b'network={\n ssid="Home"\n psk="short"\n}\n'
        assert len(pios_wifi.client_networks(data)) == 1


class TestCountry:
    def test_wpa_supplicant(self):
        assert pios_wifi.country(b"update_config=1\ncountry=be\n", b"") == "BE"

    def test_hostapd_when_wpa_supplicant_has_none(self):
        assert pios_wifi.country(b"update_config=1\n", b"country_code=US\n") == "US"

    def test_wpa_supplicant_wins(self):
        assert pios_wifi.country(b"country=NL\n", b"country_code=US\n") == "NL"

    def test_first_line_applies(self):
        assert pios_wifi.country(b"country=NL\ncountry=DE\n") == "NL"

    def test_spaces_at_the_start(self):
        assert pios_wifi.country(b"\t country=GB\r\n") == "GB"

    def test_comment_is_no_country(self):
        assert pios_wifi.country(b"#country=NL\n", b"# country_code=US\n") == ""

    def test_none(self):
        assert pios_wifi.country() == ""
        assert pios_wifi.country(b"country=1\n", b"country_code=\n") == ""


class TestSsidToBytelist:
    def test_decimal_numbers(self):
        # NetworkManager takes hexadecimal numbers as the text of the name.
        assert pios_wifi.ssid_to_bytelist(b"apollo") == "97;112;111;108;108;111;"

    def test_each_byte(self):
        assert pios_wifi.ssid_to_bytelist(b"\xff\x00\xc3\xa9") == "255;0;195;169;"


class TestEscapeKeyfileValue:
    def test_plain(self):
        assert pios_wifi.escape_keyfile_value("hunter12") == "hunter12"

    def test_semicolon_not_escaped(self):
        # GLib refuses "\\;" in a text value.
        assert pios_wifi.escape_keyfile_value("a;b") == "a;b"

    def test_backslash_escaped(self):
        assert pios_wifi.escape_keyfile_value("a\\b") == "a\\\\b"

    def test_backslash_before_semicolon(self):
        assert pios_wifi.escape_keyfile_value("\\;") == "\\\\;"

    def test_hash_not_escaped(self):
        assert pios_wifi.escape_keyfile_value("pass#word") == "pass#word"

    def test_spaces_at_the_start(self):
        assert pios_wifi.escape_keyfile_value("  a b ") == "\\s\\sa b "

    def test_tab_and_line_end(self):
        assert pios_wifi.escape_keyfile_value("a\tb\nc\rd") == "a\\tb\\nc\\rd"


class TestKeyfile:
    def test_wpa2_network(self):
        assert keyfile(b"APME", "hunter12") == (
            "[connection]\n"
            "id=APME\n"
            "uuid=x\n"
            "type=wifi\n"
            "autoconnect=true\n"
            "\n"
            "[wifi]\n"
            "mode=infrastructure\n"
            "ssid=65;80;77;69;\n"
            "\n"
            "[wifi-security]\n"
            "key-mgmt=wpa-psk\n"
            "pmf=1\n"
            "psk=hunter12\n"
            "\n"
            "[ipv4]\n"
            "method=auto\n"
            "\n"
            "[ipv6]\n"
            "method=auto\n"
        )

    def test_uuid_generated_when_not_provided(self):
        body = pios_wifi.keyfile(WpaNetwork(b"APME", "pw")).decode()
        match = re.search(r"^uuid=(.+)$", body, re.MULTILINE)
        assert match
        assert UUID_V4_RE.match(match.group(1))

    def test_open_network(self):
        for network in (
            WpaNetwork(b"Open"),
            WpaNetwork(b"Open", ""),
            WpaNetwork(b"Open", "password1", key_mgmt="NONE"),
        ):
            body = pios_wifi.keyfile(network, "x").decode()
            assert "[wifi-security]" not in body
            assert "key-mgmt" not in body
            assert "psk=" not in body

    def test_wpa3_only(self):
        body = keyfile(b"W3", "password3", key_mgmt="SAE")
        assert "[wifi-security]\nkey-mgmt=sae\npsk=password3\n" in body
        assert "pmf" not in body

    def test_wpa2_and_wpa3(self):
        body = keyfile(b"W23", "password3", key_mgmt="WPA-PSK SAE")
        assert "[wifi-security]\nkey-mgmt=wpa-psk\npmf=1\npsk=password3\n" in body

    def test_hidden(self):
        body = keyfile(b"S", "pw", hidden=True)
        assert "[wifi]\nmode=infrastructure\nssid=83;\nhidden=true\n" in body

    def test_not_hidden(self):
        assert "hidden" not in keyfile(b"S", "pw")

    def test_priority(self):
        body = keyfile(b"S", "pw", priority=5)
        assert "autoconnect=true\nautoconnect-priority=5\n\n[wifi]" in body
        assert "autoconnect-priority=-3\n" in keyfile(b"S", "pw", priority=-3)

    def test_no_priority(self):
        assert "priority" not in keyfile(b"S", "pw")
        assert "priority" not in keyfile(b"S", "pw", priority=0)

    def test_priority_stays_in_the_range_of_networkmanager(self):
        assert "autoconnect-priority=999\n" in keyfile(b"S", "pw", priority=100000)
        assert "autoconnect-priority=-999\n" in keyfile(b"S", "pw", priority=-1000)

    def test_psk_with_semicolon_hash_and_backslash(self):
        assert "psk=p;w#1\\\\x\n" in keyfile(b"S", "p;w#1\\x")

    def test_id_is_the_name(self):
        assert "id=MyNet\n" in keyfile(b"MyNet", "pw")
        assert "id=\\sCaf\u00e9\n" in keyfile(" Café".encode(), "pw")

    def test_id_is_valid_utf8_for_other_bytes(self):
        body = pios_wifi.keyfile(WpaNetwork(b"Caf\xe9\x00", "pw"), "x")
        text = body.decode("utf-8")
        assert "id=Caf\u00e9\ufffd\n" in text
        assert "ssid=67;97;102;233;0;\n" in text

    def test_password_bytes_that_are_not_utf8(self):
        psk = b"pass\xe9word".decode("utf-8", "surrogateescape")
        assert b"psk=pass\xe9word\n" in pios_wifi.keyfile(WpaNetwork(b"a", psk), "x")
