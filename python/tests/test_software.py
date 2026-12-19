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
    UISoftware,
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
    def test_ignores_keys_read_by_2_6_4(self, mock_get, _mock_head):
        mock_get.return_value = _mock_json_response(
            _manifest(
                stable=[
                    _migration_entry(
                        "3.0.0",
                        url_key="migration_v2_url",
                        sha256_url_key="migration_v2_sha256_url",
                    )
                ]
            )
        )
        assert _migration_version_info_from_manifest() is None

    @patch("PiFinder.ui.software.requests.get")
    def test_null_keys_are_no_tarball(self, mock_get, _mock_head):
        entry = _migration_entry("3.0.0", with_urls=False)
        entry[MIGRATION_URL_KEY] = None
        entry[MIGRATION_SHA256_URL_KEY] = None
        mock_get.return_value = _mock_json_response(_manifest(stable=[entry]))
        assert _migration_version_info_from_manifest() is None

    @pytest.mark.parametrize(
        "channels",
        [
            None,
            [],
            "text",
            {"stable": None, "beta": "text", "unstable": 3},
            {"stable": [None, "text", 3, [], {}]},
            {"beta": [{"available": True}]},
        ],
    )
    @patch("PiFinder.ui.software.requests.get")
    def test_odd_manifest_is_no_tarball(self, mock_get, _mock_head, channels):
        mock_get.return_value = _mock_json_response({"channels": channels})
        assert _migration_version_info_from_manifest() is None

    @patch("PiFinder.ui.software.requests.get")
    def test_odd_entries_do_not_hide_a_good_one(self, mock_get, _mock_head):
        mock_get.return_value = _mock_json_response(
            {
                "channels": {
                    "beta": [None, "text", {"available": True}],
                    "unstable": [_migration_entry("nixos-abc")],
                }
            }
        )
        assert _migration_version_info_from_manifest()["version"] == "nixos-abc"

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


@pytest.mark.unit
class TestMigrationProgressStart:
    @pytest.fixture(autouse=True)
    def _gettext(self, monkeypatch):
        monkeypatch.setattr(builtins, "_", lambda text: text, raising=False)

    def _screen(self, display_class_name, resolution):
        screen = UIMigrationProgress.__new__(UIMigrationProgress)
        screen._version_info = {"version": "3.1.3", "migration_url": _NIXOS_URL}
        screen._status = ""
        screen._terminal_failure = False
        screen._status_layout = MagicMock()
        screen.display_class = type(display_class_name, (), {})()
        screen.display_class.resolution = resolution
        return screen

    @patch("PiFinder.ui.software.sys_utils")
    def test_other_display_ends_the_screen(self, mock_sys_utils):
        screen = self._screen("DisplayST7789", (240, 240))
        screen._start_migration()
        mock_sys_utils.start_nixos_migration.assert_not_called()
        assert screen._status == "Not supported"
        screen._status_layout.set_text.assert_called_with("Not supported")
        assert screen._failed()

    @patch("PiFinder.ui.software.sys_utils")
    def test_start_error_ends_the_screen(self, mock_sys_utils):
        mock_sys_utils.start_nixos_migration.side_effect = ValueError("no checksum")
        screen = self._screen("DisplaySSD1351", (128, 128))
        screen._start_migration()
        assert screen._status == "Failed: no checksum"
        assert screen._failed()

    @patch("PiFinder.ui.software.sys_utils")
    def test_supported_display_starts(self, mock_sys_utils):
        screen = self._screen("DisplaySSD1351", (128, 128))
        screen._start_migration()
        info = mock_sys_utils.start_nixos_migration.call_args.args[0]
        assert info["display_class"] == "DisplaySSD1351"
        assert info["display_resolution"] == [128, 128]
        assert not screen._failed()

    @patch("PiFinder.ui.software.time.sleep")
    @patch("PiFinder.ui.software.sys_utils")
    def test_terminal_failure_ignores_stale_progress_file(
        self, mock_sys_utils, _mock_sleep
    ):
        mock_sys_utils.start_nixos_migration.side_effect = ValueError("no checksum")
        mock_sys_utils.get_migration_progress.return_value = {
            "percent": 40,
            "status": "FAILED: stale error",
        }
        screen = self._screen("DisplaySSD1351", (128, 128))
        screen._progress = -1
        screen.display_class.titlebar_height = 16
        screen.display_class.resY = 128
        screen.clear_screen = MagicMock()
        screen.screen_update = MagicMock()
        screen.draw = MagicMock()
        screen.fonts = MagicMock()
        screen.colors = MagicMock()
        screen._LEFT_ARROW = "<"

        screen._start_migration()
        screen.update()

        mock_sys_utils.get_migration_progress.assert_not_called()
        assert screen._status == "Failed: no checksum"
        assert screen._progress == -1


