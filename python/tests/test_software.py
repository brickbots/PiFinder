import builtins
import importlib.util
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest
import requests

from PiFinder.ui.software import (
    update_needed,
    _strip_markdown,
    MIGRATION_GATE_FLAG,
    MIGRATION_SHA256_URL_KEY,
    MIGRATION_URL_KEY,
    _fetch_migration_config,
    _fetch_update_manifest,
    _migration_gate_open,
    _migration_version_info_from_manifest,
    _UNLOCK_SEQUENCE,
    UIMigrationConfirm,
    UIMigrationProgress,
    on_battery,
)
from PiFinder.types.hardware import BatteryState, ChargeStatus
from PiFinder.ui.base import UIModule


_NIXOS_URL = "https://example.invalid/pifinder-nixos.tar.zst"


@pytest.mark.unit
class TestUpdateNeeded:
    def test_newer_version_available(self):
        assert update_needed("2.3.0", "2.4.0") is True

    def test_same_version(self):
        assert update_needed("2.4.0", "2.4.0") is False

    def test_older_version(self):
        assert update_needed("2.5.0", "2.4.0") is False

    def test_major_version_bump(self):
        assert update_needed("1.9.9", "2.0.0") is True

    def test_patch_bump(self):
        assert update_needed("2.4.0", "2.4.1") is True

    def test_garbage_input_returns_true(self):
        assert update_needed("garbage", "2.4.0") is True

    def test_empty_string_returns_true(self):
        assert update_needed("", "") is True

    def test_partial_version_returns_true(self):
        assert update_needed("2.4", "2.5.0") is True

    def test_unknown_returns_true(self):
        assert update_needed("2.4.0", "Unknown") is True


@pytest.mark.unit
class TestUnlockSequence:
    def test_sequence_length(self):
        assert len(_UNLOCK_SEQUENCE) == 7

    def test_sequence_content(self):
        assert _UNLOCK_SEQUENCE == ["square"] * 7


@pytest.mark.unit
class TestStripMarkdown:
    def test_removes_headings(self):
        assert _strip_markdown("# Hello") == "Hello"
        assert _strip_markdown("## Sub") == "Sub"

    def test_removes_bold(self):
        assert _strip_markdown("**bold**") == "bold"

    def test_removes_italic(self):
        assert _strip_markdown("*italic*") == "italic"

    def test_removes_links(self):
        assert _strip_markdown("[text](http://example.com)") == "text"

    def test_removes_backticks(self):
        assert _strip_markdown("`code`") == "code"

    def test_preserves_plain_text(self):
        assert _strip_markdown("Hello world") == "Hello world"

    def test_multiline(self):
        md = "# Title\n\nSome **bold** text.\n- item"
        result = _strip_markdown(md)
        assert "Title" in result
        assert "bold" in result
        assert "**" not in result


def _mock_json_response(payload, status_code=200):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = payload
    return resp


def _mock_invalid_json_response(status_code=200):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.side_effect = ValueError("not json")
    return resp


@pytest.mark.unit
class TestFetchMigrationConfig:
    @patch("PiFinder.ui.software.requests.get")
    def test_returns_dict_when_gate_open_and_url_set(self, mock_get):
        payload = {"nixos_for_everyone": True, "nixos_url": _NIXOS_URL}
        mock_get.return_value = _mock_json_response(payload)
        assert _fetch_migration_config() == payload

    @patch("PiFinder.ui.software.requests.get")
    def test_returns_dict_when_gate_closed(self, mock_get):
        # Gate check is the caller's job; fetch just parses the JSON.
        payload = {"nixos_for_everyone": False}
        mock_get.return_value = _mock_json_response(payload)
        assert _fetch_migration_config() == payload

    @patch("PiFinder.ui.software.requests.get")
    def test_returns_dict_without_url(self, mock_get):
        # The tarball comes from the manifest now, so the gate no longer needs a
        # nixos_url — only the nixos_for_everyone flag matters to the caller.
        payload = {"nixos_for_everyone": True}
        mock_get.return_value = _mock_json_response(payload)
        assert _fetch_migration_config() == payload

    @patch("PiFinder.ui.software.requests.get")
    def test_returns_none_on_http_error(self, mock_get):
        mock_get.return_value = _mock_json_response(
            {"nixos_for_everyone": True, "nixos_url": _NIXOS_URL}, status_code=404
        )
        assert _fetch_migration_config() is None

    @patch("PiFinder.ui.software.requests.get")
    def test_returns_none_on_connection_error(self, mock_get):
        mock_get.side_effect = requests.exceptions.ConnectionError
        assert _fetch_migration_config() is None

    @patch("PiFinder.ui.software.requests.get")
    def test_returns_none_on_timeout(self, mock_get):
        mock_get.side_effect = requests.exceptions.Timeout
        assert _fetch_migration_config() is None

    @patch("PiFinder.ui.software.requests.get")
    def test_returns_none_on_malformed_json(self, mock_get):
        mock_get.return_value = _mock_invalid_json_response()
        assert _fetch_migration_config() is None

    @patch("PiFinder.ui.software.requests.get")
    def test_returns_none_when_payload_is_not_object(self, mock_get):
        mock_get.return_value = _mock_json_response(["nixos_for_everyone"])
        assert _fetch_migration_config() is None


