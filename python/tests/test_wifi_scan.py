"""The saved WiFi scan for the Network page."""

import json

import pytest

from PiFinder import wifi_scan

pytestmark = pytest.mark.unit


def test_one_entry_for_each_name_strongest_first():
    networks = wifi_scan.seen_networks(
        [
            (b"Home", 40, True),
            (b"Cafe", 70, False),
            (b"Home", 80, True),
            (None, 90, True),
            (b"", 90, True),
            (b"\0\0", 90, True),
            ("Café".encode(), 10, True),
        ]
    )
    assert networks == [
        {"ssid": "Home", "signal": 80, "secure": True},
        {"ssid": "Cafe", "signal": 70, "secure": False},
        {"ssid": "Café", "signal": 10, "secure": True},
    ]


def test_save_and_load(tmp_path):
    path = tmp_path / "scan.json"
    networks = wifi_scan.seen_networks([(b"Home", 80, True)])
    wifi_scan.save(networks, path)
    scan = wifi_scan.load(path)
    assert scan is not None and scan["networks"] == networks
    assert path.stat().st_mode & 0o777 == 0o644
    assert [p.name for p in tmp_path.iterdir()] == ["scan.json"]


@pytest.mark.parametrize("text", [None, "", "{", "[]", '{"time": 1}'])
def test_no_or_wrong_file_is_no_scan(tmp_path, text):
    path = tmp_path / "scan.json"
    if text is not None:
        path.write_text(text)
    assert wifi_scan.load(path) is None


def test_a_wrong_entry_is_no_scan(tmp_path):
    path = tmp_path / "scan.json"
    path.write_text(json.dumps({"time": 1, "networks": [{"ssid": "x"}]}))
    assert wifi_scan.load(path) is None
