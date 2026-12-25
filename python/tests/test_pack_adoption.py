"""
Tests for the adoption of the kept files on a migrated card
(PiFinder/pack_adoption.py, ADR 0040).

The store is a folder under tmp_path and the Nix commands are fakes.
nixos/tests/packs runs the adoption against a real store.
"""

import base64
import errno
import fcntl
import hashlib
import os
import subprocess
from pathlib import Path, PurePosixPath

import pytest

from PiFinder import data_packs, kept_file_repairs, nixos_upgrade, pack_adoption
from PiFinder.data_packs import CATALOG_IMAGES, Shard

pytestmark = pytest.mark.unit


def _write(root, files):
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)


def _reflinks_work(folder: Path) -> bool:
    source = folder / ".probe-src"
    source.write_bytes(b"x")
    try:
        with open(source, "rb") as src, open(folder / ".probe-dst", "xb") as dst:
            fcntl.ioctl(dst.fileno(), pack_adoption.FICLONE, src.fileno())
        return True
    except OSError as exc:
        assert exc.errno in (errno.EOPNOTSUPP, errno.EXDEV, errno.EINVAL, errno.ENOTTY)
        return False


@pytest.fixture(autouse=True)
def _paths(monkeypatch, tmp_path):
    monkeypatch.setattr(pack_adoption, "GC_LOCK", tmp_path / "gc.lock")
    monkeypatch.setattr(data_packs, "ADOPTED_ROOT_DIR", tmp_path / "gcroots")
    monkeypatch.setattr(data_packs, "STATUS_FILE", tmp_path / "status.json")
    # Only root can give a file to root.
    monkeypatch.setattr(pack_adoption.os, "chown", lambda *_a: None)


def test_registration_has_the_hash_in_base16():
    shard = Shard(
        "catalog-images-0-0",
        "/nix/store/" + "a" * 32 + "-catalog-images-0-0",
        "sha256-VZPzqd5YQlMB/2TzlhQ/WC05evQ2a9wrQtrjFaX0qy0=",
        1080,
    )
    lines = pack_adoption.registration(shard).split("\n")
    assert lines[0] == shard.store_path
    assert (
        lines[1]
        == "sha256:5593f3a9de58425301ff64f396143f582d397af4366bdc2b42dae315a5f4ab2d"
    )
    assert lines[2:] == ["1080", "", "0", ""]


def test_local_shards_sort_the_kept_files(tmp_path):
    _write(
        tmp_path,
        {
            "0/M20_POSS.jpg": b"a",
            "0/M10_POSS.jpg": b"b",
            "0/M20_SDSS.jpg": b"s",
            "x/M1_POSS.jpg": b"z",
        },
    )

    shards = pack_adoption.local_shards(
        CATALOG_IMAGES, tmp_path, ["catalog-images-0-0", "catalog-images-0-2"]
    )

    assert shards == {
        "catalog-images-0-0": {
            PurePosixPath("0/M20_POSS.jpg"): tmp_path / "0/M20_POSS.jpg"
        },
        "catalog-images-0-2": {
            PurePosixPath("0/M10_POSS.jpg"): tmp_path / "0/M10_POSS.jpg"
        },
    }


def test_copy_shard_by_reflink_has_the_nar_hash_of_the_shard(tmp_path):
    if not _reflinks_work(tmp_path):
        pytest.skip("this file system has no reflinks")
    _write(tmp_path / "kept", {"0/M20_POSS.jpg": b"a1", "0/M30_POSS.jpg": b"c1"})
    files = {
        PurePosixPath(rel): tmp_path / "kept" / rel
        for rel in ["0/M20_POSS.jpg", "0/M30_POSS.jpg"]
    }
    dest = tmp_path / "store" / "shard"
    dest.parent.mkdir()

    pack_adoption.copy_shard(files, dest)

    assert data_packs.nar_hash(dest) == data_packs.nar_hash_tree(files)
    copied = dest / "0" / "M20_POSS.jpg"
    assert copied.read_bytes() == b"a1"
    assert os.stat(copied).st_mode & 0o777 == 0o444
    assert os.stat(dest / "0").st_mode & 0o777 == 0o555
    assert os.stat(copied).st_mtime == pack_adoption.STORE_TIME
    for folder, _dirs, _files in os.walk(dest):
        os.chmod(folder, 0o755)


