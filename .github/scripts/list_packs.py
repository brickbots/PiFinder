#!/usr/bin/env python3
"""List the data packs in the pack cache (ADR 0040), with their sizes.

For each pack: its name, store path, format version (from the stamp
.pifinder-pack.json), upload time, number of shards, the shards that other
packs also use, and the sizes. "Download" is the compressed size in the
bucket, "unpacked" is the size in the store of a device.

The script also lists the objects that no pack needs: shards of no pack and
NAR files of no narinfo. Such objects stay after an upload that failed, or
after a delete by hand.

The bucket is public, so the script needs no credentials. It uses only the
Python standard library and the zstd command.

Usage:
  list_packs.py

With GITHUB_STEP_SUMMARY set, the report also goes to the run summary.
"""

import io
import json
import lzma
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

# The same bucket as pifinder.packCache in nixos/packs.nix.
CACHE_URL = "https://pifinder-packs.s3.us-west-1.amazonaws.com"
S3_NS = "{http://s3.amazonaws.com/doc/2006-03-01/}"
STAMP = ".pifinder-pack.json"


def fetch(url):
    with urllib.request.urlopen(url, timeout=60) as response:
        return response.read()


def list_bucket():
    """Each object in the bucket as {key: (size, last modified)}."""
    objects = {}
    token = None
    while True:
        query = {"list-type": "2"}
        if token:
            query["continuation-token"] = token
        root = ET.fromstring(fetch(f"{CACHE_URL}/?{urllib.parse.urlencode(query)}"))
        for item in root.iter(f"{S3_NS}Contents"):
            key = item.findtext(f"{S3_NS}Key")
            objects[key] = (
                int(item.findtext(f"{S3_NS}Size")),
                item.findtext(f"{S3_NS}LastModified"),
            )
        token = root.findtext(f"{S3_NS}NextContinuationToken")
        if not token:
            return objects


def parse_narinfo(text):
    info = {}
    for line in text.splitlines():
        key, _, value = line.partition(": ")
        info[key] = value
    return info


def decompress(data, compression):
    if compression in ("", "none"):
        return data
    if compression == "xz":
        return lzma.decompress(data)
    if compression == "zstd":
        return subprocess.run(
            ["zstd", "-dc"], input=data, capture_output=True, check=True
        ).stdout
    raise ValueError(f"unknown compression {compression}")


def nar_file(nar, wanted):
    """The contents of the regular file at path `wanted` in a NAR, or None."""
    stream = io.BytesIO(nar)

    def read_int():
        return int.from_bytes(stream.read(8), "little")

    def read_str():
        length = read_int()
        data = stream.read(length)
        stream.read((8 - length % 8) % 8)
        return data

    def expect(word):
        got = read_str()
        if got != word:
            raise ValueError(f"bad NAR: {got!r}, not {word!r}")

    def node(path):
        expect(b"(")
        expect(b"type")
        kind = read_str()
        found = None
        if kind == b"regular":
            tag = read_str()
            if tag == b"executable":
                read_str()
                tag = read_str()
            if tag != b"contents":
                raise ValueError("bad NAR: no contents")
            data = read_str()
            if path == wanted:
                found = data
            expect(b")")
        elif kind == b"symlink":
            expect(b"target")
            read_str()
            expect(b")")
        elif kind == b"directory":
            while True:
                tag = read_str()
                if tag == b")":
                    break
                if tag != b"entry":
                    raise ValueError("bad NAR: no entry")
                expect(b"(")
                expect(b"name")
                name = read_str().decode()
                expect(b"node")
                result = node(f"{path}/{name}")
                found = found or result
                expect(b")")
        else:
            raise ValueError(f"bad NAR: type {kind!r}")
        return found

    expect(b"nix-archive-1")
    return node("")


def mib(size):
    return f"{size / 1048576:,.1f} MiB"


def main():
    objects = list_bucket()
    paths = {}
    for key in objects:
        match = re.fullmatch(r"([0-9a-z]{32})\.narinfo", key)
        if not match:
            continue
        info = parse_narinfo(fetch(f"{CACHE_URL}/{key}").decode())
        hash_ = match.group(1)
        refs = [
            ref.split("-", 1)[0]
            for ref in info.get("References", "").split()
            if not ref.startswith(hash_)
        ]
        paths[hash_] = {
            "store_path": info["StorePath"],
            "name": info["StorePath"].split("-", 1)[1],
            "url": info.get("URL", ""),
            "compression": info.get("Compression", ""),
            "file_size": int(info.get("FileSize", 0)),
            "nar_size": int(info.get("NarSize", 0)),
            "refs": refs,
            "uploaded": objects[key][1],
        }

    packs = {h: p for h, p in paths.items() if p["name"].startswith("pifinder-")}
    users = {}
    for hash_, pack in packs.items():
        for ref in pack["refs"]:
            users.setdefault(ref, set()).add(hash_)

    out = []
    out.append(f"## Data packs in {CACHE_URL}")
    out.append("")
    out.append(
        "| Pack | Format | Uploaded | Shards | Shared | Download | Unpacked | Store path |"
    )
    out.append("|---|---|---|---|---|---|---|---|")
    for hash_, pack in sorted(packs.items(), key=lambda item: item[1]["name"]):
        version = "no stamp"
        try:
            nar = decompress(fetch(f"{CACHE_URL}/{pack['url']}"), pack["compression"])
            stamp = nar_file(nar, f"/{STAMP}")
            if stamp is not None:
                version = str(json.loads(stamp).get("formatVersion"))
        except Exception as error:  # noqa: BLE001 - the report shows the fault
            version = f"error: {error}"
        shards = [paths[r] for r in pack["refs"] if r in paths]
        missing = len(pack["refs"]) - len(shards)
        shared = sum(1 for r in pack["refs"] if len(users.get(r, ())) > 1)
        download = pack["file_size"] + sum(s["file_size"] for s in shards)
        unpacked = pack["nar_size"] + sum(s["nar_size"] for s in shards)
        count = f"{len(pack['refs'])}" + (f" ({missing} missing)" if missing else "")
        out.append(
            f"| {pack['name'].removeprefix('pifinder-')} | {version} "
            f"| {pack['uploaded'][:16].replace('T', ' ')} | {count} | {shared} "
            f"| {mib(download)} | {mib(unpacked)} | `{pack['store_path']}` |"
        )

    # Objects that no pack needs.
    needed = set(packs)
    for pack in packs.values():
        needed.update(pack["refs"])
    stray_paths = sorted(h for h in paths if h not in needed)
    nar_keys = {p["url"] for p in paths.values()}
    stray_nars = sorted(
        k for k in objects if k.startswith("nar/") and k not in nar_keys
    )
    stray_bytes = sum(objects[f"{h}.narinfo"][0] for h in stray_paths)
    stray_bytes += sum(paths[h]["file_size"] for h in stray_paths)
    stray_bytes += sum(objects[k][0] for k in stray_nars)

    total = sum(size for size, _ in objects.values())
    out.append("")
    out.append(f"Bucket: {len(objects)} objects, {mib(total)}.")
    out.append(
        f"Not needed by a pack: {len(stray_paths)} paths and "
        f"{len(stray_nars)} NAR files without a narinfo, {mib(stray_bytes)}."
    )
    if stray_paths or stray_nars:
        out.append("")
        out.append("```")
        out.extend(paths[h]["store_path"] for h in stray_paths)
        out.extend(stray_nars)
        out.append("```")

    report = "\n".join(out) + "\n"
    sys.stdout.write(report)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as handle:
            handle.write(report)


if __name__ == "__main__":
    main()
