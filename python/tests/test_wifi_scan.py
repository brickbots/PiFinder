"""The saved WiFi scan for the Network page."""

import json
import os
from pathlib import Path

import pytest

from PiFinder import wifi_scan
from PiFinder.wifi_scan import (
    AP_FLAGS_PRIVACY,
    KEY_MGMT_OWE_TM,
    KEY_MGMT_PSK,
)

pytestmark = pytest.mark.unit

CCMP = 0x8 | 0x80  # pairwise and group CCMP
WPA2 = (0, 0, CCMP | KEY_MGMT_PSK)  # flags, WPA flags, RSN flags
OPEN = (0, 0, 0)


@pytest.mark.parametrize(
    "flags, wpa_flags, rsn_flags, expected",
    [
        (0, 0, 0, False),  # open
        (0, 0, KEY_MGMT_OWE_TM, False),  # open part of an OWE transition network
        (AP_FLAGS_PRIVACY, 0, CCMP | KEY_MGMT_PSK, True),  # WPA2
        (AP_FLAGS_PRIVACY, CCMP | KEY_MGMT_PSK, 0, True),  # WPA
        (AP_FLAGS_PRIVACY, 0, CCMP | KEY_MGMT_PSK | 0x400, True),  # WPA2/WPA3
        (AP_FLAGS_PRIVACY, 0, 0, None),  # WEP
        (AP_FLAGS_PRIVACY, 0, CCMP | 0x400, None),  # WPA3 only
        (AP_FLAGS_PRIVACY, 0, CCMP | 0x200, None),  # Enterprise
        (AP_FLAGS_PRIVACY, 0, CCMP | 0x800, None),  # OWE
    ],
)
def test_needs_password(flags, wpa_flags, rsn_flags, expected):
    assert wifi_scan.needs_password(flags, wpa_flags, rsn_flags) is expected


def test_one_entry_for_each_name_strongest_first():
    networks = wifi_scan.seen_networks(
        [
            (b"Home", 40, *WPA2),
            (b"Cafe", 70, *OPEN),
            (b"Home", 80, *WPA2),
            (None, 90, *WPA2),
            (b"", 90, *WPA2),
            (b"\0\0", 90, *WPA2),
            (b"   ", 90, *WPA2),
            (b"\xff\xfe", 90, *WPA2),
            (b"Bad\x80Utf8", 90, *WPA2),
            (b"Line\nBreak", 90, *WPA2),
            (b"Null\x00Byte", 90, *WPA2),
            (b"Tab\tName", 90, *WPA2),
            (b"Del\x7fName", 90, *WPA2),
            (b"Office", 95, AP_FLAGS_PRIVACY, 0, CCMP | 0x200),
            ("Café".encode(), 10, *WPA2),
        ]
    )
    assert networks == [
        {"ssid": "Home", "signal": 80, "password": True},
        {"ssid": "Cafe", "signal": 70, "password": False},
        {"ssid": "Café", "signal": 10, "password": True},
    ]


def test_scan_file_is_in_root_owned_runtime_dir():
    assert wifi_scan.SCAN_FILE == Path("/run/pifinder-net-policy/wifi-scan.json")


def test_save_and_load(tmp_path, monkeypatch):
    def forbid_path_chmod(*_args, **_kwargs):
        raise AssertionError("save() must use os.fchmod on the open fd, not os.chmod")

    monkeypatch.setattr(os, "chmod", forbid_path_chmod)
    path = tmp_path / "scan.json"
    networks = wifi_scan.seen_networks([(b"Home", 80, *WPA2)])
    wifi_scan.save(networks, path)
    scan = wifi_scan.load(path)
    assert scan is not None and scan["networks"] == networks
    assert wifi_scan.age_minutes(scan) == 0
    assert path.stat().st_mode & 0o777 == 0o644
    assert [p.name for p in tmp_path.iterdir()] == ["scan.json"]


def test_save_cleans_up_temp_file_on_non_oserror(tmp_path, monkeypatch):
    def fail_dump(*_args, **_kwargs):
        raise KeyboardInterrupt("interrupted")

    monkeypatch.setattr(wifi_scan.json, "dump", fail_dump)
    path = tmp_path / "scan.json"
    with pytest.raises(KeyboardInterrupt):
        wifi_scan.save([], path)
    assert list(tmp_path.iterdir()) == []


def test_the_age_uses_the_monotonic_clock(monkeypatch):
    monkeypatch.setattr(wifi_scan.time, "monotonic", lambda: 1000.0)
    # A wall clock change after the scan has no effect.
    monkeypatch.setattr(wifi_scan.time, "time", lambda: 2e9)
    assert wifi_scan.age_minutes({"time": 1000.0 - 150, "networks": []}) == 2
    assert wifi_scan.age_minutes({"time": 1000.0 + 5, "networks": []}) == 0


@pytest.mark.parametrize(
    "text",
    [
        None,
        "",
        "{",
        "[]",
        '{"time": 1}',
        '{"time": NaN, "networks": []}',
        '{"time": Infinity, "networks": []}',
        '{"time": -Infinity, "networks": []}',
    ],
)
def test_no_or_wrong_file_is_no_scan(tmp_path, text):
    path = tmp_path / "scan.json"
    if text is not None:
        path.write_text(text)
    assert wifi_scan.load(path) is None


def test_a_wrong_entry_is_no_scan(tmp_path):
    path = tmp_path / "scan.json"
    path.write_text(json.dumps({"time": 1, "networks": [{"ssid": "x"}]}))
    assert wifi_scan.load(path) is None
