"""
The data packs (ADR 0040): their layout, and the files that the pack
service and the app share on the device.

A pack is a folder tree. Its files fall into groups: a top-level folder is a
group, and the files at the top level form the group ``top``. Each group is
cut into a fixed number of shards. A file goes to a shard by the sha256 of
its path inside the group, so a new file always goes to the same shard. CI,
the adoption on a migrated card and the app must use the same rule, so each
pack has one PackSpec here. A pack overrides only what differs from the
defaults.
"""

import base64
import hashlib
import json
import math
import os
import stat
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO, Callable, Dict, List, Optional, Tuple

TOP_GROUP = "top"
SHARD_LIMIT = 256 * 1024 * 1024  # the patch window of the differ (ADR 0036)


def _all_files(rel_path: PurePosixPath) -> bool:
    return True


@dataclass(frozen=True)
class PackSpec:
    name: str
    format_version: int
    base_url: str
    # The groups to expect, in order. None: every top-level folder, and
    # ``top`` when files are at the top level.
    groups: Optional[Tuple[str, ...]] = None
    shards_per_group: int = 1
    # Which files of the source belong to the pack.
    include: Callable[[PurePosixPath], bool] = _all_files


def _poss_image(rel_path: PurePosixPath) -> bool:
    return len(rel_path.parts) == 2 and rel_path.name.endswith("_POSS.jpg")


# The POSS images in the layout of PiFinder_data/catalog_images, 4.0 GB. Each
# folder holds about 408 MiB, so 4 shards of about 102 MiB per folder. SDSS
# images and stray files (.DS_Store) are left out.
CATALOG_IMAGES = PackSpec(
    name="catalog-images",
    format_version=1,
    base_url="https://files.pifinder.eu/catalog-images",
    groups=tuple(str(i) for i in range(10)),
    shards_per_group=4,
    include=_poss_image,
)

# The Gaia DR3 columnar star catalog (453 MB) for deep star charts. Six
# magnitude-band shards plus metadata.json; see docs/ax/catalog/gaia-star-catalog.md.
GAIA_STARS = PackSpec(
    name="gaia-stars",
    format_version=3,
    base_url="https://files.miker.be/public/pifinder/gaia_stars_v3",
)

PACKS: Dict[str, PackSpec] = {spec.name: spec for spec in [CATALOG_IMAGES, GAIA_STARS]}


def group_of(rel_path: PurePosixPath) -> str:
    return rel_path.parts[0] if len(rel_path.parts) > 1 else TOP_GROUP


