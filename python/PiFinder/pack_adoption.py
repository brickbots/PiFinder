"""Adoption of the kept files on a migrated card (ADR 0040).

A card that moved from Raspbian keeps PiFinder_data/catalog_images. For each
shard in the pack list, this module puts the kept files of that shard into
the store as the shard, so that the card does not download them again:

1. Compute the NAR hash of the kept files in the shape of the shard. The
   pack list has the hash of the shard and of its earlier versions. If it is
   none of them, stop: that shard downloads later.
2. Copy the files to the store path of the shard with a reflink. The copy
   shares the disk blocks with the originals, so it uses no space.
3. Register the path with its hash and size, and check it with
   nix-store --verify-path.
4. Make a garbage-collection root for the shard, then delete the originals.

On any failure the copy is deleted, the originals stay, and the shard
downloads later. The app reads an adopted shard through its root until the
pack is installed. When a shard is adopted, the pack is selected. An adopted
earlier version is the base of the patch to the listed version.

Before step 1, kept files with a known damage get their good bytes back
(kept_file_repairs). Kept files that are not in the pack (the SDSS images)
are deleted. When the pack is installed, pack_service deletes the folder
with the files that are left.

pack_service starts this module once, in a private mount namespace in which
/nix/store is writable. Runs as root. Standard library only.
"""

from __future__ import annotations

import base64
import contextlib
import fcntl
import hashlib
import logging
import os
import tempfile
import shutil
import subprocess
from pathlib import Path, PurePosixPath
from typing import Dict, Iterator, List, Optional

from PiFinder import data_packs, kept_file_repairs, nixos_upgrade
from PiFinder.data_packs import Pack, PackSpec, Shard
from PiFinder.pack_service import Status

logger = logging.getLogger("PiFinder.pack_adoption")

# The ioctl that makes a reflink copy of a whole file (linux/fs.h).
FICLONE = 0x40049409
# A garbage collection takes this lock for writing. A shared lock keeps it
# out while a shard is in the store but not yet registered.
GC_LOCK = Path("/nix/var/nix/gc.lock")
# Nix sets the time of each store file to 1 s after the epoch.
STORE_TIME = 1
# With this variable set to 1, a file is copied when a reflink is not
# possible. Only the VM test (nixos/tests/packs) sets it: its /nix/store is
# an overlay, so a reflink from /home fails there.
COPY_ENV = "PIFINDER_ADOPT_COPY"


def local_shards(
    spec: PackSpec, root: Path, names: List[str]
) -> Dict[str, Dict[PurePosixPath, Path]]:
    """The kept files under `root` per shard, for the shards in `names`.
    A file in no group of the pack is left out."""
    wanted = set(names)
    shards: Dict[str, Dict[PurePosixPath, Path]] = {}
    for rel_path in data_packs.source_files(spec, root):
        if spec.groups is not None and data_packs.group_of(rel_path) not in spec.groups:
            continue
        name = data_packs.shard_of(spec, rel_path)
        if name in wanted:
            shards.setdefault(name, {})[rel_path] = root / rel_path
    return shards


