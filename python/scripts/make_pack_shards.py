#!/usr/bin/env python3
"""
Cut the source files of a data pack into its shards (ADR 0040).

    python scripts/make_pack_shards.py <pack name> <source dir> <out dir>

The pack name selects a PackSpec in PiFinder/data_packs.py. For each shard
it writes ``<out>/<shard name>-<tar sha256[:12]>.tar.zst``, with the shard's
files at their paths in the pack. Then it unpacks each tarball and takes the
NAR hash with ``nix hash path``, the hash that the fixed-output derivation
checks. It writes ``<out>/<pack name>.json``: per shard the tarball, the NAR
hash, the number of files and the bytes. Upload the tarballs to the base URL
of the pack, then copy the JSON to nixos/pkgs/packs/.

Needs tar, zstd and nix on PATH.
"""

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from PiFinder.data_packs import PACKS, SHARD_LIMIT, plan_shards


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


def nar_hash(tarball: Path) -> str:
    """The NAR hash of the unpacked shard, in SRI form."""
    with tempfile.TemporaryDirectory() as tmp:
        unpack = Path(tmp) / "shard"
        unpack.mkdir()
        subprocess.run(
            ["tar", "--zstd", "-xf", str(tarball), "-C", str(unpack)], check=True
        )
        result = subprocess.run(
            ["nix", "hash", "path", "--type", "sha256", str(unpack)],
            check=True,
            capture_output=True,
            text=True,
        )
    return result.stdout.strip()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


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
    shards = {}
    for name, files in plan.items():
        tmp_tar = args.out_dir / f"{name}.tar.zst.tmp"
        make_tarball(args.source, files, tmp_tar)
        tar_name = f"{name}-{sha256_file(tmp_tar)[:12]}.tar.zst"
        tarball = args.out_dir / tar_name
        tmp_tar.rename(tarball)
        shards[name] = {
            "file": tar_name,
            "hash": nar_hash(tarball),
            "files": len(files),
            "bytes": sizes[name],
        }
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
