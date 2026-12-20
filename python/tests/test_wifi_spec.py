"""The IEEE 802.11 rules for the SSID and the password of a WiFi network."""

import pytest

from PiFinder import wifi_spec

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "ssid, hidden",
    [
        (b"", True),
        (b"\0", True),
        (b"\0" * 32, True),
        (b"Home", False),
        (b" ", False),
        (b"\0Home", False),
        (b"\xff", False),
    ],
)
def test_is_hidden_ssid(ssid, hidden):
    assert wifi_spec.is_hidden_ssid(ssid) is hidden


@pytest.mark.parametrize(
    "ssid, valid",
    [
        (b"", False),
        (b"x", True),
        (b"x" * 32, True),
        (b"x" * 33, False),
        ("é".encode() * 16, True),  # 32 bytes
        ("é".encode() * 17, False),  # 34 bytes
        ("🔭".encode() * 8, True),  # 4 bytes each
        ("🔭".encode() * 8 + b"x", False),
        # Any byte value is permitted.
        (b" Home ", True),
        (b"   ", True),
        (b"Line\nBreak", True),
        (b"Null\0Byte", True),
        (b"\xff\xfe", True),
        (bytes(range(32)), True),
    ],
)
def test_is_valid_ssid(ssid, valid):
    assert wifi_spec.is_valid_ssid(ssid) is valid


@pytest.mark.parametrize(
    "ssid, text",
    [
        (b"Home", "Home"),
        (b" Home ", " Home "),
        ("Café 🔭".encode(), "Café 🔭"),
        # Not UTF-8: each byte is an ISO 8859-1 character.
        ("Café".encode("iso-8859-1"), "Café"),
        (b"Bad\x80Utf8", "Bad�Utf8"),  # 0x80 is a C1 control character
        (b"Line\nBreak", "Line�Break"),
        (b"Tab\tNull\0Del\x7f", "Tab�Null�Del�"),
        ("a​b".encode(), "a�b"),  # zero width space
    ],
)
def test_ssid_text(ssid, text):
    assert wifi_spec.ssid_text(ssid) == text


@pytest.mark.parametrize(
    "ssid",
    [b"Home", "Café".encode(), "Café".encode("iso-8859-1"), b"\xff" * 32],
)
def test_form_ssid_uses_the_bytes_of_the_shown_name(ssid):
    assert wifi_spec.form_ssid(wifi_spec.ssid_text(ssid), ssid.hex()) == ssid


@pytest.mark.parametrize(
    "text, ssid_hex, ssid",
    [
        ("Home", "", b"Home"),
        ("Café", "", "Café".encode()),
        (" Home ", "", b" Home "),
        # The user changed the name after a click on the list.
        ("Cafe", "Café".encode("iso-8859-1").hex(), b"Cafe"),
        # Wrong hexadecimal text.
        ("Home", "zz", b"Home"),
        ("Home", "486", b"Home"),
        ("", "", b""),
        ("", "00", b""),
    ],
)
def test_form_ssid_uses_the_text_otherwise(text, ssid_hex, ssid):
    assert wifi_spec.form_ssid(text, ssid_hex) == ssid


@pytest.mark.parametrize(
    "password, passphrase, psk",
    [
        ("", False, False),
        ("1234567", False, False),
        ("12345678", True, True),
        ("x" * 63, True, True),
        (" " * 8, True, True),
        ("~" * 8, True, True),
        (" !\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~", True, True),
        # 64 characters are a key: hexadecimal digits only.
        ("0123456789abcdefABCDEF" * 2 + "0" * 20, False, True),
        ("a" * 64, False, True),
        ("g" * 64, False, False),
        ("a" * 65, False, False),
        # Outside ASCII 32 to 126.
        ("pässword1", False, False),
        ("pass\nword1", False, False),
        ("pass\tword1", False, False),
        ("pass\x7fword1", False, False),
        ("pass word", False, False),
    ],
)
def test_passphrase_and_psk(password, passphrase, psk):
    assert wifi_spec.is_valid_passphrase(password) is passphrase
    assert wifi_spec.is_valid_psk(password) is psk