def test_reflink_without_support_fails_unless_copy_is_allowed(monkeypatch, tmp_path):
    def no_clone(*_a):
        raise OSError(errno.EXDEV, "cross-device")

    monkeypatch.setattr(pack_adoption.fcntl, "ioctl", no_clone)
    (tmp_path / "src").write_bytes(b"data")

    with pytest.raises(OSError):
        pack_adoption.reflink(tmp_path / "src", tmp_path / "dst1")

    monkeypatch.setenv(pack_adoption.COPY_ENV, "1")
    pack_adoption.reflink(tmp_path / "src", tmp_path / "dst2")
    assert (tmp_path / "dst2").read_bytes() == b"data"


def _shard_for(tmp_path, files):
    nar_hash, nar_size = data_packs.nar_hash_tree(files)
    store = tmp_path / "store"
    store.mkdir(exist_ok=True)
    return Shard(
        "catalog-images-0-0", str(store / "x-catalog-images-0-0"), nar_hash, nar_size
    )


def test_adopt_shard_keeps_files_that_differ(monkeypatch, tmp_path):
    _write(tmp_path / "kept", {"0/M20_POSS.jpg": b"a1"})
    files = {PurePosixPath("0/M20_POSS.jpg"): tmp_path / "kept/0/M20_POSS.jpg"}
    shard = _shard_for(
        tmp_path, {PurePosixPath("0/M20_POSS.jpg"): tmp_path / "kept/0/M20_POSS.jpg"}
    )
    (tmp_path / "kept/0/M20_POSS.jpg").write_bytes(b"other")
    monkeypatch.setattr(pack_adoption, "path_valid", lambda path: False)

    assert not pack_adoption.adopt_shard(shard, files)

    assert (tmp_path / "kept/0/M20_POSS.jpg").exists()
    assert not Path(shard.store_path).exists()


def test_adopt_shard_registers_roots_and_deletes_the_originals(monkeypatch, tmp_path):
    monkeypatch.setenv(pack_adoption.COPY_ENV, "1")
    _write(tmp_path / "kept", {"0/M20_POSS.jpg": b"a1"})
    files = {PurePosixPath("0/M20_POSS.jpg"): tmp_path / "kept/0/M20_POSS.jpg"}
    shard = _shard_for(tmp_path, files)
    monkeypatch.setattr(pack_adoption, "path_valid", lambda path: False)
    commands = []

    def command(args, **kwargs):
        commands.append((args, kwargs.get("input_text")))
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(nixos_upgrade, "command", command)

    assert pack_adoption.adopt_shard(shard, files)

    assert commands[0] == (
        ["nix-store", "--register-validity", "--hash-given"],
        pack_adoption.registration(shard),
    )
    assert commands[1][0] == ["nix-store", "--verify-path", shard.store_path]
    root = data_packs.ADOPTED_ROOT_DIR / "catalog-images-0-0"
    assert os.readlink(root) == shard.store_path
    assert not (tmp_path / "kept/0/M20_POSS.jpg").exists()
    for folder, _dirs, _files in os.walk(shard.store_path):
        os.chmod(folder, 0o755)


def test_adopt_shard_deletes_the_copy_when_the_check_fails(monkeypatch, tmp_path):
    monkeypatch.setenv(pack_adoption.COPY_ENV, "1")
    _write(tmp_path / "kept", {"0/M20_POSS.jpg": b"a1"})
    files = {PurePosixPath("0/M20_POSS.jpg"): tmp_path / "kept/0/M20_POSS.jpg"}
    shard = _shard_for(tmp_path, files)
    monkeypatch.setattr(pack_adoption, "path_valid", lambda path: False)

    def command(args, **_kwargs):
        rc = 1 if "--verify-path" in args else 0
        return subprocess.CompletedProcess(args, rc, "", "")

    monkeypatch.setattr(nixos_upgrade, "command", command)

    assert not pack_adoption.adopt_shard(shard, files)

    assert not Path(shard.store_path).exists()
    assert (tmp_path / "kept/0/M20_POSS.jpg").exists()
    assert not (data_packs.ADOPTED_ROOT_DIR / "catalog-images-0-0").exists()