@pytest.mark.unit
class TestMigrationGateOpen:
    def test_open_when_flag_true(self):
        assert _migration_gate_open({MIGRATION_GATE_FLAG: True})

    def test_closed_when_flag_false(self):
        assert not _migration_gate_open({MIGRATION_GATE_FLAG: False})

    def test_old_flag_does_not_open_the_gate(self):
        # 2.6.3 read nixos_for_everyone; this version ignores it.
        assert not _migration_gate_open({"nixos_for_everyone": True})

    def test_closed_without_config(self):
        assert not _migration_gate_open(None)
        assert not _migration_gate_open({MIGRATION_GATE_FLAG: "yes"})


def _migration_entry(
    version="3.0.0",
    available=True,
    with_urls=True,
    url_key=MIGRATION_URL_KEY,
    sha256_url_key=MIGRATION_SHA256_URL_KEY,
):
    entry = {"version": version, "available": available}
    if with_urls:
        base = f"https://example.invalid/releases/download/v{version}"
        entry[url_key] = f"{base}/pifinder-migration-v{version}.tar.zst"
        entry[sha256_url_key] = f"{base}/pifinder-migration-v{version}.tar.zst.sha256"
    return entry


def _manifest(stable=None, beta=None, unstable=None):
    return {
        "channels": {
            "stable": stable or [],
            "beta": beta or [],
            "unstable": unstable or [],
        }
    }


@pytest.mark.unit
class TestFetchUpdateManifest:
    @patch("PiFinder.ui.software.requests.get")
    def test_returns_dict(self, mock_get):
        payload = {"channels": {}}
        mock_get.return_value = _mock_json_response(payload)
        assert _fetch_update_manifest() == payload

    @patch("PiFinder.ui.software.requests.get")
    def test_none_on_http_error(self, mock_get):
        mock_get.return_value = _mock_json_response({}, status_code=500)
        assert _fetch_update_manifest() is None

    @patch("PiFinder.ui.software.requests.get")
    def test_none_on_malformed_json(self, mock_get):
        mock_get.return_value = _mock_invalid_json_response()
        assert _fetch_update_manifest() is None


def _mock_head_response(size_bytes=None, status_code=200):
    resp = MagicMock()
    resp.status_code = status_code
    resp.headers = {} if size_bytes is None else {"Content-Length": str(size_bytes)}
    return resp