@pytest.mark.unit
class TestGateOffer:
    def _screen(self):
        screen = UISoftware.__new__(UISoftware)
        screen._migration_offered = False
        screen._release_version = "-.-.-"
        screen._trigger_migration = MagicMock()
        return screen

    @patch("PiFinder.ui.software.requests.get")
    @patch("PiFinder.ui.software._migration_version_info_from_manifest")
    @patch("PiFinder.ui.software._fetch_migration_config")
    def test_open_gate_offers_one_time(self, mock_config, mock_info, mock_get):
        mock_config.return_value = {MIGRATION_GATE_FLAG: True}
        mock_info.return_value = {"version": "3.1.3", "migration_url": _NIXOS_URL}
        release = MagicMock()
        release.status_code = 200
        release.text = "2.6.5\n"
        mock_get.return_value = release
        screen = self._screen()

        screen.get_release_version()
        screen._trigger_migration.assert_called_once_with(mock_info.return_value)
        assert screen._release_version == "-.-.-"

        # After Cancel the screen checks again. It shows the usual update.
        screen.get_release_version()
        screen._trigger_migration.assert_called_once()
        assert screen._release_version == "2.6.5"

    @patch("PiFinder.ui.software.requests.get")
    @patch("PiFinder.ui.software._migration_version_info_from_manifest")
    @patch("PiFinder.ui.software._fetch_migration_config")
    def test_open_gate_without_tarball(self, mock_config, mock_info, mock_get):
        mock_config.return_value = {MIGRATION_GATE_FLAG: True}
        mock_info.return_value = None
        release = MagicMock()
        release.status_code = 200
        release.text = "2.6.5\n"
        mock_get.return_value = release
        screen = self._screen()

        screen.get_release_version()
        screen._trigger_migration.assert_not_called()
        assert screen._release_version == "2.6.5"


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
        patch.object(calc, "get_kept_download_gb", return_value=0.0),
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


@pytest.mark.unit
def test_migration_kept_download_counts_as_free(tmp_path):
    """A second run after a download has less free space and still passes."""
    calc = _load_migration_calc()
    tarball = tmp_path / "tarball"
    part = tmp_path / "tarball.part"
    tarball.write_bytes(b"x" * 1024)
    assert calc.get_kept_download_gb((str(tarball), str(part))) == 1024 / 1024**3
    with (
        patch.object(calc, "get_model", return_value="Raspberry Pi 4 Model B Rev 1.4"),
        patch.object(calc, "get_ram_mb", return_value=1849),
        patch.object(calc, "get_sd_size_bytes", return_value=15_931_539_456),
        patch.object(calc, "get_free_space_gb", return_value=3.2),
        patch.object(calc, "get_kept_download_gb", return_value=1.1),
        patch.object(calc, "get_wifi_mode", return_value="Client"),
        patch.object(calc, "get_root_source", return_value=calc.EXPECTED_ROOT),
        patch.object(
            calc, "get_partition_count", return_value=calc.EXPECTED_PARTITION_COUNT
        ),
        patch.object(Path, "is_block_device", return_value=True),
    ):
        checks = calc.check_all("DisplaySSD1351", "128x128")
    assert checks["free_ok"] is True
    assert checks["free_gb"] == 4.3
