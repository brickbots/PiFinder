"""
Tests for the layout of the data packs (PiFinder/data_packs.py).

CI, the adoption on a migrated card and the app must put each file in the
same shard, so the rule is pinned with known values.
"""

import json
from pathlib import PurePosixPath

import pytest

from PiFinder import data_packs
from PiFinder.data_packs import CATALOG_IMAGES, PackSpec

pytestmark = pytest.mark.unit


def _write(root, rel_paths):
    for rel in rel_paths:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")


def test_catalog_image_shards_are_pinned():
    # A change of these values moves files between shards: every shard
    # changes and downloads again, and adoption fails on every card.
    shard_of = data_packs.shard_of
    assert shard_of(CATALOG_IMAGES, PurePosixPath("4/NGC224_POSS.jpg")) == (
        "catalog-images-4-1"
    )
    assert shard_of(CATALOG_IMAGES, PurePosixPath("1/M31_POSS.jpg")) == (
        "catalog-images-1-3"
    )
    assert shard_of(CATALOG_IMAGES, PurePosixPath("6/IC1396_POSS.jpg")) == (
        "catalog-images-6-0"
    )


def test_catalog_images_plan(tmp_path):
    _write(
        tmp_path,
        [
            "4/NGC224_POSS.jpg",
            "4/NGC224_SDSS.jpg",
            "1/M31_POSS.jpg",
            "6/IC1396_POSS.jpg",
            "0/.DS_Store",
            "README.txt",
        ],
    )

    plan = data_packs.plan_shards(CATALOG_IMAGES, tmp_path)

    assert len(plan) == 40
    assert list(plan)[0] == "catalog-images-0-0"
    assert list(plan)[-1] == "catalog-images-9-3"
    placed = {str(f): name for name, files in plan.items() for f in files}
    assert placed == {
        "4/NGC224_POSS.jpg": "catalog-images-4-1",
        "1/M31_POSS.jpg": "catalog-images-1-3",
        "6/IC1396_POSS.jpg": "catalog-images-6-0",
    }


def test_default_spec_groups_by_top_folder(tmp_path):
    spec = PackSpec(name="demo", format_version=1, base_url="https://example")
    _write(tmp_path, ["metadata.json", "a/x.bin", "a/sub/y.bin", "b/z.bin"])

    plan = data_packs.plan_shards(spec, tmp_path)

    assert {name: [str(f) for f in files] for name, files in plan.items()} == {
        "demo-a-0": ["a/sub/y.bin", "a/x.bin"],
        "demo-b-0": ["b/z.bin"],
        "demo-top-0": ["metadata.json"],
    }


def test_shard_index_in_range():
    spec = PackSpec(
        name="demo", format_version=1, base_url="https://example", shards_per_group=3
    )
    for i in range(1000):
        index = data_packs.shard_index(spec, PurePosixPath(f"g/file{i}"))
        assert 0 <= index < 3


def test_file_outside_fixed_groups_is_an_error(tmp_path):
    _write(tmp_path, ["x/NGC1_POSS.jpg"])
    spec = PackSpec(
        name="demo",
        format_version=1,
        base_url="https://example",
        groups=("a",),
    )
    with pytest.raises(ValueError):
        data_packs.plan_shards(spec, tmp_path)


def test_nar_hash_equals_nix(tmp_path):
    # nix hash path and nix-store --dump of the same tree give these values.
    root = tmp_path / "tree"
    (root / "sub").mkdir(parents=True)
    (root / "a.txt").write_bytes(b"hello")
    (root / "run.sh").write_bytes(b"#!/bin/sh\n")
    (root / "run.sh").chmod(0o755)
    (root / "sub" / "b.bin").write_bytes(b"0123456789")
    (root / "link").symlink_to("a.txt")

    assert data_packs.nar_hash(root) == (
        "sha256-VZPzqd5YQlMB/2TzlhQ/WC05evQ2a9wrQtrjFaX0qy0=",
        1080,
    )


def test_write_json_fsyncs_file_and_parent(tmp_path, monkeypatch):
    synced = []
    real_fsync = data_packs.os.fsync

    def record_fsync(fd):
        synced.append(fd)
        return real_fsync(fd)

    monkeypatch.setattr(data_packs.os, "fsync", record_fsync)
    target = tmp_path / "sub" / "packs-adopted.json"
    data_packs.write_json(target, {"catalog-images": {"adopted": 38, "shards": 40}})

    assert data_packs.json.loads(target.read_text()) == {
        "catalog-images": {"adopted": 38, "shards": 40}
    }
    assert len(synced) == 2


def test_write_json_replaces_symlink_without_writing_target(tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("untouched")
    target = tmp_path / "packs-status.json"
    target.symlink_to(victim)

    data_packs.write_json(target, {"catalog-images": {"state": "installed"}})

    assert victim.read_text() == "untouched"
    assert not target.is_symlink()
    assert data_packs.json.loads(target.read_text()) == {
        "catalog-images": {"state": "installed"}
    }


def test_pack_root_checks_installed_format_version(tmp_path):
    store = tmp_path / "store" / "pack-v1"
    store.mkdir(parents=True)
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    link = profiles / "catalog-images"
    link.symlink_to(store)

    # Missing .pifinder-pack.json is rejected even if the folder exists.
    assert data_packs.installed_format_version(link) is None
    assert data_packs.pack_root("catalog-images", profile_dir=profiles) is None
    assert data_packs.installed_store_path("catalog-images", profiles) == str(store)

    # Matching formatVersion makes the installed pack usable.
    data_packs.write_json(
        store / data_packs.PACK_META_FILE,
        {"name": "catalog-images", "formatVersion": CATALOG_IMAGES.format_version},
    )
    assert data_packs.installed_format_version(link) == CATALOG_IMAGES.format_version
    assert data_packs.pack_root("catalog-images", profile_dir=profiles) == link

    # Mismatched formatVersion inside the installed pack is rejected.
    data_packs.write_json(
        store / data_packs.PACK_META_FILE,
        {
            "name": "catalog-images",
            "formatVersion": CATALOG_IMAGES.format_version + 1,
        },
    )
    assert data_packs.pack_root("catalog-images", profile_dir=profiles) is None


class TestRequestSelections:
    @pytest.fixture
    def files(self, tmp_path, monkeypatch):
        runs = []

        class Done:
            returncode = 0

        monkeypatch.setattr(
            data_packs.subprocess, "run", lambda cmd, **_kw: runs.append(cmd) or Done
        )
        return tmp_path / "request.json", tmp_path / "selection.json", runs

    def test_several_packs_and_one_restart(self, files):
        request, selection, runs = files
        selection.write_text(json.dumps({"poss": True, "gaia": True}))
        assert data_packs.request_selections(
            {"gaia": False, "new": True}, request, selection
        )
        assert json.loads(request.read_text()) == {
            "poss": True,
            "gaia": False,
            "new": True,
        }
        assert len(runs) == 1

    def test_request_selection_is_one_change(self, files):
        request, selection, runs = files
        assert data_packs.request_selection("gaia", True, request, selection)
        assert json.loads(request.read_text()) == {"gaia": True}
        assert len(runs) == 1
