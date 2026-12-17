"""The start of the NixOS migration script from the app (sys_utils)."""

import json
from unittest.mock import MagicMock, patch

import pytest
import requests

try:
    from PiFinder import sys_utils
except ImportError:
    # sys_utils needs wpa_cli and other commands of a PiFinder.
    pytest.skip("sys_utils does not import on this machine", allow_module_level=True)

GOOD_SHA = "0123456789abcdef" * 4
URL = "https://example.invalid/pifinder-migration.tar.zst"


def _response(text, status_code=200):
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text
    return resp


@pytest.fixture(autouse=True)
def _clean_state(tmp_path, monkeypatch):
    monkeypatch.setattr(
        sys_utils, "MIGRATION_PROGRESS_FILE", str(tmp_path / "progress.json")
    )
    monkeypatch.setattr(sys_utils, "_migration_process", None)


@pytest.mark.unit
class TestFetchMigrationSha256:
    @patch("PiFinder.sys_utils.requests.get")
    def test_sidecar_with_file_name(self, mock_get):
        mock_get.return_value = _response(f"{GOOD_SHA.upper()}  tarball.tar.zst\n")
        info = {"migration_sha256_url": URL + ".sha256"}
        assert sys_utils._fetch_migration_sha256(info) == GOOD_SHA

    @pytest.mark.parametrize(
        "body",
        [
            "",
            "\n",
            "<html><body>Not Found</body></html>",
            GOOD_SHA[:-1],
            GOOD_SHA + "0",
            "g" * 64,
        ],
    )
    @patch("PiFinder.sys_utils.requests.get")
    def test_sidecar_without_a_checksum(self, mock_get, body):
        mock_get.return_value = _response(body)
        info = {"migration_sha256_url": URL + ".sha256"}
        assert sys_utils._fetch_migration_sha256(info) == ""

    @patch("PiFinder.sys_utils.requests.get")
    def test_fallback_value_after_bad_sidecar(self, mock_get):
        mock_get.return_value = _response("", status_code=404)
        info = {"migration_sha256_url": URL + ".sha256", "migration_sha256": GOOD_SHA}
        assert sys_utils._fetch_migration_sha256(info) == GOOD_SHA

    @patch("PiFinder.sys_utils.requests.get")
    def test_fallback_value_after_network_error(self, mock_get):
        mock_get.side_effect = requests.exceptions.ConnectionError
        info = {"migration_sha256_url": URL + ".sha256", "migration_sha256": GOOD_SHA}
        assert sys_utils._fetch_migration_sha256(info) == GOOD_SHA

    @pytest.mark.parametrize("value", [None, "", "abc", 12345, "z" * 64])
    def test_bad_fallback_value(self, value):
        assert sys_utils._fetch_migration_sha256({"migration_sha256": value}) == ""

    def test_null_keys(self):
        info = {"migration_sha256_url": None, "migration_sha256": None}
        assert sys_utils._fetch_migration_sha256(info) == ""


@pytest.mark.unit
class TestStartNixosMigration:
    def _info(self):
        return {
            "version": "3.1.3",
            "migration_url": URL,
            "migration_sha256": GOOD_SHA,
            "display_class": "DisplaySSD1351",
            "display_resolution": [128, 128],
        }

    def _progress(self):
        with open(sys_utils.MIGRATION_PROGRESS_FILE) as f:
            return json.load(f)

    @pytest.mark.parametrize("url", [None, ""])
    def test_no_url(self, url):
        info = self._info()
        info["migration_url"] = url
        with patch.object(sys_utils.sh, "bash") as bash:
            with pytest.raises(ValueError):
                sys_utils.start_nixos_migration(info)
        bash.assert_not_called()

    def test_no_checksum(self):
        info = self._info()
        info["migration_sha256"] = "not a checksum"
        with patch.object(sys_utils.sh, "bash") as bash:
            with pytest.raises(ValueError):
                sys_utils.start_nixos_migration(info)
        bash.assert_not_called()

    def test_starts_the_script(self):
        with patch.object(sys_utils.sh, "bash") as bash:
            sys_utils.start_nixos_migration(self._info())
        args = bash.call_args.args
        assert args == (
            sys_utils.MIGRATION_SCRIPT,
            URL,
            GOOD_SHA,
            sys_utils.MIGRATION_PROGRESS_FILE,
            "DisplaySSD1351",
            "128x128",
        )
        assert self._progress() == {"percent": -1, "status": "Starting..."}
        assert sys_utils._migration_process is bash.return_value

    def test_no_second_run_while_one_is_active(self):
        with patch.object(sys_utils.sh, "bash") as bash:
            bash.return_value.is_alive.return_value = True
            sys_utils.start_nixos_migration(self._info())
            sys_utils._write_migration_progress(40, "Downloading...")
            sys_utils.start_nixos_migration(self._info())
        assert bash.call_count == 1
        assert self._progress() == {"percent": 40, "status": "Downloading..."}

    def test_new_run_after_the_first_ended(self):
        with patch.object(sys_utils.sh, "bash") as bash:
            bash.return_value.is_alive.return_value = False
            sys_utils.start_nixos_migration(self._info())
            sys_utils.start_nixos_migration(self._info())
        assert bash.call_count == 2

    def test_killed_script_shows_failed(self):
        with patch.object(sys_utils.sh, "bash") as bash:
            sys_utils.start_nixos_migration(self._info())
        on_done = bash.call_args.kwargs["_done"]
        sys_utils._write_migration_progress(40, "Downloading...")
        on_done(None, False, -9)
        assert self._progress() == {"percent": -1, "status": "FAILED (exit -9)"}

    def test_script_failure_text_is_kept(self):
        with patch.object(sys_utils.sh, "bash") as bash:
            sys_utils.start_nixos_migration(self._info())
        on_done = bash.call_args.kwargs["_done"]
        sys_utils._write_migration_progress(-1, "FAILED: Download failed")
        on_done(None, False, 3)
        assert self._progress()["status"] == "FAILED: Download failed"

    def test_success_leaves_the_progress(self):
        with patch.object(sys_utils.sh, "bash") as bash:
            sys_utils.start_nixos_migration(self._info())
        on_done = bash.call_args.kwargs["_done"]
        sys_utils._write_migration_progress(100, "Rebooting...")
        on_done(None, True, 0)
        assert self._progress() == {"percent": 100, "status": "Rebooting..."}
