"""Tests of scripts/make_pack_shards.py, which makes a new version of a pack."""

import json
import shutil
import sys
from pathlib import Path

import pytest

from PiFinder.data_packs import PackSpec
from scripts import make_pack_shards

pytestmark = [
    pytest.mark.unit,
    pytest.mark.skipif(shutil.which("zstd") is None, reason="needs zstd"),
]

SPEC = PackSpec(name="test-pack", format_version=1, base_url="https://example.org")


@pytest.fixture
def make(tmp_path, monkeypatch):
    """Run the script on tmp_path/source. Returns the new shard list."""
    monkeypatch.setattr(make_pack_shards, "PACKS", {SPEC.name: SPEC})
    monkeypatch.setattr(make_pack_shards, "PACK_LISTS", tmp_path / "lists")
    (tmp_path / "lists").mkdir()

    def run(out: Path) -> dict:
        argv = ["make_pack_shards.py", SPEC.name, str(tmp_path / "source"), str(out)]
        monkeypatch.setattr(sys, "argv", argv)
        assert make_pack_shards.main() == 0
        return json.loads((out / f"{SPEC.name}.json").read_text())

    return run


def test_only_a_changed_shard_gets_a_tarball(tmp_path, make):
    for name in ("a/one.jpg", "b/two.jpg"):
        path = tmp_path / "source" / name
        path.parent.mkdir(parents=True)
        path.write_bytes(name.encode())
    first = make(tmp_path / "first")
    assert len(list((tmp_path / "first").glob("*.tar.zst"))) == 2

    shutil.copy(tmp_path / "first/test-pack.json", tmp_path / "lists")
    (tmp_path / "source/b/two.jpg").write_bytes(b"a better image")
    second = make(tmp_path / "second")

    changed = [n for n in first["shards"] if first["shards"][n] != second["shards"][n]]
    assert changed == ["test-pack-b-0"]
    old = first["shards"]["test-pack-b-0"]
    assert second["shards"]["test-pack-b-0"]["earlier"] == [
        {"hash": old["hash"], "nar_size": old["nar_size"]}
    ]
    tarballs = [path.name for path in (tmp_path / "second").glob("*.tar.zst")]
    assert tarballs == [second["shards"]["test-pack-b-0"]["file"]]
