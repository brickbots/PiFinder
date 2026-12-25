"""
The rules of IEEE 802.11 for the name (SSID) and the password of a WiFi
client network.

- An SSID is 0 to 32 bytes (IEEE 802.11-2020, 9.4.2.2). Any byte value is
  permitted, and UTF-8 is not guaranteed. A space at the start or the end is
  part of the name.
- An access point that hides its name sends an SSID of 0 bytes, or of zero
  bytes only. A NetworkManager profile needs 1 to 32 bytes.
- A WPA or WPA2 password is a passphrase of 8 to 63 ASCII characters, 32 to 126
  (IEEE 802.11-2020, J.4.1), or the key itself as 64 hexadecimal digits.

The web page shows the name as text and sends the bytes back as hexadecimal,
so that a name that is not UTF-8 is saved with its true bytes.

Standard library only: net_policy.py uses it without the app.
"""

import string

SSID_MAX_BYTES = 32
PASSPHRASE_MIN = 8
PASSPHRASE_MAX = 63
PSK_HEX_DIGITS = 64


def is_hidden_ssid(ssid: bytes) -> bool:
    """True for the SSID of an access point that hides its name."""
    return not ssid.strip(b"\0")


def is_valid_ssid(ssid: bytes) -> bool:
    """True for an SSID that a NetworkManager profile accepts."""
    return 1 <= len(ssid) <= SSID_MAX_BYTES


def ssid_text(ssid: bytes) -> str:
    """
    The SSID as text to show. UTF-8, else ISO 8859-1 (the last choice of
    NetworkManager). A character that cannot be shown becomes U+FFFD.
    """
    try:
        text = ssid.decode("utf-8")
    except UnicodeDecodeError:
        text = ssid.decode("iso-8859-1")
    return "".join(c if c.isprintable() else "�" for c in text)


def form_ssid(text: str, ssid_hex: str = "") -> bytes:
    """
    The SSID of the add form. `ssid_hex` holds the bytes of a network from the
    scan list. It applies only while the name field still shows that network.
    """
    try:
        ssid = bytes.fromhex(ssid_hex)
    except ValueError:
        ssid = b""
    if ssid and ssid_text(ssid) == text:
        return ssid
    return text.encode("utf-8")


def is_valid_passphrase(passphrase: str) -> bool:
    """8 to 63 ASCII characters from 32 (space) to 126 (~)."""
    return PASSPHRASE_MIN <= len(passphrase) <= PASSPHRASE_MAX and all(
        " " <= c <= "~" for c in passphrase
    )


def is_valid_psk(password: str) -> bool:
    """A WPA passphrase, or the key as 64 hexadecimal digits."""
    if len(password) == PSK_HEX_DIGITS:
        return all(c in string.hexdigits for c in password)
    return is_valid_passphrase(password)
