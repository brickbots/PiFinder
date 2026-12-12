import importlib.util
import subprocess
import sys
from unittest import mock

import pytest

import PiFinder

pytestmark = pytest.mark.unit

# PiFinder.sys_utils imports dbus, pam and gi (NetworkManager) at the top.
# These tests do not use them. When a module is not installed (CI, an
# x86_64 dev shell), a mock takes its place during the import.
SYSTEM_MODULES = {"dbus": ["dbus"], "pam": ["pam"], "gi": ["gi", "gi.repository"]}


@pytest.fixture
def sys_utils(monkeypatch):
    missing = [m for m in SYSTEM_MODULES if importlib.util.find_spec(m) is None]
    for module in missing:
        for name in SYSTEM_MODULES[module]:
            monkeypatch.setitem(sys.modules, name, mock.MagicMock())
    # Import a new copy of the module, and remove it after the test, so that
    # other tests never get a sys_utils with mock modules.
    monkeypatch.setitem(sys.modules, "PiFinder.sys_utils", None)
    del sys.modules["PiFinder.sys_utils"]
    monkeypatch.setattr(PiFinder, "sys_utils", None, raising=False)
    return importlib.import_module("PiFinder.sys_utils")


def test_upgrade_progress_missing_status_failed_service(
    sys_utils, tmp_path, monkeypatch
):
    monkeypatch.setattr(sys_utils, "UPGRADE_STATUS_FILE", tmp_path / "missing")
    monkeypatch.setattr(sys_utils, "_upgrade_service_state", lambda: "failed")

    assert sys_utils.get_upgrade_progress()["phase"] == "failed"


def test_upgrade_progress_stale_downloading_failed_service(
    sys_utils, tmp_path, monkeypatch
):
    status = tmp_path / "upgrade-status"
    status.write_text("downloading 1/10 paths")
    monkeypatch.setattr(sys_utils, "UPGRADE_STATUS_FILE", status)
    monkeypatch.setattr(sys_utils, "_upgrade_service_state", lambda: "failed")

    assert sys_utils.get_upgrade_progress()["phase"] == "failed"


def test_upgrade_progress_missing_status_active_service(
    sys_utils, tmp_path, monkeypatch
):
    monkeypatch.setattr(sys_utils, "UPGRADE_STATUS_FILE", tmp_path / "missing")
    monkeypatch.setattr(sys_utils, "_upgrade_service_state", lambda: "active")

    assert sys_utils.get_upgrade_progress()["phase"] == "starting"


def test_upgrade_progress_installing(sys_utils, tmp_path, monkeypatch):
    status = tmp_path / "status"
    monkeypatch.setattr(sys_utils, "UPGRADE_STATUS_FILE", status)
    monkeypatch.setattr(sys_utils, "_upgrade_service_state", lambda: "activating")
    status.write_text("installing 12/45 pifinder-src-0.0.1")
    got = sys_utils.get_upgrade_progress()
    assert got["phase"] == "installing"
    assert (got["done"], got["total"], got["unit"]) == (12, 45, "paths")
    assert got["percent"] == 26
    assert got["item"] == "pifinder-src-0.0.1"


def test_upgrade_progress_full_card(sys_utils, tmp_path, monkeypatch):
    status = tmp_path / "status"
    monkeypatch.setattr(sys_utils, "UPGRADE_STATUS_FILE", status)
    monkeypatch.setattr(sys_utils, "_upgrade_service_state", lambda: "failed")
    status.write_text("nospace 900 100")
    got = sys_utils.get_upgrade_progress()
    assert (got["phase"], got["total"], got["done"]) == ("nospace", 900, 100)
    status.write_text("nospace")
    assert sys_utils.get_upgrade_progress()["phase"] == "nospace"


def test_upgrade_progress_freeing(sys_utils, tmp_path, monkeypatch):
    status = tmp_path / "status"
    monkeypatch.setattr(sys_utils, "UPGRADE_STATUS_FILE", status)
    monkeypatch.setattr(sys_utils, "_upgrade_service_state", lambda: "activating")
    status.write_text("freeing")
    assert sys_utils.get_upgrade_progress()["phase"] == "freeing"
    # A stale status of a service that stopped is a failure.
    monkeypatch.setattr(sys_utils, "_upgrade_service_state", lambda: "failed")
    assert sys_utils.get_upgrade_progress()["phase"] == "failed"


def test_rollback_list_shows_the_boot_default_only_on_request(sys_utils, tmp_path):
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    for gen in (1, 2):
        store = tmp_path / f"store-{gen}-nixos-system-pifinder-26.05"
        store.mkdir()
        (profiles / f"system-{gen}-link").symlink_to(store)
    (profiles / "system").symlink_to(profiles / "system-2-link")
    kwargs = {
        "profile_dir": profiles,
        "labels_file": tmp_path / "labels.json",
        "ledger": tmp_path / "ledger",
    }

    plain = sys_utils.list_rollback_targets(**kwargs)
    assert [e["subtitle"].split(" ·")[0] for e in plain] == ["gen 1"]
    assert plain[0]["default"] is False

    full = sys_utils.list_rollback_targets(include_default=True, **kwargs)
    assert [e["default"] for e in full] == [True, False]
    assert full[0]["subtitle"].startswith("boots now · gen 2")


def test_upgrade_progress_checking_and_patching(sys_utils, tmp_path, monkeypatch):
    status = tmp_path / "status"
    monkeypatch.setattr(sys_utils, "UPGRADE_STATUS_FILE", status)
    monkeypatch.setattr(sys_utils, "_upgrade_service_state", lambda: "activating")
    status.write_text("checking")
    assert sys_utils.get_upgrade_progress()["phase"] == "checking"
    status.write_text("checking 400/1600")
    p = sys_utils.get_upgrade_progress()
    assert (p["phase"], p["done"], p["total"], p["unit"], p["percent"]) == (
        "checking",
        400,
        1600,
        "paths",
        25,
    )
    status.write_text("checking x/y")
    assert sys_utils.get_upgrade_progress()["total"] == 0
    status.write_text("patching 3/12")
    p = sys_utils.get_upgrade_progress()
    assert (p["phase"], p["done"], p["total"], p["unit"], p["percent"]) == (
        "patching",
        3,
        12,
        "paths",
        25,
    )
    status.write_text("patching waiting 5/12")
    p = sys_utils.get_upgrade_progress()
    assert (p["phase"], p["step"], p["done"], p["total"]) == (
        "patching",
        "waiting",
        5,
        12,
    )
    status.write_text("patching applying 2/4")
    p = sys_utils.get_upgrade_progress()
    assert (p["step"], p["done"], p["total"], p["percent"]) == (
        "applying",
        2,
        4,
        50,
    )


@pytest.mark.parametrize("returncode, expected", [(0, True), (1, False)])
def test_switch_camera_returns_the_script_result(
    sys_utils, monkeypatch, returncode, expected
):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, returncode, "", "Unknown camera")

    monkeypatch.setattr(sys_utils, "_run", fake_run)

    assert sys_utils.switch_cam_imx296() is expected
    assert calls == [["sudo", "pifinder-switch-camera", "imx296"]]
