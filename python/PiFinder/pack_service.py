"""pifinder-packs: make the pack profiles match the pack list and the
selection (ADR 0040).

Runs as root, started by its timer, by the app when the user turns a pack
on or off, and at boot. For each pack in the pack list of the running
system:

- on: download the listed version with nix build and set its profile. A
  pack that has an older version gets patches for its changed shards from
  the differ first. Any failure of the differ falls back to a normal
  download.
- off: remove the profile and delete the pack and its shards at once.

A pack that is no longer in the list is retired: its profile stays while a
kept system generation still lists it, so a rollback still finds it.

On a migrated card, the first run adopts the kept files as shards
(pack_adoption) before it downloads anything.

The state of each pack goes to data_packs.STATUS_FILE. Standard library
only, like nixos_upgrade.
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

from PiFinder import data_packs, delta_updates, nixos_upgrade
from PiFinder.data_packs import Pack

logger = logging.getLogger("PiFinder.pack_service")

SYSTEM_PROFILE_DIR = Path("/nix/var/nix/profiles")
PACK_LOG_FILE = Path("/run/pifinder/packs-nix.log")
# The pack cache: the public S3 bucket with the packs and their shards. The
# NixOS module sets it (nixos/packs.nix). Empty: the packs are only in the
# Attic caches.
PACK_CACHE_ENV = "PIFINDER_PACK_CACHE"
# A selection change while a run is busy starts a new pass. More passes than
# this in one run mean that something rewrites the request in a loop.
MAX_PASSES = 5

_PROGRESS_RE = re.compile(r"^(downloading|installing) (\d+)/(\d+)( paths)?")


class Status:
    """The state of each pack, written to STATUS_FILE on each change."""

    def __init__(self, path: Optional[Path] = None):
        self.path = path or data_packs.STATUS_FILE
        self.packs: Dict[str, Dict[str, Any]] = {}

    def set(
        self,
        name: str,
        state: str,
        done: int = 0,
        total: int = 0,
        error: str = "",
        unit: str = "bytes",
    ) -> None:
        entry = {"state": state, "done": done, "total": total, "unit": unit}
        if error:
            entry["error"] = error
        if self.packs.get(name) == entry:
            return
        self.packs[name] = entry
        try:
            data_packs.write_json(self.path, self.packs)
        except OSError as exc:
            logger.warning("cannot write %s: %s", self.path, exc)

    def drop_except(self, names: Iterable[str]) -> None:
        keep = set(names)
        for name in [n for n in self.packs if n not in keep]:
            del self.packs[name]

    def progress_writer(self, name: str) -> Callable[[str], None]:
        """A status writer for nixos_upgrade.run_build."""

        def write(line: str) -> None:
            match = _PROGRESS_RE.match(line)
            if match is None:
                return
            state = (
                data_packs.DOWNLOADING
                if match.group(1) == "downloading"
                else data_packs.INSTALLING
            )
            unit = (
                "paths" if match.group(4) or state == data_packs.INSTALLING else "bytes"
            )
            self.set(name, state, int(match.group(2)), int(match.group(3)), unit=unit)

        return write


# ---------------------------------------------------------------- profiles


def profile_link(name: str) -> Path:
    return data_packs.PROFILE_DIR / name


def profile_target(name: str) -> Optional[str]:
    """The store path that the profile of `name` points to, or None."""
    link = profile_link(name)
    try:
        return str(link.resolve(strict=True))
    except OSError:
        return None


_GENERATION_RE = re.compile(r"^(?P<name>.+)-(?P<number>\d+)-link$")


def profile_generations(name: str) -> Dict[int, str]:
    """Generation number to store path, for the profile of `name`."""
    found: Dict[int, str] = {}
    try:
        entries = list(data_packs.PROFILE_DIR.iterdir())
    except OSError:
        return found
    for entry in entries:
        match = _GENERATION_RE.match(entry.name)
        if match is None or match.group("name") != name:
            continue
        try:
            found[int(match.group("number"))] = os.readlink(entry)
        except OSError:
            continue
    return found


def profile_names() -> List[str]:
    """The packs that have a profile."""
    names = set()
    try:
        entries = list(data_packs.PROFILE_DIR.iterdir())
    except OSError:
        return []
    for entry in entries:
        match = _GENERATION_RE.match(entry.name)
        names.add(match.group("name") if match else entry.name)
    return sorted(n for n in names if not n.startswith("."))


def kept_pack_paths() -> Dict[str, set]:
    """Pack name to the store paths that a kept system generation lists. A
    rollback to one of these generations needs its pack versions."""
    kept: Dict[str, set] = {}
    try:
        entries = list(SYSTEM_PROFILE_DIR.iterdir())
    except OSError:
        return kept
    for entry in entries:
        if not re.fullmatch(r"system-\d+-link", entry.name):
            continue
        listed = data_packs.load_pack_list(entry / "etc" / "pifinder" / "packs.json")
        for pack in listed.values():
            kept.setdefault(pack.name, set()).add(pack.store_path)
    return kept


# ---------------------------------------------------------------- store


def path_valid(store_path: str) -> bool:
    if not Path(store_path).exists():
        return False
    try:
        result = nixos_upgrade.command(
            ["nix-store", "--check-validity", store_path], check=False, timeout=60
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    return result.returncode == 0


def references(store_path: str) -> List[str]:
    try:
        result = nixos_upgrade.command(
            ["nix-store", "--query", "--references", store_path],
            check=False,
            timeout=60,
        )
    except (subprocess.TimeoutExpired, OSError):
        return []
    if result.returncode != 0:
        return []
    return [p for p in result.stdout.split() if p != store_path]


def delete_paths(paths: Iterable[str]) -> None:
    """Delete the paths that nothing else needs. One call deletes them all
    when it can. When a path is still alive, for example a shard that
    another pack version still uses, that call fails, and each path is then
    deleted on its own."""
    valid = [p for p in dict.fromkeys(paths) if Path(p).exists()]
    if not valid:
        return
    try:
        result = nixos_upgrade.command(
            ["nix-store", "--delete", *valid], check=False, timeout=1800
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        logger.warning("nix-store --delete failed: %s", exc)
        return
    if result.returncode == 0:
        return
    for path in valid:
        if not Path(path).exists():
            continue
        try:
            nixos_upgrade.command(
                ["nix-store", "--delete", path], check=False, timeout=600
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            logger.warning("nix-store --delete %s failed: %s", path, exc)


def release_adopted(pack: Pack) -> None:
    """Remove the roots of the adopted shards of `pack`. An installed pack
    refers to its shards, and a pack that is off must not keep them. Nothing
    else uses an adopted earlier version of a shard, so it is deleted."""
    for shard in pack.shards:
        (data_packs.ADOPTED_ROOT_DIR / shard.name).unlink(missing_ok=True)
    earlier = [e.store_path for shard in pack.shards for e in shard.earlier]
    if earlier:
        delete_paths(earlier)


def delete_kept_folder(name: str) -> None:
    """Delete the folder of the old files of a migrated card. The installed
    pack holds all the files that the app reads from it."""
    root = data_packs.ADOPTION_SOURCES.get(name)
    if root is None or not root.is_dir():
        return
    shutil.rmtree(root, ignore_errors=True)
    logger.info("%s: deleted the old folder %s", name, root)


def run_adoption() -> None:
    """Adopt the kept files of a migrated card, once. The adoption writes to
    /nix/store, so it runs in a private mount namespace in which the store
    is writable."""
    if data_packs.ADOPTION_DONE_FILE.exists():
        return
    if not any(root.is_dir() for root in data_packs.ADOPTION_SOURCES.values()):
        return
    script = (
        "if mountpoint -q /nix/store; then mount -o remount,rw,bind /nix/store; fi"
        ' && exec "$0" -m PiFinder.pack_adoption'
    )
    try:
        result = subprocess.run(
            ["unshare", "--mount", "--propagation", "private", "--"]
            + ["sh", "-c", script, sys.executable],
            check=False,
        )
    except OSError as exc:
        logger.warning("cannot start the adoption: %s", exc)
        return
    if result.returncode != 0:
        logger.warning("adoption failed: rc=%s", result.returncode)


def set_profile(name: str, store_path: str) -> None:
    data_packs.PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    nixos_upgrade.command(
        ["nix-env", "-p", str(profile_link(name)), "--set", store_path],
        timeout=300,
    )


def remove_profile(name: str) -> List[str]:
    """Remove the profile of `name` with all its generations. Returns the
    store paths that the generations pointed to."""
    targets = list(profile_generations(name).values())
    current = profile_target(name)
    if current:
        targets.append(current)
    for number in profile_generations(name):
        (data_packs.PROFILE_DIR / f"{name}-{number}-link").unlink(missing_ok=True)
    link = profile_link(name)
    if link.is_symlink():
        link.unlink()
    return list(dict.fromkeys(targets))


def prune_generations(
    name: str,
    kept: Dict[str, set],
    *,
    delete: bool = True,
) -> int:
    """Remove the old generations of a pack profile that no kept system
    generation lists. When `delete` is true, immediately delete the
    unreferenced pack paths and shards from the store. Returns the number
    of unlinked generation links."""
    current = profile_target(name)
    keep_targets = kept.get(name, set())
    removed_targets: List[str] = []
    removed_count = 0
    for number, target in profile_generations(name).items():
        if target == current or target in keep_targets:
            continue
        link = data_packs.PROFILE_DIR / f"{name}-{number}-link"
        try:
            link.unlink()
            removed_count += 1
        except FileNotFoundError:
            continue
        removed_targets.append(target)
    if delete and removed_targets:
        unique_targets = list(dict.fromkeys(removed_targets))
        shards: List[str] = []
        for target in unique_targets:
            shards += references(target)
        # Packs first: a pack refers to its shards. delete_paths skips any
        # path still held by the active pack or another kept generation.
        delete_paths(unique_targets)
        delete_paths(shards)
    return removed_count


def prune_all_profiles(*, keep_rollback: bool = True, delete: bool = True) -> int:
    """Prune old generations across every pack profile.

    When `keep_rollback` is true, keep every pack version listed by any kept
    system generation. When false, drop every non-current pack generation so
    its unreferenced shards can be reclaimed.
    """
    kept = kept_pack_paths() if keep_rollback else {}
    removed = 0
    for name in profile_names():
        removed += prune_generations(name, kept, delete=delete)
    return removed


def free_pack_space(needed: int) -> int:
    """Reclaim space from old pack generations when free space is below
    `needed`. First prunes generations no kept system generation lists; if
    space is still short (outside recovery mode), drops non-current pack
    rollback generations while keeping each pack's active version."""
    free = nixos_upgrade.free_bytes()
    if free >= needed:
        return free
    logger.warning(
        "%d bytes free, %d needed: pruning old pack generations", free, needed
    )
    prune_all_profiles(keep_rollback=True, delete=True)
    free = nixos_upgrade.free_bytes()
    if free >= needed:
        return free
    if not nixos_upgrade.generations.recovery_mode_active():
        prune_all_profiles(keep_rollback=False, delete=True)
        free = nixos_upgrade.free_bytes()
    return free


