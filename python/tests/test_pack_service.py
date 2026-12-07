"""
Tests for the pack service (PiFinder/pack_service.py, ADR 0040).

The store and the profiles are folders under tmp_path. The Nix commands are
replaced with fakes. nixos/tests/packs runs the service against a real store.
"""

import json
import os
import subprocess
from pathlib import Path

import pytest

from PiFinder import data_packs, nixos_upgrade, pack_service
from PiFinder.data_packs import Pack, Shard

pytestmark = pytest.mark.unit

V1 = "/nix/store/" + "a" * 32 + "-pifinder-test-pack"
V2 = "/nix/store/" + "b" * 32 + "-pifinder-test-pack"
OLD_A = "/nix/store/" + "c" * 32 + "-test-pack-0-0"
NEW_A = "/nix/store/" + "d" * 32 + "-test-pack-0-0"
SAME_B = "/nix/store/" + "e" * 32 + "-test-pack-0-1"


def _pack(store_path=V2, shards=((NEW_A, "test-pack-0-0"), (SAME_B, "test-pack-0-1"))):
    return Pack(
        name="test-pack",
        format_version=1,
        store_path=store_path,
        bytes=10,
        nar_size=20,
        in_full_image=False,
        shards=tuple(Shard(n, p, "sha256-x", 10) for p, n in shards),
    )


@pytest.fixture(autouse=True)
def _paths(monkeypatch, tmp_path):
    monkeypatch.setattr(data_packs, "PROFILE_DIR", tmp_path / "profiles" / "packs")
    monkeypatch.setattr(data_packs, "STATUS_FILE", tmp_path / "run" / "status.json")
    monkeypatch.setattr(data_packs, "SELECTION_FILE", tmp_path / "lib" / "sel.json")
    monkeypatch.setattr(
        data_packs, "SELECTION_REQUEST_FILE", tmp_path / "run" / "request.json"
    )
    monkeypatch.setattr(
        data_packs, "ADOPTED_ROOT_DIR", tmp_path / "gcroots" / "pifinder-packs"
    )
    monkeypatch.setattr(
        data_packs, "ADOPTION_SOURCES", {"test-pack": tmp_path / "catalog_images"}
    )
    monkeypatch.setattr(pack_service, "SYSTEM_PROFILE_DIR", tmp_path / "profiles")
    monkeypatch.setattr(pack_service, "upgrade_running", lambda: False)
    (tmp_path / "profiles" / "packs").mkdir(parents=True)


def _link_generation(number, target):
    profile_dir = data_packs.PROFILE_DIR
    os.symlink(target, profile_dir / f"test-pack-{number}-link")
    current = profile_dir / "test-pack"
    if current.is_symlink():
        current.unlink()
    os.symlink(f"test-pack-{number}-link", current)


def test_progress_lines_become_states(tmp_path):
    status = pack_service.Status()
    write = status.progress_writer("test-pack")

    write("downloading 300/1000 test-pack-0-0")
    assert status.packs["test-pack"] == {
        "state": "downloading",
        "done": 300,
        "total": 1000,
        "unit": "bytes",
    }
    write("downloading 1/40 paths")
    assert status.packs["test-pack"]["unit"] == "paths"
    write("installing 2/5 test-pack-0-0")
    assert status.packs["test-pack"]["state"] == "installing"
    write("checking")
    assert status.packs["test-pack"]["state"] == "installing"
    on_disk = json.loads(data_packs.STATUS_FILE.read_text())
    assert on_disk["test-pack"]["done"] == 2


def test_request_changes_only_listed_packs():
    data_packs.write_json(data_packs.SELECTION_FILE, {"test-pack": False})
    data_packs.write_json(
        data_packs.SELECTION_REQUEST_FILE,
        {"test-pack": True, "unknown-pack": True, "bad": "yes"},
    )

    assert pack_service.apply_request({"test-pack": _pack()})

    assert data_packs.load_selection(data_packs.SELECTION_FILE) == {"test-pack": True}
    assert not data_packs.SELECTION_REQUEST_FILE.exists()
    assert not pack_service.apply_request({"test-pack": _pack()})