# Selection also HEADs the chosen tarball for its size, so requests.head is
# stubbed throughout (never hit the network from tests).
@pytest.mark.unit
@patch(
    "PiFinder.ui.software.requests.head",
    side_effect=requests.exceptions.ConnectionError,
)
class TestMigrationVersionInfoFromManifest:
    @patch("PiFinder.ui.software.requests.get")
    def test_prefers_stable(self, mock_get, _mock_head):
        mock_get.return_value = _mock_json_response(
            _manifest(
                stable=[_migration_entry("3.0.0")],
                beta=[_migration_entry("3.1.0-beta")],
                unstable=[_migration_entry("nixos-abc")],
            )
        )
        info = _migration_version_info_from_manifest()
        assert info["version"] == "3.0.0"
        assert info["type"] == "upgrade"
        assert info["migration_url"].endswith("pifinder-migration-v3.0.0.tar.zst")
        assert info["migration_sha256_url"].endswith(".sha256")

    @patch("PiFinder.ui.software.requests.get")
    def test_includes_size_when_head_succeeds(self, mock_get, mock_head):
        mock_get.return_value = _mock_json_response(
            _manifest(stable=[_migration_entry("3.0.0")])
        )
        mock_head.side_effect = None
        mock_head.return_value = _mock_head_response(size_bytes=300 * 1024 * 1024)
        info = _migration_version_info_from_manifest()
        assert info["migration_size_mb"] == 300

    @patch("PiFinder.ui.software.requests.get")
    def test_omits_size_when_head_fails(self, mock_get, _mock_head):
        mock_get.return_value = _mock_json_response(
            _manifest(stable=[_migration_entry("3.0.0")])
        )
        info = _migration_version_info_from_manifest()
        assert "migration_size_mb" not in info

    @patch("PiFinder.ui.software.requests.get")
    def test_falls_back_to_beta_when_stable_empty(self, mock_get, _mock_head):
        mock_get.return_value = _mock_json_response(
            _manifest(beta=[_migration_entry("3.1.0-beta")])
        )
        assert _migration_version_info_from_manifest()["version"] == "3.1.0-beta"

    @patch("PiFinder.ui.software.requests.get")
    def test_falls_back_to_unstable_last(self, mock_get, _mock_head):
        mock_get.return_value = _mock_json_response(
            _manifest(unstable=[_migration_entry("nixos-abc")])
        )
        assert _migration_version_info_from_manifest()["version"] == "nixos-abc"

    @patch("PiFinder.ui.software.requests.get")
    def test_skips_unavailable_entries(self, mock_get, _mock_head):
        mock_get.return_value = _mock_json_response(
            _manifest(
                stable=[_migration_entry("3.0.0", available=False)],
                beta=[_migration_entry("3.1.0-beta")],
            )
        )
        assert _migration_version_info_from_manifest()["version"] == "3.1.0-beta"

    @patch("PiFinder.ui.software.requests.get")
    def test_skips_entries_without_migration_tarball(self, mock_get, _mock_head):
        mock_get.return_value = _mock_json_response(
            _manifest(
                stable=[_migration_entry("3.0.0", with_urls=False)],
                beta=[_migration_entry("3.1.0-beta")],
            )
        )
        assert _migration_version_info_from_manifest()["version"] == "3.1.0-beta"

    @patch("PiFinder.ui.software.requests.get")
    def test_ignores_keys_read_by_2_6_3(self, mock_get, _mock_head):
        mock_get.return_value = _mock_json_response(
            _manifest(
                stable=[
                    _migration_entry(
                        "3.0.0",
                        url_key="migration_url",
                        sha256_url_key="migration_sha256_url",
                    )
                ]
            )
        )
        assert _migration_version_info_from_manifest() is None

    @patch("PiFinder.ui.software.requests.get")
    def test_none_when_no_migration_entries(self, mock_get, _mock_head):
        mock_get.return_value = _mock_json_response(_manifest())
        assert _migration_version_info_from_manifest() is None

    @patch("PiFinder.ui.software.requests.get")
    def test_none_on_network_error(self, mock_get, _mock_head):
        mock_get.side_effect = requests.exceptions.ConnectionError
        assert _migration_version_info_from_manifest() is None

    @patch("PiFinder.ui.software.requests.get")
    def test_none_when_channels_missing(self, mock_get, _mock_head):
        mock_get.return_value = _mock_json_response({"schema": 1})
        assert _migration_version_info_from_manifest() is None


def _battery(external: bool) -> BatteryState:
    return BatteryState(
        battery_voltage=3.9,
        charge_status=ChargeStatus.NOT_CHARGING,
        on_external_power=external,
        state_of_charge_pct=70,
        charge_current_ma=None,
        vbus_voltage=None,
        sys_voltage=None,
        timestamp=0.0,
    )


def _shared_state(battery):
    state = MagicMock()
    state.battery.return_value = battery
    return state


def _confirm_screen(battery) -> UIMigrationConfirm:
    screen = UIMigrationConfirm.__new__(UIMigrationConfirm)
    screen.shared_state = _shared_state(battery)
    screen._options = ["Confirm", "Cancel"]
    screen._option_index = 0
    return screen


