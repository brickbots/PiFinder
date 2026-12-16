"""
Tests for the backup and restore of PiFinder.sys_utils_fake.

Each test uses its own data dir in tmp_path, never ~/PiFinder_data.
"""

import zipfile

import pytest

from PiFinder import sys_utils_fake, utils
from PiFinder.sys_utils_fake import DEVICE_DATA_DIR

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    data = tmp_path / "PiFinder_data"
    (data / "obslists").mkdir(parents=True)
    (data / "config.json").write_text('{"version": 1}')
    (data / "observations.db").write_bytes(b"observations")
    (data / "obslists" / "galaxies.txt").write_text("M31\n")
    monkeypatch.setattr(utils, "data_dir", data)
    monkeypatch.setattr(
        sys_utils_fake, "BACKUP_PATH", str(data / "PiFinder_backup.zip")
    )
    return data


def make_zip(path, files):
    with zipfile.ZipFile(path, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return str(path)


class TestBackupUserdata:
    def test_backup_creates_zip_file(self):
        backup_path = sys_utils_fake.backup_userdata()

        assert backup_path == sys_utils_fake.BACKUP_PATH
        assert zipfile.is_zipfile(backup_path)

    def test_backup_has_the_user_files_at_device_paths(self):
        with zipfile.ZipFile(sys_utils_fake.backup_userdata()) as zf:
            names = set(zf.namelist())

        assert names == {
            f"{DEVICE_DATA_DIR}/config.json",
            f"{DEVICE_DATA_DIR}/observations.db",
            f"{DEVICE_DATA_DIR}/obslists/galaxies.txt",
        }

    def test_backup_skips_a_missing_file(self, data_dir):
        (data_dir / "observations.db").unlink()

        with zipfile.ZipFile(sys_utils_fake.backup_userdata()) as zf:
            names = zf.namelist()

        assert f"{DEVICE_DATA_DIR}/observations.db" not in names

    def test_backup_replaces_an_old_backup(self, data_dir):
        (data_dir / "PiFinder_backup.zip").write_text("not a zip")

        assert zipfile.is_zipfile(sys_utils_fake.backup_userdata())

    def test_remove_backup(self, data_dir):
        sys_utils_fake.backup_userdata()
        sys_utils_fake.remove_backup()
        assert not (data_dir / "PiFinder_backup.zip").exists()
        # A second call with no backup does not raise.
        sys_utils_fake.remove_backup()


class TestRestoreUserdata:
    def test_restore_of_a_new_backup_passes(self):
        sys_utils_fake.restore_userdata(sys_utils_fake.backup_userdata())

    def test_restore_does_not_change_the_data(self, data_dir):
        backup_path = sys_utils_fake.backup_userdata()
        (data_dir / "config.json").write_text('{"version": 2}')

        with pytest.raises(ValueError):
            sys_utils_fake.restore_userdata(backup_path)
        assert (data_dir / "config.json").read_text() == '{"version": 2}'

    def test_restore_fails_with_nonexistent_file(self, tmp_path):
        missing = str(tmp_path / "missing.zip")

        with pytest.raises(FileNotFoundError, match="Backup file not found"):
            sys_utils_fake.restore_userdata(missing)

    def test_restore_fails_with_different_config(self, tmp_path):
        zip_path = make_zip(
            tmp_path / "backup.zip",
            {f"{DEVICE_DATA_DIR}/config.json": '{"version": 999}'},
        )

        with pytest.raises(ValueError, match="config.json differs"):
            sys_utils_fake.restore_userdata(zip_path)

    def test_restore_fails_with_different_obslist(self, tmp_path):
        zip_path = make_zip(
            tmp_path / "backup.zip",
            {f"{DEVICE_DATA_DIR}/obslists/galaxies.txt": "M33\n"},
        )

        with pytest.raises(ValueError, match="galaxies.txt differs"):
            sys_utils_fake.restore_userdata(zip_path)

    def test_restore_fails_with_invalid_zip_structure(self, tmp_path):
        zip_path = make_zip(tmp_path / "backup.zip", {"config.json": "{}"})

        with pytest.raises(ValueError, match="missing expected directory structure"):
            sys_utils_fake.restore_userdata(zip_path)

    def test_restore_fails_when_backup_has_extra_file(self, tmp_path):
        zip_path = make_zip(
            tmp_path / "backup.zip",
            {f"{DEVICE_DATA_DIR}/obslists/new.txt": "M1\n"},
        )

        with pytest.raises(ValueError, match="new.txt"):
            sys_utils_fake.restore_userdata(zip_path)


class TestRestoreNames:
    def test_the_names_of_the_backup_are_returned(self, tmp_path):
        zip_path = make_zip(
            tmp_path / "backup.zip",
            {
                f"{DEVICE_DATA_DIR}/config.json": '{"version": 1}',
                "pifinder-names/ap_name": " Dob \n",
                "pifinder-names/hostname": "dob\n",
            },
        )
        assert sys_utils_fake.restore_userdata(zip_path) == {
            "ap_name": " Dob ",
            "hostname": "dob",
        }

    def test_a_backup_without_names(self):
        assert sys_utils_fake.restore_userdata(sys_utils_fake.backup_userdata()) == {}