def test_patch_base_is_the_old_shard_of_the_same_name(monkeypatch):
    monkeypatch.setattr(
        pack_service, "references", lambda path: [OLD_A, SAME_B] if path == V1 else []
    )

    bases = pack_service.patch_bases(_pack(), V1)

    # The unchanged shard needs no patch.
    assert bases == {NEW_A: [OLD_A]}
    assert pack_service.patch_bases(_pack(), None) == {}


def test_pack_caches_put_the_pack_cache_first(monkeypatch):
    monkeypatch.delenv(pack_service.PACK_CACHE_ENV, raising=False)
    assert pack_service.pack_caches() == tuple(nixos_upgrade.CACHES)

    monkeypatch.setenv(pack_service.PACK_CACHE_ENV, "https://packs.example.org/")
    assert pack_service.pack_caches() == ("https://packs.example.org",) + tuple(
        nixos_upgrade.CACHES
    )


def test_profile_generations_and_names():
    _link_generation(1, V1)
    _link_generation(2, V2)

    assert pack_service.profile_generations("test-pack") == {1: V1, 2: V2}
    assert pack_service.profile_names() == ["test-pack"]
    assert pack_service.profile_target("test-pack") is None  # no real store


def test_prune_keeps_generations_that_a_kept_system_lists(monkeypatch):
    old = "/nix/store/" + "f" * 32 + "-pifinder-test-pack"
    _link_generation(1, old)
    _link_generation(2, V1)
    _link_generation(3, V2)
    monkeypatch.setattr(pack_service, "profile_target", lambda name: V2)

    pack_service.prune_generations("test-pack", {"test-pack": {V1}})

    assert pack_service.profile_generations("test-pack") == {2: V1, 3: V2}


def test_kept_pack_paths_reads_each_system_generation(tmp_path):
    for number, path in [(1, V1), (2, V2)]:
        etc = tmp_path / f"system-{number}" / "etc" / "pifinder"
        etc.mkdir(parents=True)
        listing = {
            "packs": [
                {
                    "name": "test-pack",
                    "formatVersion": 1,
                    "storePath": path,
                    "bytes": 1,
                    "narSize": 1,
                    "inFullImage": False,
                    "shards": [],
                }
            ]
        }
        (etc / "packs.json").write_text(json.dumps(listing))
        os.symlink(
            tmp_path / f"system-{number}",
            tmp_path / "profiles" / f"system-{number}-link",
        )

    assert pack_service.kept_pack_paths() == {"test-pack": {V1, V2}}


def test_retire_keeps_a_pack_that_a_kept_system_lists(monkeypatch):
    removed = []
    monkeypatch.setattr(
        pack_service, "remove", lambda name, pack, status: removed.append(name)
    )
    _link_generation(1, V1)

    pack_service.retire({}, {"test-pack": {V1}})
    assert removed == []
    pack_service.retire({}, {})
    assert removed == ["test-pack"]


def test_remove_deletes_the_packs_before_their_shards(monkeypatch):
    _link_generation(1, V1)
    deleted = []
    monkeypatch.setattr(pack_service, "references", lambda path: [OLD_A, SAME_B])
    monkeypatch.setattr(
        pack_service, "delete_paths", lambda paths: deleted.append(list(paths))
    )
    status = pack_service.Status()

    pack_service.remove("test-pack", _pack(), status)

    assert deleted[0] == [V1, V2]
    assert set(deleted[1]) == {OLD_A, SAME_B, NEW_A}
    assert list(data_packs.PROFILE_DIR.iterdir()) == []
    assert status.packs["test-pack"]["state"] == "off"


def test_delete_paths_falls_back_to_one_path_at_a_time(monkeypatch, tmp_path):
    alive = tmp_path / "alive"
    dead = tmp_path / "dead"
    alive.mkdir()
    dead.mkdir()
    calls = []

    def command(args, **_kwargs):
        calls.append(args)
        if str(alive) in args:
            return subprocess.CompletedProcess(args, 1, "", "still alive")
        for path in args[2:]:
            Path(path).rmdir()
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(nixos_upgrade, "command", command)

    pack_service.delete_paths([str(alive), str(dead)])

    assert calls[0] == ["nix-store", "--delete", str(alive), str(dead)]
    assert ["nix-store", "--delete", str(dead)] in calls
    assert not dead.exists()
    assert alive.exists()