def shard_index(spec: PackSpec, rel_path: PurePosixPath) -> int:
    """The shard of a file within its group. sha256, not hash(): Python
    salts hash() per process."""
    in_group = (
        rel_path
        if group_of(rel_path) == TOP_GROUP
        else rel_path.relative_to(rel_path.parts[0])
    )
    digest = hashlib.sha256(str(in_group).encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % spec.shards_per_group


def shard_name(spec: PackSpec, group: str, index: int) -> str:
    """The store path name of a shard. It stays the same from one pack
    version to the next, so the differ finds the old shard as a patch base."""
    return f"{spec.name}-{group}-{index}"


def shard_of(spec: PackSpec, rel_path: PurePosixPath) -> str:
    return shard_name(spec, group_of(rel_path), shard_index(spec, rel_path))


def source_files(spec: PackSpec, root: Path) -> List[PurePosixPath]:
    """The files of the pack under root, as sorted relative paths."""
    files = []
    for path in root.rglob("*"):
        if path.is_file() and not path.is_symlink():
            rel_path = PurePosixPath(path.relative_to(root).as_posix())
            if spec.include(rel_path):
                files.append(rel_path)
    return sorted(files)


def plan_shards(spec: PackSpec, root: Path) -> Dict[str, List[PurePosixPath]]:
    """Map each shard name to the sorted relative paths of its files. With
    fixed groups, every shard of every group is in the map, also when empty."""
    files = source_files(spec, root)
    groups = spec.groups
    if groups is None:
        groups = tuple(sorted({group_of(f) for f in files}))
    plan: Dict[str, List[PurePosixPath]] = {
        shard_name(spec, group, index): []
        for group in groups
        for index in range(spec.shards_per_group)
    }
    for rel_path in files:
        name = shard_of(spec, rel_path)
        if name not in plan:
            raise ValueError(f"{rel_path} is in no group of {spec.name}")
        plan[name].append(rel_path)
    return plan


# ---------------------------------------------------------------- NAR hash
# The NAR of a path is the serialisation that Nix hashes. The NAR hash of a
# shard is the hash of its fixed-output derivation, so CI and the adoption
# on a migrated card compute it here, without Nix.

_NAR_BLOCK = 1 << 20


class _NarWriter:
    def __init__(self, sink: Callable[[bytes], None]):
        self.sink = sink
        self.size = 0

    def _write(self, data: bytes) -> None:
        self.sink(data)
        self.size += len(data)

    def _pad(self, length: int) -> None:
        if length % 8:
            self._write(b"\0" * (8 - length % 8))

    def string(self, data: bytes) -> None:
        self._write(len(data).to_bytes(8, "little"))
        self._write(data)
        self._pad(len(data))

    def contents(self, handle: BinaryIO, length: int) -> None:
        self._write(length.to_bytes(8, "little"))
        left = length
        while left:
            block = handle.read(min(_NAR_BLOCK, left))
            if not block:
                raise OSError(f"file changed while it was read: {handle.name}")
            self._write(block)
            left -= len(block)
        self._pad(length)

    def node(self, path: Path) -> None:
        info = os.lstat(path)
        self.string(b"(")
        self.string(b"type")
        if stat.S_ISREG(info.st_mode):
            self.string(b"regular")
            if info.st_mode & stat.S_IXUSR:
                self.string(b"executable")
                self.string(b"")
            self.string(b"contents")
            with open(path, "rb") as handle:
                self.contents(handle, info.st_size)
        elif stat.S_ISLNK(info.st_mode):
            self.string(b"symlink")
            self.string(b"target")
            self.string(os.fsencode(os.readlink(path)))
        elif stat.S_ISDIR(info.st_mode):
            self.string(b"directory")
            for name in sorted(os.listdir(os.fsencode(path))):
                self.string(b"entry")
                self.string(b"(")
                self.string(b"name")
                self.string(name)
                self.string(b"node")
                self.node(path / os.fsdecode(name))
                self.string(b")")
        else:
            raise OSError(f"not a file, link or folder: {path}")
        self.string(b")")

    def tree(self, node: Any) -> None:
        """A folder tree that is not on disk: a dict of name to subtree, or
        the Path of a file. Each file is a regular file that is not
        executable, as in a shard."""
        self.string(b"(")
        self.string(b"type")
        if isinstance(node, dict):
            self.string(b"directory")
            for name in sorted(node, key=os.fsencode):
                self.string(b"entry")
                self.string(b"(")
                self.string(b"name")
                self.string(os.fsencode(name))
                self.string(b"node")
                self.tree(node[name])
                self.string(b")")
        else:
            self.string(b"regular")
            self.string(b"contents")
            with open(node, "rb") as handle:
                self.contents(handle, os.fstat(handle.fileno()).st_size)
        self.string(b")")


def file_tree(files: Dict[PurePosixPath, Path]) -> Dict[str, Any]:
    """The folder tree of `files`: relative path in the tree to the file on
    disk."""
    root: Dict[str, Any] = {}
    for rel_path, source in files.items():
        node = root
        for part in rel_path.parts[:-1]:
            node = node.setdefault(part, {})
        node[rel_path.name] = source
    return root


def nar_hash_tree(files: Dict[PurePosixPath, Path]) -> Tuple[str, int]:
    """The NAR hash and NAR size of a folder that would hold `files`, with
    the same result as nar_hash on such a folder."""
    digest = hashlib.sha256()
    writer = _NarWriter(digest.update)
    writer.string(b"nix-archive-1")
    writer.tree(file_tree(files))
    return "sha256-" + base64.b64encode(digest.digest()).decode(), writer.size


def nar_hash(path: Path) -> Tuple[str, int]:
    """The NAR hash of `path` in SRI form ("sha256-..."), and the NAR size.
    Nix stores the same two values for a valid store path."""
    digest = hashlib.sha256()
    writer = _NarWriter(digest.update)
    writer.string(b"nix-archive-1")
    writer.node(path)
    return "sha256-" + base64.b64encode(digest.digest()).decode(), writer.size


# ---------------------------------------------------------------- device
# The pack list of the running system (nixos/packs.nix).
PACK_LIST_FILE = Path("/etc/pifinder/packs.json")
# The packs that the user chose to download. Only the pack service writes it.
SELECTION_FILE = Path("/var/lib/pifinder/pack-selection.json")
# A new selection from the app. The pack service checks it and copies it to
# SELECTION_FILE.
SELECTION_REQUEST_FILE = Path("/run/pifinder/pack-selection-request.json")
# The state of each pack, from the pack service.
STATUS_FILE = Path("/run/pifinder/packs-status.json")
# One profile per pack. The app reads a pack only through its profile.
PROFILE_DIR = Path("/nix/var/nix/profiles/packs")
# Metadata stamped inside every pack store path (nixos/pkgs/data-pack.nix).
PACK_META_FILE = ".pifinder-pack.json"
SERVICE = "pifinder-packs.service"
# Garbage-collection roots of the shards that a migrated card adopted (ADR
# 0040). They keep the shards until the pack that refers to them is
# installed, and the app reads an adopted shard through its root.
ADOPTED_ROOT_DIR = Path("/nix/var/nix/gcroots/pifinder-packs")
# Written when the adoption is done. It runs only once.
ADOPTION_DONE_FILE = Path("/var/lib/pifinder/packs-adopted.json")
# The folder of the old files that a migrated card keeps, per pack.
ADOPTION_SOURCES = {
    "catalog-images": Path("/home/pifinder/PiFinder_data/catalog_images")
}

# The states in STATUS_FILE. "done" and "total" count bytes, or paths when
# "unit" is "paths". For NEEDS_SPACE, "total" is the space the pack needs and
# "done" the free space.
OFF = "off"
QUEUED = "queued"
ADOPTING = "adopting"
CHECKING = "checking"
DOWNLOADING = "downloading"
INSTALLING = "installing"
INSTALLED = "installed"
NEEDS_SPACE = "needs-space"
FAILED = "failed"
REMOVING = "removing"


@dataclass(frozen=True)
class Shard:
    name: str
    store_path: str
    nar_hash: str
    nar_size: int
    # The same shard in earlier versions of the pack.
    earlier: Tuple["Shard", ...] = ()


@dataclass(frozen=True)
class Pack:
    name: str
    format_version: int
    store_path: str
    bytes: int
    nar_size: int
    in_full_image: bool
    shards: Tuple[Shard, ...]


def parse_shard(name: str, raw: Any) -> Shard:
    return Shard(
        name=name,
        store_path=str(raw["storePath"]),
        nar_hash=str(raw["narHash"]),
        nar_size=int(raw["narSize"]),
        earlier=tuple(parse_shard(name, e) for e in raw.get("earlier", ())),
    )


def parse_pack_list(raw: Any) -> Dict[str, Pack]:
    packs = {}
    for entry in raw["packs"]:
        shards = tuple(parse_shard(str(s["name"]), s) for s in entry["shards"])
        pack = Pack(
            name=str(entry["name"]),
            format_version=int(entry["formatVersion"]),
            store_path=str(entry["storePath"]),
            bytes=int(entry["bytes"]),
            nar_size=int(entry["narSize"]),
            in_full_image=bool(entry["inFullImage"]),
            shards=shards,
        )
        packs[pack.name] = pack
    return packs


def load_pack_list(path: Path = PACK_LIST_FILE) -> Dict[str, Pack]:
    """The packs of a system. Empty when the list is missing or damaged."""
    try:
        return parse_pack_list(json.loads(path.read_text()))
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def _load_json_dict(path: Path) -> Dict[str, Any]:
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def load_selection(path: Path = SELECTION_FILE) -> Dict[str, bool]:
    """Pack name to on or off. Entries that are not a boolean are left out."""
    raw = _load_json_dict(path)
    return {k: v for k, v in raw.items() if isinstance(v, bool)}


def load_status(path: Path = STATUS_FILE) -> Dict[str, Dict[str, Any]]:
    raw = _load_json_dict(path)
    return {k: v for k, v in raw.items() if isinstance(v, dict)}


def write_json(path: Path, data: Any) -> None:
    """Replace `path` atomically and fsync file and parent directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(json.dumps(data, indent=1, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
            os.fchmod(fh.fileno(), 0o644)
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
    dir_fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def known_format(name: str, format_version: int) -> bool:
    """The app reads only a pack format that it knows."""
    spec = PACKS.get(name)
    return spec is not None and spec.format_version == format_version


def installed_format_version(root: Path) -> Optional[int]:
    """The formatVersion stamped inside an installed pack folder, or None."""
    raw = _load_json_dict(root / PACK_META_FILE)
    version = raw.get("formatVersion")
    if isinstance(version, int) and not isinstance(version, bool):
        return version
    return None


def installed_store_path(name: str, profile_dir: Path = PROFILE_DIR) -> Optional[str]:
    """Resolved store path behind the profile symlink of `name`, or None."""
    link = profile_dir / name
    try:
        resolved = link.resolve(strict=True)
    except OSError:
        return None
    return str(resolved) if resolved.is_dir() else None


def pack_root(
    name: str,
    profile_dir: Path = PROFILE_DIR,
) -> Optional[Path]:
    """The folder of an installed pack, through its profile. None when the
    pack is not installed or the installed pack carries a format that this
    code does not know."""
    root = profile_dir / name
    if not root.is_dir():
        return None
    fmt = installed_format_version(root)
    if fmt is None or not known_format(name, fmt):
        return None
    return root


PACK_ROOT_CHECK_SECONDS = 5.0


class PackRootCache:
    """Cached lookup of an installed pack's profile folder, re-checked at
    most every `interval` seconds so newly installed packs show up without
    restarting the app."""

    def __init__(
        self,
        name: str,
        interval: float = PACK_ROOT_CHECK_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._name = name
        self._interval = interval
        self._clock = clock
        self._root: Optional[Path] = None
        self._checked = -math.inf

    def get(self) -> Optional[Path]:
        now = self._clock()
        if now - self._checked >= self._interval:
            self._root = pack_root(self._name, profile_dir=PROFILE_DIR)
            self._checked = now
        return self._root

    def clear(self) -> None:
        self._checked = -math.inf


def request_selection(
    name: str,
    on: bool,
    request_file: Path = SELECTION_REQUEST_FILE,
    selection_file: Path = SELECTION_FILE,
) -> bool:
    """Ask the pack service to download (on) or delete (off) a pack. False
    when the service cannot be started, for example on a machine without
    it."""
    return request_selections({name: on}, request_file, selection_file)


def request_selections(
    changes: Dict[str, bool],
    request_file: Path = SELECTION_REQUEST_FILE,
    selection_file: Path = SELECTION_FILE,
) -> bool:
    """request_selection for several packs, with one restart of the pack
    service."""
    selection = load_selection(selection_file)
    selection.update(load_selection(request_file))
    selection.update(changes)
    try:
        write_json(request_file, selection)
    except OSError:
        return False
    # A restart also stops a download that runs, so "Delete" takes effect at once.
    try:
        result = subprocess.run(
            ["sudo", "-n", "systemctl", "restart", "--no-block", SERVICE],
            capture_output=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def adopted_file(spec: PackSpec, rel_path: PurePosixPath) -> Optional[Path]:
    """The file `rel_path` of the pack `spec` in an adopted shard, or None."""
    path = ADOPTED_ROOT_DIR / shard_of(spec, rel_path) / rel_path
    return path if path.is_file() else None