@contextlib.contextmanager
def gc_shared_lock() -> Iterator[None]:
    GC_LOCK.parent.mkdir(parents=True, exist_ok=True)
    with open(GC_LOCK, "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_SH)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def reflink(source: Path, dest: Path) -> None:
    """Copy a file with a reflink. It fails on a file system without
    reflinks: a real copy would use the space twice."""
    with open(source, "rb") as src, open(dest, "xb") as dst:
        try:
            fcntl.ioctl(dst.fileno(), FICLONE, src.fileno())
        except OSError:
            if os.environ.get(COPY_ENV) != "1":
                raise
            shutil.copyfileobj(src, dst)


def copy_shard(files: Dict[PurePosixPath, Path], dest: Path) -> None:
    """Make the store path `dest` with the files, with the owner, modes and
    times that Nix gives a store path."""
    dest.mkdir()
    folders = {dest}
    for rel_path, source in sorted(files.items()):
        target = dest / rel_path
        for parent in reversed(target.relative_to(dest).parents[:-1]):
            folder = dest / parent
            if folder not in folders:
                folder.mkdir()
                folders.add(folder)
        reflink(source, target)
        os.chown(target, 0, 0)
        os.chmod(target, 0o444)
        os.utime(target, (STORE_TIME, STORE_TIME))
    for folder in sorted(folders, reverse=True):
        os.chown(folder, 0, 0)
        os.chmod(folder, 0o555)
        os.utime(folder, (STORE_TIME, STORE_TIME))


def registration(shard: Shard) -> str:
    """The input of nix-store --register-validity --hash-given: path, hash,
    NAR size, deriver (none) and the number of references (none)."""
    digest = base64.b64decode(shard.nar_hash.split("-", 1)[1])
    return f"{shard.store_path}\nsha256:{digest.hex()}\n{shard.nar_size}\n\n0\n"


def register(shard: Shard) -> None:
    nixos_upgrade.command(
        ["nix-store", "--register-validity", "--hash-given"],
        input_text=registration(shard),
        timeout=300,
    )


def verified(store_path: str) -> bool:
    try:
        result = nixos_upgrade.command(
            ["nix-store", "--verify-path", store_path], check=False, timeout=1800
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    return result.returncode == 0


def path_valid(store_path: str) -> bool:
    try:
        result = nixos_upgrade.command(
            ["nix-store", "--check-validity", store_path], check=False, timeout=60
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    return result.returncode == 0


def discard(store_path: str) -> None:
    """Delete a copy that is not adopted."""
    path = Path(store_path)
    if not path.exists() and not path.is_symlink():
        return
    if path_valid(store_path):
        nixos_upgrade.command(
            ["nix-store", "--delete", store_path], check=False, timeout=600
        )
        return
    for folder, _dirs, _files in os.walk(path):
        os.chmod(folder, 0o755)
    shutil.rmtree(path)


def add_root(shard: Shard) -> None:
    data_packs.ADOPTED_ROOT_DIR.mkdir(parents=True, exist_ok=True)
    link = data_packs.ADOPTED_ROOT_DIR / shard.name
    tmp = link.with_name(f".{shard.name}.tmp")
    tmp.unlink(missing_ok=True)
    os.symlink(shard.store_path, tmp)
    os.replace(tmp, link)


def adopt_shard(listed: Shard, files: Dict[PurePosixPath, Path]) -> bool:
    """Put the kept files of one shard into the store. True when the listed
    shard or an earlier version of it is in the store afterwards."""
    shard = listed
    if path_valid(shard.store_path):
        add_root(shard)
    else:
        found = data_packs.nar_hash_tree(files)
        for shard in (listed, *listed.earlier):
            if found == (shard.nar_hash, shard.nar_size):
                break
        else:
            logger.info("%s: the kept files differ from the shard", listed.name)
            return False
        discard(shard.store_path)
        try:
            with gc_shared_lock():
                copy_shard(files, Path(shard.store_path))
                register(shard)
                if not verified(shard.store_path):
                    raise nixos_upgrade.UpgradeError("nix-store --verify-path failed")
                add_root(shard)
        except (
            OSError,
            nixos_upgrade.UpgradeError,
            subprocess.SubprocessError,
        ) as exc:
            # gc_shared_lock is already released here, so discard() can run
            # nix-store --delete (which takes an exclusive lock on gc.lock)
            # without self-deadlocking.
            logger.warning("%s: cannot adopt the kept files: %s", shard.name, exc)
            try:
                discard(shard.store_path)
            except (OSError, subprocess.SubprocessError) as discard_exc:
                logger.warning(
                    "%s: cannot delete the copy: %s", shard.name, discard_exc
                )
            return False
    for source in files.values():
        source.unlink(missing_ok=True)
    return True


def adopted_before(shard: Shard) -> bool:
    """True when a run that stopped before its end adopted the shard: the
    root exists and the path is valid. That run can have deleted all the
    kept files of the shard."""
    link = data_packs.ADOPTED_ROOT_DIR / shard.name
    if not link.is_symlink():
        return False
    target = os.readlink(link)
    versions = (shard, *shard.earlier)
    return target in [v.store_path for v in versions] and path_valid(target)


def adopt(pack: Pack, spec: PackSpec, root: Path, status: Status) -> int:
    """Adopt each shard of `pack` from the kept files under `root`. Returns
    the number of shards in the store afterwards."""
    by_name = local_shards(spec, root, [shard.name for shard in pack.shards])
    adopted = 0
    total = len(pack.shards)
    for done, shard in enumerate(pack.shards):
        status.set(pack.name, data_packs.ADOPTING, done, total, unit="paths")
        files = by_name.get(shard.name)
        if files and adopt_shard(shard, files):
            adopted += 1
        elif not files and adopted_before(shard):
            adopted += 1
    logger.info("%s: adopted %d of %d shards", pack.name, adopted, total)
    return adopted


def repair_kept_files(name: str, root: Path) -> int:
    """Write the good block into each kept file of the pack `name` that has
    a known damage (kept_file_repairs). A file with other bytes stays as it
    is. Returns the number of repaired files."""
    repaired = 0
    for repair in kept_file_repairs.REPAIRS.get(name, ()):
        path = root / repair.rel_path
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            with os.fdopen(fd, "rb") as fh:
                stat = os.fstat(fh.fileno())
                data = fh.read()
        except OSError:
            continue
        if hashlib.sha256(data).hexdigest() != repair.damaged_sha256:
            continue
        block = base64.b64decode(repair.block_base64)
        fixed = data[: repair.offset] + block + data[repair.offset + len(block) :]
        if hashlib.sha256(fixed).hexdigest() != repair.good_sha256:
            logger.warning("%s: the repair gives other bytes", repair.rel_path)
            continue
        tmp_path: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=path.parent,
                prefix=f".{path.name}.",
                suffix=".repair",
                delete=False,
            ) as fh:
                tmp_path = Path(fh.name)
                fh.write(fixed)
                fh.flush()
                os.fchown(fh.fileno(), stat.st_uid, stat.st_gid)
                os.fchmod(fh.fileno(), stat.st_mode & 0o7777)
            os.replace(tmp_path, path)
            tmp_path = None
        except OSError as exc:
            logger.warning("%s: cannot repair: %s", repair.rel_path, exc)
            continue
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
        repaired += 1
    return repaired


def delete_unused(spec: PackSpec, root: Path) -> int:
    """Delete the kept files under `root` that are not in the pack: the
    SDSS images and stray files. The app does not read them. Returns the
    number of deleted files."""
    deleted = 0
    for path in root.rglob("*"):
        if path.is_dir() and not path.is_symlink():
            continue
        if spec.include(PurePosixPath(path.relative_to(root).as_posix())):
            continue
        try:
            path.unlink()
        except OSError as exc:
            logger.warning("cannot delete %s: %s", path, exc)
            continue
        deleted += 1
    return deleted


def run() -> int:
    if data_packs.ADOPTION_DONE_FILE.exists():
        return 0
    packs = data_packs.load_pack_list(data_packs.PACK_LIST_FILE)
    status = Status()
    result: Dict[str, Dict[str, int]] = {}
    for name, root in data_packs.ADOPTION_SOURCES.items():
        pack: Optional[Pack] = packs.get(name)
        spec = data_packs.PACKS.get(name)
        if pack is None or spec is None or not root.is_dir():
            continue
        if not data_packs.known_format(name, pack.format_version):
            continue
        repaired = repair_kept_files(name, root)
        if repaired:
            logger.info("%s: repaired %d damaged kept files", name, repaired)
        adopted = adopt(pack, spec, root, status)
        logger.info("%s: deleted %d unused files", name, delete_unused(spec, root))
        result[name] = {"adopted": adopted, "shards": len(pack.shards)}
        if adopted:
            selection = data_packs.load_selection(data_packs.SELECTION_FILE)
            selection[name] = True
            data_packs.write_json(data_packs.SELECTION_FILE, selection)
    if result:
        data_packs.write_json(data_packs.ADOPTION_DONE_FILE, result)
    return 0


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    try:
        return run()
    except Exception:  # noqa: BLE001 — the files stay; the shards download later
        logger.exception("adoption failed")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