# ---------------------------------------------------------------- actions


def missing_estimate(pack: Pack) -> Optional[nixos_upgrade.DownloadEstimate]:
    """The paths of the pack that the store does not hold, with their NAR
    sizes. The pack path itself holds only links; its size counts as 0."""
    closure = ((pack.store_path, 0),) + tuple(
        (shard.store_path, shard.nar_size) for shard in pack.shards
    )
    return nixos_upgrade.estimate_from_closure(pack.store_path, closure)


def pack_caches() -> tuple[str, ...]:
    """The caches that serve the signed narinfos of the packs: the pack
    cache first, then the Attic caches."""
    url = os.environ.get(PACK_CACHE_ENV, "").strip().rstrip("/")
    return ((url,) if url else ()) + tuple(nixos_upgrade.CACHES)


def _store_shards_by_name(
    names: set[str], store_dir: Optional[Path] = None
) -> Dict[str, List[str]]:
    """Exact shard name -> matching store paths in `store_dir`, newest first."""
    if not names:
        return {}
    root = delta_updates.STORE_DIR if store_dir is None else store_dir
    found: Dict[str, List[tuple[float, str]]] = {}
    try:
        with os.scandir(root) as entries:
            for entry in entries:
                if entry.name.endswith((".drv", ".lock")):
                    continue
                parts = delta_updates.split_store_path(entry.path)
                if parts is None or parts[1] not in names:
                    continue
                try:
                    mtime = entry.stat(follow_symlinks=False).st_mtime
                except OSError:
                    mtime = 0.0
                found.setdefault(parts[1], []).append((mtime, entry.path))
    except OSError:
        return {}
    return {
        name: [path for _mtime, path in sorted(items, reverse=True)]
        for name, items in found.items()
    }


