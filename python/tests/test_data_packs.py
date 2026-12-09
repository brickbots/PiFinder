"""
Tests for the layout of the data packs (PiFinder/data_packs.py).

CI, the adoption on a migrated card and the app must put each file in the
same shard, so the rule is pinned with known values.
"""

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