def test_install_reports_needed_space(monkeypatch):
    monkeypatch.setattr(pack_service, "profile_target", lambda name: None)
    monkeypatch.setattr(
        pack_service,
        "missing_estimate",
        lambda pack: nixos_upgrade.DownloadEstimate((NEW_A,), 1000),
    )
    monkeypatch.setattr(nixos_upgrade, "free_bytes", lambda *_a: 10)
    built = []
    monkeypatch.setattr(
        nixos_upgrade, "run_build", lambda *a, **k: built.append(a) or 0
    )
    status = pack_service.Status()

    assert not pack_service.install(_pack(), status)

    entry = status.packs["test-pack"]
    assert entry["state"] == "needs-space"
    assert entry["total"] == 1000 + nixos_upgrade.SPACE_RESERVE_BYTES
    assert entry["done"] == 10
    assert built == []


def test_install_sets_the_profile_after_the_build(monkeypatch):
    monkeypatch.setattr(pack_service, "profile_target", lambda name: None)
    monkeypatch.setattr(
        pack_service,
        "missing_estimate",
        lambda pack: nixos_upgrade.DownloadEstimate((V2, NEW_A, SAME_B), 30),
    )
    monkeypatch.setattr(nixos_upgrade, "free_bytes", lambda *_a: 10**12)
    monkeypatch.setattr(nixos_upgrade, "run_build", lambda *a, **k: 0)
    profiles = []
    monkeypatch.setattr(
        pack_service, "set_profile", lambda name, path: profiles.append((name, path))
    )
    status = pack_service.Status()

    assert pack_service.install(_pack(), status)

    assert profiles == [("test-pack", V2)]
    assert status.packs["test-pack"]["state"] == "installed"


def test_install_deletes_the_kept_folder(monkeypatch, tmp_path):
    kept = tmp_path / "catalog_images" / "3"
    kept.mkdir(parents=True)
    (kept / "M33_POSS.jpg").write_bytes(b"old")
    monkeypatch.setattr(pack_service, "profile_target", lambda name: None)
    monkeypatch.setattr(
        pack_service,
        "missing_estimate",
        lambda pack: nixos_upgrade.DownloadEstimate((V2,), 30),
    )
    monkeypatch.setattr(nixos_upgrade, "free_bytes", lambda *_a: 10**12)
    monkeypatch.setattr(nixos_upgrade, "run_build", lambda *a, **k: 0)
    monkeypatch.setattr(pack_service, "set_profile", lambda name, path: None)

    assert pack_service.install(_pack(), pack_service.Status())

    assert not (tmp_path / "catalog_images").exists()


def test_failed_install_keeps_the_kept_folder(monkeypatch, tmp_path):
    kept = tmp_path / "catalog_images" / "3"
    kept.mkdir(parents=True)
    (kept / "M33_POSS.jpg").write_bytes(b"old")
    monkeypatch.setattr(pack_service, "profile_target", lambda name: None)
    monkeypatch.setattr(
        pack_service,
        "missing_estimate",
        lambda pack: nixos_upgrade.DownloadEstimate((V2,), 30),
    )
    monkeypatch.setattr(nixos_upgrade, "free_bytes", lambda *_a: 10**12)
    monkeypatch.setattr(nixos_upgrade, "run_build", lambda *a, **k: 1)
    monkeypatch.setattr(nixos_upgrade, "log_says_no_space", lambda *_a: False)
    monkeypatch.setattr(
        nixos_upgrade,
        "classify_store_path",
        lambda *_a, **_k: nixos_upgrade.UNREACHABLE,
    )

    assert not pack_service.install(_pack(), pack_service.Status())

    assert (kept / "M33_POSS.jpg").exists()


