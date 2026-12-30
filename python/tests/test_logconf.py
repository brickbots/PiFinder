"""Logging-config presets: shipped presets and presets that the user uploads.

The shipped presets are in the source tree, which is read-only on NixOS.
An upload goes to a writable directory in the data dir. The lookup, the
list and the active selection must find files in both directories.
"""

import io

import pytest

from PiFinder import server as server_module
from PiFinder import utils


@pytest.fixture
def logconf_dirs(monkeypatch, tmp_path):
    shipped = tmp_path / "shipped"
    user = tmp_path / "data" / "log_configs"
    shipped.mkdir()
    (shipped / "logconf_default.json").write_text("{}")
    (shipped / "logconf_debug.json").write_text("{}")
    monkeypatch.setattr(utils, "logconf_dir", shipped)
    monkeypatch.setattr(utils, "user_logconf_dir", user)
    monkeypatch.setattr(utils, "_active_logconf_file", tmp_path / "data" / "log_config")
    return shipped, user


@pytest.mark.unit
class TestLookup:
    def test_list_has_shipped_and_uploaded_presets(self, logconf_dirs):
        _, user = logconf_dirs
        user.mkdir(parents=True)
        (user / "logconf_mine.json").write_text("{}")
        (user / "notes.json").write_text("{}")
        assert utils.available_logconfs() == [
            "logconf_debug.json",
            "logconf_default.json",
            "logconf_mine.json",
        ]

    def test_list_works_without_the_user_directory(self, logconf_dirs):
        assert utils.available_logconfs() == [
            "logconf_debug.json",
            "logconf_default.json",
        ]

    def test_an_uploaded_preset_can_be_active(self, logconf_dirs):
        _, user = logconf_dirs
        user.mkdir(parents=True)
        (user / "logconf_mine.json").write_text("{}")
        utils.set_active_logconf("logconf_mine.json")
        assert utils.active_logconf_name() == "logconf_mine.json"
        assert utils.active_logconf_path() == user / "logconf_mine.json"

    def test_a_missing_active_preset_falls_back_to_the_default(self, logconf_dirs):
        shipped, _ = logconf_dirs
        utils._active_logconf_file.parent.mkdir(parents=True)
        utils._active_logconf_file.write_text("logconf_gone.json\n")
        assert utils.active_logconf_name() == "logconf_default.json"
        assert utils.active_logconf_path() == shipped / "logconf_default.json"

    @pytest.mark.parametrize(
        "name",
        ["evil.json", "logconf_x.txt", "logconf_/../x.json", "../logconf_x.json"],
    )
    def test_bad_names_are_refused(self, logconf_dirs, name):
        assert utils.find_logconf(name) is None
        with pytest.raises(ValueError):
            utils.set_active_logconf(name)


@pytest.fixture
def client(logconf_dirs):
    server = server_module.Server()
    server.app.testing = True
    test_client = server.app.test_client()
    with test_client.session_transaction() as session:
        session["authenticated"] = True
    return test_client


def _upload(client, filename, content=b"{}"):
    return client.post(
        "/logs/upload_config",
        data={"config_file": (io.BytesIO(content), filename)},
        content_type="multipart/form-data",
    ).get_json()


@pytest.mark.unit
class TestUpload:
    def test_upload_goes_to_the_user_directory(self, client, logconf_dirs):
        shipped, user = logconf_dirs
        result = _upload(client, "logconf_mine.json", b'{"version": 1}')
        assert result == {"status": "ok", "file": "logconf_mine.json"}
        assert (user / "logconf_mine.json").read_bytes() == b'{"version": 1}'
        assert not (shipped / "logconf_mine.json").exists()
        assert "logconf_mine.json" in utils.available_logconfs()

    def test_upload_drops_a_directory_part(self, client, logconf_dirs):
        _, user = logconf_dirs
        result = _upload(client, "../../logconf_mine.json")
        assert result["status"] == "ok"
        assert (user / "logconf_mine.json").is_file()

    def test_upload_refuses_a_bad_name(self, client, logconf_dirs):
        _, user = logconf_dirs
        assert _upload(client, "evil.json")["status"] == "error"
        assert not user.exists()

    def test_upload_refuses_the_name_of_a_shipped_preset(self, client, logconf_dirs):
        _, user = logconf_dirs
        assert _upload(client, "logconf_default.json")["status"] == "error"
        assert not (user / "logconf_default.json").exists()

    def test_upload_refuses_a_second_upload_with_the_same_name(self, client):
        assert _upload(client, "logconf_mine.json")["status"] == "ok"
        assert _upload(client, "logconf_mine.json")["status"] == "error"


@pytest.mark.unit
def test_a_preset_switch_needs_no_restart(client, logconf_dirs):
    result = client.post(
        "/logs/switch_config", data={"logconf_file": "logconf_debug.json"}
    )
    assert result.get_json() == {"status": "ok"}
    assert utils.active_logconf_name() == "logconf_debug.json"