def patch_bases(pack: Pack, old_pack: Optional[str]) -> Dict[str, List[str]]:
    """Map each shard of `pack` to up to MAX_CANDIDATES local shards with
    the exact same shard name, best guess first:
      1. Active pack profile (`old_pack`)
      2. Other kept generations of this pack profile (newest first)
      3. Adopted shard roots (`/nix/var/nix/gcroots/pifinder-packs/<shard>`)
      4. Any other matching shard in `/nix/store` (newest mtime first)
    """
    shard_names = {shard.name for shard in pack.shards}
    by_name: Dict[str, List[str]] = {}

    def add(name: str, path: str) -> None:
        if name not in shard_names:
            return
        bucket = by_name.setdefault(name, [])
        if path not in bucket:
            bucket.append(path)

    pack_targets: List[str] = []
    if old_pack:
        pack_targets.append(old_pack)
    for _num, target in sorted(profile_generations(pack.name).items(), reverse=True):
        if target not in pack_targets:
            pack_targets.append(target)
    for target in pack_targets:
        for path in references(target):
            parts = delta_updates.split_store_path(path)
            if parts is not None:
                add(parts[1], path)

    for shard in pack.shards:
        link = data_packs.ADOPTED_ROOT_DIR / shard.name
        try:
            if link.is_symlink():
                resolved = str(link.resolve(strict=True))
                parts = delta_updates.split_store_path(resolved)
                if parts is not None and parts[1] == shard.name:
                    add(shard.name, resolved)
        except OSError:
            continue

    for name, paths in _store_shards_by_name(shard_names).items():
        for path in paths:
            add(name, path)

    bases: Dict[str, List[str]] = {}
    for shard in pack.shards:
        candidates = [p for p in by_name.get(shard.name, []) if p != shard.store_path]
        if candidates:
            bases[shard.store_path] = candidates[: delta_updates.MAX_CANDIDATES]
    return bases