def test_adopt_shard_releases_gc_lock_before_discard_on_failure(monkeypatch, tmp_path):
    """discard() runs nix-store --delete (exclusive gc.lock), so adopt_shard
    must release its shared gc.lock before calling discard() on failure."""
    monkeypatch.setenv(pack_adoption.COPY_ENV, "1")
    _write(tmp_path / "kept", {"0/M20_POSS.jpg": b"a1"})
    files = {PurePosixPath("0/M20_POSS.jpg"): tmp_path / "kept/0/M20_POSS.jpg"}
    shard = _shard_for(tmp_path, files)
    monkeypatch.setattr(pack_adoption, "path_valid", lambda path: False)

    def command(args, **_kwargs):
        rc = 1 if "--verify-path" in args else 0
        return subprocess.CompletedProcess(args, rc, "", "")

    monkeypatch.setattr(nixos_upgrade, "command", command)

    real_discard = pack_adoption.discard
    saw_unlocked = []

    def checking_discard(store_path):
        # An exclusive non-blocking lock only succeeds if gc_shared_lock is released.
        if pack_adoption.GC_LOCK.exists():
            with open(pack_adoption.GC_LOCK, "a") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(handle, fcntl.LOCK_UN)
                saw_unlocked.append(True)
        real_discard(store_path)

    monkeypatch.setattr(pack_adoption, "discard", checking_discard)

    assert not pack_adoption.adopt_shard(shard, files)
    assert saw_unlocked == [True]


def test_kept_files_of_an_earlier_version_are_adopted(monkeypatch, tmp_path):
    # The pack has a new image, and the card has the old one. The old shard
    # goes into the store, as the base of a patch.
    monkeypatch.setenv(pack_adoption.COPY_ENV, "1")
    _write(tmp_path / "kept", {"0/M20_POSS.jpg": b"a1"})
    files = {PurePosixPath("0/M20_POSS.jpg"): tmp_path / "kept/0/M20_POSS.jpg"}
    old = _shard_for(tmp_path, files)
    new = Shard(old.name, str(tmp_path / "store/y-catalog-images-0-0"), "h", 1, (old,))
    monkeypatch.setattr(pack_adoption, "path_valid", lambda path: Path(path).is_dir())
    monkeypatch.setattr(
        nixos_upgrade,
        "command",
        lambda args, **_kw: subprocess.CompletedProcess(args, 0, "", ""),
    )

    assert pack_adoption.adopt_shard(new, files)

    root = data_packs.ADOPTED_ROOT_DIR / old.name
    assert os.readlink(root) == old.store_path
    assert (root / "0/M20_POSS.jpg").read_bytes() == b"a1"
    assert not Path(new.store_path).exists()
    assert not (tmp_path / "kept/0/M20_POSS.jpg").exists()
    # A run that stopped here counts the shard at the next start.
    assert pack_adoption.adopted_before(new)
    for folder, _dirs, _files in os.walk(old.store_path):
        os.chmod(folder, 0o755)


def test_a_shard_from_a_stopped_run_counts_as_adopted(monkeypatch, tmp_path):
    # The run before stopped after it deleted the kept files of the shard,
    # and before it wrote the done file.
    shard = Shard("catalog-images-0-0", str(tmp_path / "x-catalog-images-0-0"), "h", 1)
    other = Shard("catalog-images-0-2", str(tmp_path / "x-catalog-images-0-2"), "h", 1)
    pack = data_packs.Pack(
        "catalog-images", 1, str(tmp_path / "pack"), 2, 2, False, (shard, other)
    )
    data_packs.ADOPTED_ROOT_DIR.mkdir()
    os.symlink(shard.store_path, data_packs.ADOPTED_ROOT_DIR / shard.name)
    monkeypatch.setattr(pack_adoption, "path_valid", lambda path: True)
    (tmp_path / "kept").mkdir()

    adopted = pack_adoption.adopt(
        pack, CATALOG_IMAGES, tmp_path / "kept", pack_adoption.Status()
    )

    assert adopted == 1