@pytest.mark.unit
class TestMigrationPower:
    @pytest.fixture(autouse=True)
    def _gettext(self, monkeypatch):
        # The app installs gettext's _ at start; the screens call it.
        monkeypatch.setattr(builtins, "_", lambda text: text, raising=False)

    def test_no_charger_counts_as_usb_power(self):
        assert on_battery(_shared_state(None)) is False

    def test_battery_without_usb_power(self):
        assert on_battery(_shared_state(_battery(external=False))) is True

    def test_battery_with_usb_power(self):
        assert on_battery(_shared_state(_battery(external=True))) is False

    def test_confirm_hidden_on_battery(self):
        screen = _confirm_screen(_battery(external=False))
        assert screen._refresh_options() is True
        assert screen._options == ["Cancel"]
        assert screen._option_index == 0

    def test_confirm_back_when_plugged_in(self):
        screen = _confirm_screen(_battery(external=False))
        screen._refresh_options()
        screen.shared_state = _shared_state(_battery(external=True))
        assert screen._refresh_options() is False
        assert screen._options == ["Confirm", "Cancel"]


@pytest.mark.unit
class TestKeepAwake:
    def test_progress_screen_keeps_screen_awake(self):
        assert UIMigrationProgress.keep_awake is True

    def test_other_screens_may_dim(self):
        assert UIModule.keep_awake is False
        assert UIMigrationConfirm.keep_awake is False


@pytest.mark.unit
class TestMigrationProgressBack:
    def _screen(self, status, terminal=False):
        screen = UIMigrationProgress.__new__(UIMigrationProgress)
        screen._status = status
        screen._terminal_failure = terminal
        screen.remove_from_stack = MagicMock()
        return screen

    def test_back_after_script_failure(self):
        screen = self._screen("FAILED: a Raspberry Pi 4 or CM4 is needed")
        assert screen.key_left() is True
        screen.remove_from_stack.assert_called_once()

    def test_no_back_while_running(self):
        screen = self._screen("Downloading...")
        assert screen.key_left() is False
        screen.remove_from_stack.assert_not_called()

    def test_back_after_start_failure(self):
        assert self._screen("Not supported", terminal=True).key_left() is True


def _load_migration_calc():
    path = Path(__file__).parent.parent / "scripts" / "nixos_migration_calc.py"
    spec = importlib.util.spec_from_file_location("nixos_migration_calc", path)
    calc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(calc)
    return calc


@pytest.mark.unit
@pytest.mark.parametrize(
    "model,ok",
    [
        ("Raspberry Pi 4 Model B Rev 1.4", True),
        ("Raspberry Pi Compute Module 4 Rev 1.0", True),
        ("Raspberry Pi 400 Rev 1.0", False),
        ("Raspberry Pi 5 Model B Rev 1.0", False),
        ("Unknown", False),
    ],
)
def test_migration_model_check(model, ok):
    calc = _load_migration_calc()
    assert calc.model_supported(model) is ok


@pytest.mark.unit
@pytest.mark.parametrize(
    "free_gib,ok",
    [
        (4.7, True),  # a stock image on a 16 GB card of 15.9 * 10**9 bytes
        (4.0, True),  # the limit
        (3.4, False),  # a stock image on a small 16 GB card
    ],
)
def test_migration_free_space_decides(free_gib, ok):
    """A 16 GB card (14.8 GiB) passes when the free space is sufficient."""
    calc = _load_migration_calc()
    with (
        patch.object(calc, "get_model", return_value="Raspberry Pi 4 Model B Rev 1.4"),
        patch.object(calc, "get_ram_mb", return_value=1849),
        patch.object(calc, "get_sd_size_bytes", return_value=15_931_539_456),
        patch.object(calc, "get_free_space_gb", return_value=free_gib),
        patch.object(calc, "get_wifi_mode", return_value="Client"),
        patch.object(calc, "get_root_source", return_value=calc.EXPECTED_ROOT),
        patch.object(
            calc, "get_partition_count", return_value=calc.EXPECTED_PARTITION_COUNT
        ),
        patch.object(Path, "is_block_device", return_value=True),
    ):
        checks = calc.check_all("DisplaySSD1351", "128x128")
    assert checks["free_ok"] is ok
    assert checks["all_ok"] is ok
    assert checks["sd_gb"] == 15.9
    assert "sd_ok" not in checks