def import_staged_shard(target: str, cache: Path) -> bool:
    """Import one delta-reconstructed shard from `cache` into `/nix/store`.

    Uses `--option substituters file://...` so Nix verifies the signed
    narinfo against trusted-public-keys without falling back to the network.
    """
    url = f"file://{cache}"
    try:
        result = nixos_upgrade.command(
            [
                "nix",
                "build",
                target,
                "--max-jobs",
                "0",
                "--no-link",
                "--option",
                "substituters",
                url,
            ],
            check=False,
            timeout=600,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        logger.warning("cannot import staged shard %s: %s", target, exc)
        return False
    if result.returncode != 0:
        logger.warning(
            "staged shard %s failed import (rc=%d): %s",
            target,
            result.returncode,
            (result.stderr or "").strip()[:200],
        )
        return False
    return True


def _activate_pack(pack: Pack, status: Status) -> bool:
    name = pack.name
    try:
        set_profile(name, pack.store_path)
    except (nixos_upgrade.UpgradeError, subprocess.TimeoutExpired, OSError) as exc:
        logger.error("%s: cannot set the profile: %s", name, exc)
        status.set(name, data_packs.FAILED, error="cannot set the profile")
        return False
    release_adopted(pack)
    delete_kept_folder(name)
    status.set(name, data_packs.INSTALLED, pack.nar_size, pack.nar_size)
    logger.info("%s: installed %s", name, pack.store_path)
    return True


def install(pack: Pack, status: Status) -> bool:
    """Download the listed version of `pack` and set its profile."""
    name = pack.name
    current = profile_target(name)
    if path_valid(pack.store_path):
        if current == pack.store_path:
            status.set(name, data_packs.INSTALLED, pack.nar_size, pack.nar_size)
            return True
        return _activate_pack(pack, status)

    status.set(name, data_packs.CHECKING)
    estimate = missing_estimate(pack)
    if estimate is None:
        status.set(name, data_packs.FAILED, error="cannot check the store")
        return False
    needed = estimate.total_bytes + nixos_upgrade.SPACE_RESERVE_BYTES
    free = free_pack_space(needed)
    if free < needed:
        status.set(name, data_packs.NEEDS_SPACE, free, needed)
        return False

    staged = delta_updates.StagedCache()
    bases = patch_bases(pack, current)
    if bases:
        staged = delta_updates.prefetch_deltas(
            pack.store_path,
            estimate.paths,
            pack_caches(),
            progress=lambda step, done, total: status.set(
                name,
                data_packs.INSTALLING if step == "applying" else data_packs.CHECKING,
                done,
                total,
                unit="paths",
            ),
            bases=bases,
            work_root=delta_updates.WORK_ROOT / "packs",
            on_staged=import_staged_shard,
            max_workers=1,
        )
    try:
        if staged.imported > 0:
            refreshed = missing_estimate(pack)
            if refreshed is not None:
                estimate = refreshed
        rc = nixos_upgrade.run_build(
            pack.store_path,
            estimate,
            log_file=PACK_LOG_FILE,
            substituter=staged.url,
            patched_bytes=staged.nar_bytes,
            patched_paths=staged.count,
            status_writer=status.progress_writer(name),
        )
    finally:
        staged.cleanup()
    if rc != 0:
        if nixos_upgrade.log_says_no_space(PACK_LOG_FILE):
            # Delete unrooted paths left by the failed download so the card is
            # not left full; nix-store --delete skips paths held by any profile
            # or adoption root.
            delete_paths([pack.store_path, *(s.store_path for s in pack.shards)])
            status.set(name, data_packs.NEEDS_SPACE, nixos_upgrade.free_bytes(), needed)
            return False
        availability = nixos_upgrade.classify_store_path(pack.store_path, pack_caches())
        if availability == nixos_upgrade.UNREACHABLE:
            error = "offline"
        elif availability == nixos_upgrade.ABSENT:
            error = "not in the cache"
        else:
            error = "download failed"
        status.set(name, data_packs.FAILED, error=error)
        return False
    return _activate_pack(pack, status)


def remove(name: str, pack: Optional[Pack], status: Optional[Status]) -> None:
    """Remove the profile of `name` and delete its paths, and the paths of
    the listed version: a stopped download can leave shards without a
    profile."""
    if status is not None:
        status.set(name, data_packs.REMOVING)
    targets = remove_profile(name)
    shards: List[str] = []
    for target in targets:
        shards += references(target)
    if pack is not None:
        release_adopted(pack)
        targets.append(pack.store_path)
        shards += [shard.store_path for shard in pack.shards]
    # The packs first: a pack refers to its shards.
    delete_paths(targets)
    delete_paths(shards)
    if status is not None:
        status.set(name, data_packs.OFF)
    logger.info("%s: removed", name)


def retire(packs: Dict[str, Pack], kept: Dict[str, set]) -> None:
    """Remove the profiles of packs that neither the running system nor a
    kept system generation lists."""
    for name in profile_names():
        if name in packs or name in kept:
            continue
        logger.info("%s: retired", name)
        remove(name, None, None)


def apply_request(packs: Dict[str, Pack]) -> bool:
    """Copy a new selection from the app into the selection file. Only the
    packs of the running system can change. True when there was a request."""
    request_file = data_packs.SELECTION_REQUEST_FILE
    selection_file = data_packs.SELECTION_FILE
    if not request_file.exists():
        return False
    request = data_packs.load_selection(request_file)
    request_file.unlink(missing_ok=True)
    selection = data_packs.load_selection(selection_file)
    for name, on in request.items():
        if name in packs:
            selection[name] = on
    data_packs.write_json(selection_file, selection)
    return True


def upgrade_running() -> bool:
    """True while pifinder-upgrade.service is running (Type=oneshot reports
    'activating' while downloading/installing)."""
    try:
        result = subprocess.run(
            ["systemctl", "is-active", "pifinder-upgrade.service"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.stdout.strip() in ("activating", "active")


def has_pack_files(pack: Pack) -> bool:
    """True when the pack, any of its shards, or any adoption root is on disk
    (including after an interrupted download or partial adoption)."""
    return (
        Path(pack.store_path).exists()
        or any(Path(shard.store_path).exists() for shard in pack.shards)
        or any(
            (data_packs.ADOPTED_ROOT_DIR / shard.name).exists() for shard in pack.shards
        )
    )


def run_pass(packs: Dict[str, Pack], status: Status) -> None:
    selection = data_packs.load_selection(data_packs.SELECTION_FILE)
    status.drop_except(packs)
    for name, pack in packs.items():
        if selection.get(name):
            if profile_target(name) != pack.store_path:
                status.set(name, data_packs.QUEUED)
        elif profile_target(name) is None and not has_pack_files(pack):
            status.set(name, data_packs.OFF)
    for name, pack in packs.items():
        if selection.get(name):
            install(pack, status)
        elif profile_target(name) is not None or has_pack_files(pack):
            remove(name, pack, status)
    kept = kept_pack_paths()
    retire(packs, kept)
    for name in packs:
        prune_generations(name, kept)


def run() -> int:
    if upgrade_running():
        logger.info("OS upgrade is running; deferring pack service")
        return 0
    run_adoption()
    packs = data_packs.load_pack_list(data_packs.PACK_LIST_FILE)
    status = Status()
    for _ in range(MAX_PASSES):
        apply_request(packs)
        run_pass(packs, status)
        if not data_packs.SELECTION_REQUEST_FILE.exists():
            break
    return 0


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.parse_args(list(argv) if argv is not None else None)
    logging.basicConfig(level=logging.INFO)
    try:
        return run()
    except Exception:  # noqa: BLE001 — log the fault; the timer runs it again
        logger.exception("pack service failed")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
