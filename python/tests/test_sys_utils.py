import subprocess

import pytest

try:
    from PiFinder import sys_utils

    @pytest.mark.unit
    def test_wpa_supplicant_parsing():
        # This could be read from a file or passed from another function
        wpa_supplicant_example = """
        ctrl_interface=DIR=/var/run/wpa_supplicant GROUP=netdev
        update_config=1
        country=US

        network={
            ssid="My Home Network"
            psk="password123"
            key_mgmt=WPA-PSK
        }

        network={
            ssid="Work Network"
            psk="compl3x=p@ssw0rd!"
            key_mgmt=WPA-PSK
        }
        """
        wpa_list = [
            line.strip()
            for line in wpa_supplicant_example.strip().split("\n")
            if line.strip()
        ]
        result = sys_utils.Network._parse_wpa_supplicant(wpa_list)
        assert result[1]["psk"] == "compl3x=p@ssw0rd!"

        example2 = """
        ctrl_interface=DIR=/var/run/wpa_supplicant GROUP=netdev
        update_config=1

















        network={
                ssid="testytest"
                psk="oesrucoeahu1234"
                key_mgmt=WPA-PSK
        }

        network={
                ssid="00xx33"
                psk="1234@===!!!"
                key_mgmt=WPA-PSK
        }
        """
        wpa_list = [line for line in example2.split("\n") if line.strip()]
        result = sys_utils.Network._parse_wpa_supplicant(wpa_list)
        assert result[1]["psk"] == "1234@===!!!"

    @pytest.mark.unit
    def test_rewrite_hosts_standard_line():
        contents = (
            "127.0.0.1\tlocalhost\n"
            "::1\t\tlocalhost ip6-localhost ip6-loopback\n"
            "127.0.1.1\tpifinder\n"
        )
        result = sys_utils.Network._rewrite_hosts(contents, "pf-rich")
        assert "127.0.1.1\tpf-rich\n" in result
        assert "pifinder" not in result
        assert "127.0.0.1\tlocalhost\n" in result

    @pytest.mark.unit
    def test_rewrite_hosts_preserves_aliases_and_spacing():
        contents = "  127.0.1.1   pifinder pifinder.local  # primary\n"
        result = sys_utils.Network._rewrite_hosts(contents, "pf-rich")
        assert result == "  127.0.1.1   pf-rich pifinder.local  # primary\n"

    @pytest.mark.unit
    def test_rewrite_hosts_appends_when_missing():
        contents = "127.0.0.1\tlocalhost\n"
        result = sys_utils.Network._rewrite_hosts(contents, "pf-rich")
        assert result.endswith("127.0.1.1\tpf-rich\n")
        assert "127.0.0.1\tlocalhost\n" in result

    @pytest.mark.unit
    def test_rewrite_hosts_appends_with_missing_trailing_newline():
        contents = "127.0.0.1\tlocalhost"
        result = sys_utils.Network._rewrite_hosts(contents, "pf-rich")
        assert result == "127.0.0.1\tlocalhost\n127.0.1.1\tpf-rich\n"

    @pytest.mark.unit
    def test_rewrite_hosts_ignores_commented_line():
        contents = "# 127.0.1.1 oldname\n127.0.0.1\tlocalhost\n"
        result = sys_utils.Network._rewrite_hosts(contents, "pf-rich")
        # commented line is untouched; a real 127.0.1.1 entry is appended
        assert "# 127.0.1.1 oldname\n" in result
        assert result.endswith("127.0.1.1\tpf-rich\n")

    @pytest.mark.unit
    def test_upgrade_progress_missing_status_failed_service(tmp_path, monkeypatch):
        monkeypatch.setattr(sys_utils, "UPGRADE_STATUS_FILE", tmp_path / "missing")
        monkeypatch.setattr(sys_utils, "_upgrade_service_state", lambda: "failed")

        assert sys_utils.get_upgrade_progress()["phase"] == "failed"

    @pytest.mark.unit
    def test_upgrade_progress_stale_downloading_failed_service(tmp_path, monkeypatch):
        status = tmp_path / "upgrade-status"
        status.write_text("downloading 1/10 paths")
        monkeypatch.setattr(sys_utils, "UPGRADE_STATUS_FILE", status)
        monkeypatch.setattr(sys_utils, "_upgrade_service_state", lambda: "failed")

        assert sys_utils.get_upgrade_progress()["phase"] == "failed"

    @pytest.mark.unit
    def test_upgrade_progress_missing_status_active_service(tmp_path, monkeypatch):
        monkeypatch.setattr(sys_utils, "UPGRADE_STATUS_FILE", tmp_path / "missing")
        monkeypatch.setattr(sys_utils, "_upgrade_service_state", lambda: "active")

        assert sys_utils.get_upgrade_progress()["phase"] == "starting"

    @pytest.mark.unit
    def test_upgrade_progress_installing(tmp_path, monkeypatch):
        status = tmp_path / "status"
        monkeypatch.setattr(sys_utils, "UPGRADE_STATUS_FILE", status)
        monkeypatch.setattr(sys_utils, "_upgrade_service_state", lambda: "activating")
        status.write_text("installing 12/45 pifinder-src-0.0.1")
        got = sys_utils.get_upgrade_progress()
        assert got["phase"] == "installing"
        assert (got["done"], got["total"], got["unit"]) == (12, 45, "paths")
        assert got["percent"] == 26
        assert got["item"] == "pifinder-src-0.0.1"

    @pytest.mark.unit
    def test_upgrade_progress_full_card(tmp_path, monkeypatch):
        status = tmp_path / "status"
        monkeypatch.setattr(sys_utils, "UPGRADE_STATUS_FILE", status)
        monkeypatch.setattr(sys_utils, "_upgrade_service_state", lambda: "failed")
        status.write_text("nospace 900 100")
        got = sys_utils.get_upgrade_progress()
        assert (got["phase"], got["total"], got["done"]) == ("nospace", 900, 100)
        assert sys_utils.get_upgrade_state() == sys_utils.UPGRADE_STATE_FAILED
        status.write_text("nospace")
        assert sys_utils.get_upgrade_progress()["phase"] == "nospace"

    @pytest.mark.unit
    def test_upgrade_progress_freeing(tmp_path, monkeypatch):
        status = tmp_path / "status"
        monkeypatch.setattr(sys_utils, "UPGRADE_STATUS_FILE", status)
        monkeypatch.setattr(sys_utils, "_upgrade_service_state", lambda: "activating")
        status.write_text("freeing")
        assert sys_utils.get_upgrade_progress()["phase"] == "freeing"
        assert sys_utils.get_upgrade_state() == sys_utils.UPGRADE_STATE_RUNNING
        # A stale status of a service that stopped is a failure.
        monkeypatch.setattr(sys_utils, "_upgrade_service_state", lambda: "failed")
        assert sys_utils.get_upgrade_progress()["phase"] == "failed"

    @pytest.mark.unit
    def test_rollback_list_shows_the_boot_default_only_on_request(tmp_path):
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

    @pytest.mark.unit
    def test_upgrade_progress_checking_and_patching(tmp_path, monkeypatch):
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

    @pytest.mark.unit
    @pytest.mark.parametrize("returncode, expected", [(0, True), (1, False)])
    def test_switch_camera_returns_the_script_result(monkeypatch, returncode, expected):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, returncode, "", "Unknown camera")

        monkeypatch.setattr(sys_utils, "_run", fake_run)

        assert sys_utils.switch_cam_imx296() is expected
        assert calls == [["sudo", "pifinder-switch-camera", "imx296"]]

except (ImportError, ValueError):
    pass