def test_failed_download_names_the_cause(monkeypatch):
    monkeypatch.setattr(pack_service, "profile_target", lambda name: None)
    monkeypatch.setattr(
        pack_service,
        "missing_estimate",
        lambda pack: nixos_upgrade.DownloadEstimate((V2,), 30),
    )
    monkeypatch.setattr(nixos_upgrade, "free_bytes", lambda *_a: 10**12)
    monkeypatch.setattr(nixos_upgrade, "run_build", lambda *a, **k: 1)
    monkeypatch.setattr(nixos_upgrade, "log_says_no_space", lambda *_a: False)
    monkeypatch.setattr(
        nixos_upgrade,
        "classify_store_path",
        lambda *_a, **_k: nixos_upgrade.UNREACHABLE,
    )
    status = pack_service.Status()

    assert not pack_service.install(_pack(), status)

    assert status.packs["test-pack"]["state"] == "failed"
    assert status.packs["test-pack"]["error"] == "offline"


def test_pass_turns_off_an_unselected_pack(monkeypatch):
    actions = []
    monkeypatch.setattr(
        pack_service, "install", lambda pack, status: actions.append("install")
    )
    monkeypatch.setattr(
        pack_service, "remove", lambda name, pack, status: actions.append("remove")
    )
    monkeypatch.setattr(pack_service, "profile_target", lambda name: V1)
    monkeypatch.setattr(pack_service, "kept_pack_paths", lambda: {})
    monkeypatch.setattr(pack_service, "retire", lambda packs, kept: None)
    monkeypatch.setattr(pack_service, "prune_generations", lambda name, kept: None)
    status = pack_service.Status()

    data_packs.write_json(data_packs.SELECTION_FILE, {"test-pack": False})
    pack_service.run_pass({"test-pack": _pack()}, status)
    assert actions == ["remove"]

    actions.clear()
    data_packs.write_json(data_packs.SELECTION_FILE, {"test-pack": True})
    pack_service.run_pass({"test-pack": _pack()}, status)
    assert actions == ["install"]


def test_pass_removes_orphaned_shards_from_stopped_download(monkeypatch, tmp_path):
    """Canceling a download halfway leaves shards in the store without a
    profile or pack path; run_pass must still call remove() to reclaim them."""
    partial_shard = tmp_path / "store" / "shard-0-0"
    partial_shard.mkdir(parents=True)
    missing_pack = str(tmp_path / "store" / "pack-not-yet-built")
    pack = _pack(
        store_path=missing_pack, shards=((str(partial_shard), "test-pack-0-0"),)
    )
    removed = []
    monkeypatch.setattr(
        pack_service, "remove", lambda name, p, status: removed.append(name)
    )
    monkeypatch.setattr(pack_service, "profile_target", lambda name: None)
    monkeypatch.setattr(pack_service, "kept_pack_paths", lambda: {})
    monkeypatch.setattr(pack_service, "retire", lambda packs, kept: None)
    monkeypatch.setattr(pack_service, "prune_generations", lambda name, kept: None)
    status = pack_service.Status()

    data_packs.write_json(data_packs.SELECTION_FILE, {"test-pack": False})
    pack_service.run_pass({"test-pack": pack}, status)
    assert removed == ["test-pack"]


def test_nospace_during_build_deletes_unrooted_shards(monkeypatch):
    deleted = []
    monkeypatch.setattr(pack_service, "profile_target", lambda name: None)
    monkeypatch.setattr(
        pack_service,
        "missing_estimate",
        lambda pack: nixos_upgrade.DownloadEstimate((V2, NEW_A, SAME_B), 30),
    )
    monkeypatch.setattr(nixos_upgrade, "free_bytes", lambda *_a: 10**12)
    monkeypatch.setattr(nixos_upgrade, "run_build", lambda *a, **k: 1)
    monkeypatch.setattr(nixos_upgrade, "log_says_no_space", lambda *_a: True)
    monkeypatch.setattr(
        pack_service, "delete_paths", lambda paths: deleted.extend(paths)
    )
    status = pack_service.Status()

    assert not pack_service.install(_pack(), status)
    assert deleted == [V2, NEW_A, SAME_B]
    assert status.packs["test-pack"]["state"] == data_packs.NEEDS_SPACE


def test_run_defers_while_os_upgrade_is_running(monkeypatch):
    monkeypatch.setattr(pack_service, "upgrade_running", lambda: True)
    called = []
    monkeypatch.setattr(pack_service, "run_adoption", lambda: called.append("adopt"))
    monkeypatch.setattr(pack_service, "run_pass", lambda *_a: called.append("pass"))

    assert pack_service.run() == 0
    assert called == []
