#!/usr/bin/env python3
"""
Cut the source files of a data pack into its shards (ADR 0040).

    python scripts/make_pack_shards.py <pack name> <source dir> <out dir>

The pack name selects a PackSpec in PiFinder/data_packs.py. A shard with the
same NAR hash as in nixos/pkgs/packs/<pack name>.json did not change: its entry
stays, and it gets no tarball. The entry of a changed shard also lists its
earlier versions. For each changed shard, the script writes ``<out>/<shard name>-<tar sha256[:12]>.tar.zst``, with the shard's
files at their paths in the pack. Then it unpacks each tarball and takes the
NAR hash and NAR size, the hash that the fixed-output derivation checks. It
writes ``<out>/<pack name>.json``: per shard the tarball, the NAR hash, the
NAR size, the number of files and the bytes. Upload the tarballs to the base URL
of the pack, then copy the JSON to nixos/pkgs/packs/.

nixos/DATA-PACKS.md has all steps of a new pack version. Needs tar and zstd on
PATH.
"""

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Optional

from PiFinder.data_packs import (
    PACKS,
    SHARD_LIMIT,
    nar_hash,
    nar_hash_tree,
    plan_shards,
)

PACK_LISTS = Path(__file__).resolve().parents[2] / "nixos/pkgs/packs"


def make_tarball(root: Path, files: list, dest: Path) -> None:
    """A tarball with fixed owner, mode and time, so the same files give the
    same bytes."""
    file_list = "\0".join(str(f) for f in files) + "\0"
    subprocess.run(
        [
            "tar",
            "--create",
            "--format=gnu",
            "--owner=0",
            "--group=0",
            "--numeric-owner",
            "--mode=a+r,u+w,go-w",
            "--mtime=@0",
            "--use-compress-program=zstd -3 -T0",
            "-f",
            str(dest),
            # -C and --no-recursion apply only to the names after them.
            "-C",
            str(root),
            "--no-recursion",
            "--null",
            "--files-from=-",
        ],
        input=file_list.encode("utf-8"),
        check=True,
    )


def shard_nar(tarball: Path) -> tuple:
    """The NAR hash and NAR size of the unpacked shard."""
    with tempfile.TemporaryDirectory() as tmp:
        unpack = Path(tmp) / "shard"
        unpack.mkdir()
        subprocess.run(
            ["tar", "--zstd", "-xf", str(tarball), "-C", str(unpack)], check=True
        )
        return nar_hash(unpack)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def present_shards(pack: str) -> dict:
    """The shards of the present version of the pack."""
    try:
        return json.loads((PACK_LISTS / f"{pack}.json").read_text())["shards"]
    except FileNotFoundError:
        return {}  # the first version of a pack


def earlier_versions(old: Optional[dict], new_hash: str) -> list:
    """The versions of a shard before the new one, the newest first. A
    migrated card can have the files of each of them."""
    if old is None:
        return []
    present = {"hash": old["hash"], "nar_size": old["nar_size"]}
    versions = [present, *old.get("earlier", [])]
    return [version for version in versions if version["hash"] != new_hash]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[1])
    parser.add_argument("pack", choices=sorted(PACKS))
    parser.add_argument("source", type=Path)
    parser.add_argument("out_dir", type=Path)
    args = parser.parse_args()
    spec = PACKS[args.pack]

    plan = plan_shards(spec, args.source)
    sizes = {
        name: sum((args.source / f).stat().st_size for f in files)
        for name, files in plan.items()
    }
    errors = [f"shard {n} has no files" for n, f in plan.items() if not f]
    errors += [f"shard {n} is {s} bytes" for n, s in sizes.items() if s >= SHARD_LIMIT]
    if errors:
        print("\n".join(f"error: {e}" for e in errors), file=sys.stderr)
        return 1

    args.out_dir.mkdir(parents=True, exist_ok=True)
    present = present_shards(spec.name)
    shards = {}
    for name, files in plan.items():
        old = present.get(name)
        if old and old["hash"] == nar_hash_tree({f: args.source / f for f in files})[0]:
            shards[name] = old
            print(f"{name}: no change")
            continue
        tmp_tar = args.out_dir / f"{name}.tar.zst.tmp"
        make_tarball(args.source, files, tmp_tar)
        tar_name = f"{name}-{sha256_file(tmp_tar)[:12]}.tar.zst"
        tarball = args.out_dir / tar_name
        tmp_tar.rename(tarball)
        shard_hash, shard_nar_size = shard_nar(tarball)
        shards[name] = {
            "file": tar_name,
            "hash": shard_hash,
            "nar_size": shard_nar_size,
            "files": len(files),
            "bytes": sizes[name],
        }
        earlier = earlier_versions(old, shard_hash)
        if earlier:
            shards[name]["earlier"] = earlier
        print(f"{name}: {len(files)} files, {sizes[name] / 2**20:.1f} MiB")

    manifest = {
        "pack": spec.name,
        "format_version": spec.format_version,
        "base_url": spec.base_url,
        "shards": shards,
    }
    (args.out_dir / f"{spec.name}.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
