"""The user backup of the device (sys_utils_base): the user files and the
names of the device, and a restore that writes only the user files."""

import zipfile

import pytest

from PiFinder import sys_utils_base, utils

pytestmark = pytest.mark.unit


@pytest.fixture
def device(tmp_path, monkeypatch):
    """A device in tmp_path: the root folder is tmp_path / "root"."""
    root = tmp_path / "root"
    data = root / "home" / "pifinder" / "PiFinder_data"
    (data / "obslists").mkdir(parents=True)
    (data / "config.json").write_text('{"version": 1}')
    (data / "observations.db").write_bytes(b"observations")
    (data / "obslists" / "galaxies.txt").write_text("M31\n")
    names = tmp_path / "var"
    names.mkdir()
    monkeypatch.setattr(utils, "data_dir", data)
    monkeypatch.setattr(sys_utils_base, "BACKUP_PATH", str(data / "backup.zip"))
    monkeypatch.setattr(sys_utils_base, "AP_NAME_FILE", names / "ap_name")
    monkeypatch.setattr(sys_utils_base, "HOSTNAME_FILE", names / "hostname")
    monkeypatch.setattr(sys_utils_base, "ROOT", root)
    return root, data, names


DATA = "home/pifinder/PiFinder_data"


def entries(path):
    with zipfile.ZipFile(path) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def make_zip(path, files):
    with zipfile.ZipFile(path, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return str(path)


def test_the_backup_has_the_user_files_and_the_names(device):
    _root, _data, names = device
    (names / "ap_name").write_text(" Dob 12 \n")
    (names / "hostname").write_text("dob\n")
    assert entries(sys_utils_base.backup_userdata()) == {
        f"{DATA}/config.json": b'{"version": 1}',
        f"{DATA}/observations.db": b"observations",
        f"{DATA}/obslists/galaxies.txt": b"M31\n",
        "pifinder-names/ap_name": b" Dob 12 \n",
        "pifinder-names/hostname": b"dob\n",
    }


def test_a_name_that_the_user_did_not_set_is_not_in_the_backup(device):
    _root, _data, names = device
    (names / "hostname").write_text("\n")
    backup = entries(sys_utils_base.backup_userdata())
    assert not any(name.startswith("pifinder-names/") for name in backup)


def test_restore_writes_the_user_files_and_gives_the_names(device, tmp_path):
    _root, data, _names = device
    zip_path = make_zip(
        tmp_path / "in.zip",
        {
            f"{DATA}/config.json": '{"version": 2}',
            f"{DATA}/obslists/new.txt": "M33\n",
            "pifinder-names/ap_name": " Dob 12 \nsecond line\n",
            "pifinder-names/hostname": "dob\n",
        },
    )
    assert sys_utils_base.restore_userdata(zip_path) == {
        "ap_name": " Dob 12 ",
        "hostname": "dob",
    }
    assert (data / "config.json").read_text() == '{"version": 2}'
    assert (data / "obslists" / "new.txt").read_text() == "M33\n"
    assert (data / "observations.db").read_bytes() == b"observations"


def test_a_backup_and_a_restore_give_the_same_data(device):
    _root, data, names = device
    (names / "hostname").write_text("dob\n")
    zip_path = sys_utils_base.backup_userdata()
    (data / "config.json").write_text("changed")
    assert sys_utils_base.restore_userdata(zip_path) == {"hostname": "dob"}
    assert (data / "config.json").read_text() == '{"version": 1}'


@pytest.mark.parametrize(
    "entry",
    [
        "home/pifinder/.ssh/authorized_keys",
        f"{DATA}/../.ssh/authorized_keys",
        f"{DATA}/obslists/../../.ssh/authorized_keys",
        f"{DATA}/obslists/sub/list.txt",
        f"{DATA}/other.json",
        "etc/shadow",
        "var/lib/pifinder/ap/passphrase",
        "pifinder-names/passphrase",
        "pifinder-names/sub/hostname",
    ],
)
def test_restore_writes_nothing_outside_the_user_files(device, tmp_path, entry):
    root, _data, _names = device
    before = sorted(p for p in root.rglob("*"))
    zip_path = make_zip(tmp_path / "in.zip", {entry: "evil"})
    assert sys_utils_base.restore_userdata(zip_path) == {}
    assert sorted(p for p in root.rglob("*")) == before