def test_delete_unused_keeps_only_the_pack_files(tmp_path):
    kept = tmp_path / "kept"
    _write(
        kept,
        {
            "3/M33_POSS.jpg": b"poss",
            "3/M33_SDSS.jpg": b"sdss",
            ".DS_Store": b"x",
            "3/.DS_Store": b"x",
        },
    )

    deleted = pack_adoption.delete_unused(CATALOG_IMAGES, kept)

    assert deleted == 3
    assert sorted(p.relative_to(kept).as_posix() for p in kept.rglob("*")) == [
        "3",
        "3/M33_POSS.jpg",
    ]


def _repair_for(rel, damaged, good, offset):
    return kept_file_repairs.Repair(
        rel_path=rel,
        damaged_sha256=hashlib.sha256(damaged).hexdigest(),
        offset=offset,
        block_base64=base64.b64encode(good[offset : offset + 4]).decode(),
        good_sha256=hashlib.sha256(good).hexdigest(),
    )


def test_repair_writes_the_good_block(monkeypatch, tmp_path):
    good = b"aaaabbbbcccc"
    damaged = b"aaaabXbbcccc"
    _write(tmp_path / "kept", {"3/M3_POSS.jpg": damaged})
    repair = _repair_for("3/M3_POSS.jpg", damaged, good, 4)
    monkeypatch.setattr(kept_file_repairs, "REPAIRS", {"catalog-images": (repair,)})

    assert pack_adoption.repair_kept_files("catalog-images", tmp_path / "kept") == 1

    assert (tmp_path / "kept" / "3" / "M3_POSS.jpg").read_bytes() == good
    assert sorted(p.name for p in (tmp_path / "kept" / "3").iterdir()) == [
        "M3_POSS.jpg"
    ]


def test_repair_keeps_a_file_with_other_bytes(monkeypatch, tmp_path):
    good = b"aaaabbbbcccc"
    damaged = b"aaaabXbbcccc"
    _write(tmp_path / "kept", {"3/M3_POSS.jpg": b"aaaabYbbcccc"})
    repair = _repair_for("3/M3_POSS.jpg", damaged, good, 4)
    monkeypatch.setattr(kept_file_repairs, "REPAIRS", {"catalog-images": (repair,)})

    assert pack_adoption.repair_kept_files("catalog-images", tmp_path / "kept") == 0
    assert (tmp_path / "kept" / "3" / "M3_POSS.jpg").read_bytes() == b"aaaabYbbcccc"


def test_repair_ignores_symlink_target_and_preplanted_repair_symlink(
    monkeypatch, tmp_path
):
    good = b"aaaabbbbcccc"
    damaged = b"aaaabXbbcccc"
    victim = tmp_path / "victim.bin"
    victim.write_bytes(damaged)
    (tmp_path / "kept" / "3").mkdir(parents=True)
    # Symlink at the kept file itself must not be followed.
    (tmp_path / "kept" / "3" / "M3_POSS.jpg").symlink_to(victim)
    repair = _repair_for("3/M3_POSS.jpg", damaged, good, 4)
    monkeypatch.setattr(kept_file_repairs, "REPAIRS", {"catalog-images": (repair,)})

    assert pack_adoption.repair_kept_files("catalog-images", tmp_path / "kept") == 0
    assert victim.read_bytes() == damaged

    # Pre-planted symlink at the old fixed temp name must not be followed either.
    (tmp_path / "kept" / "3" / "M3_POSS.jpg").unlink()
    (tmp_path / "kept" / "3" / "M3_POSS.jpg").write_bytes(damaged)
    (tmp_path / "kept" / "3" / ".M3_POSS.jpg.repair").symlink_to(victim)

    assert pack_adoption.repair_kept_files("catalog-images", tmp_path / "kept") == 1
    assert victim.read_bytes() == damaged
    assert (tmp_path / "kept" / "3" / "M3_POSS.jpg").read_bytes() == good


def test_the_repairs_are_whole_blocks_of_pack_files():
    for repair in kept_file_repairs.REPAIRS["catalog-images"]:
        assert CATALOG_IMAGES.include(PurePosixPath(repair.rel_path))
        assert repair.offset % 4096 == 0
        assert len(base64.b64decode(repair.block_base64)) == 4096
        assert repair.damaged_sha256 != repair.good_sha256
