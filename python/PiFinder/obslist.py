#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
Observing list management for PiFinder.

Reads observing lists in any supported format (via obslist_formats),
resolves entries against the PiFinder catalog database, and provides
the list as CompositeObject instances for the UI.

Writing always produces SkySafari .skylist format.

The process keeps two things in memory, so a list opens fast the second time:
the parsed list per file (see _read_obs_list) and the name index of each
ArrayCatalog (see _array_names). Resolution against the catalogs runs at
every read, so the objects always come from the current catalogs.
"""

from __future__ import annotations

import os
import logging
import re
import weakref
from typing import Dict, List, Optional, Tuple, Union

import numpy as np

from PiFinder import utils
from PiFinder.calc_utils import sf_utils
from PiFinder.obj_types import OBJ_TYPES
from PiFinder.catalog_base import CatalogBase, VirtualIDManager
from PiFinder.catalogs import ArrayCatalog, Catalogs
from PiFinder.composite_object import CompositeObject
from PiFinder.designations import is_ambiguous_designation, listing_named
from PiFinder.ui.ui_utils import normalize
from PiFinder.obslist_formats import (
    ObsList,
    ObsListEntry,
    SUPPORTED_EXTENSIONS,
    read_file as formats_read_file,
    write_skylist,
)

logger = logging.getLogger("Observation.List")

OBSLIST_DIR = f"{utils.data_dir}/obslists/"


def write_list(catalog_objects, name):
    """
    Writes the list of catalog objects
    to a .skylist file.
    """
    entries = [_entry_from_composite(obj) for obj in catalog_objects]
    obs_list = ObsList(name=name, entries=entries)
    content = write_skylist(obs_list)
    with open(OBSLIST_DIR + name + ".skylist", "w") as f:
        f.write(content)


def _entry_from_composite(obj: CompositeObject) -> ObsListEntry:
    """Convert a CompositeObject to an ObsListEntry."""
    return ObsListEntry(
        name=obj.display_name,
        ra=obj.ra,
        dec=obj.dec,
        obj_type=obj.obj_type,
        mag=obj.mag,
        size=obj.size,
        catalog_code=obj.catalog_code,
        sequence=obj.sequence,
        description=obj.description,
    )


def resolve_object(catalog_numbers, catalogs: Catalogs):
    """
    Takes a list of catalog number strings
    (e.g. ["M 31", "NGC 224"]) and tries to
    find a matching object in the PiFinder DB.

    Each string is read by listing_named, the parser the catalog import uses,
    so "Cr 399" and "Collinder 399" both name Collinder 399, and "H 24" (a
    double-star discoverer, not Herschel 400) names nothing.

    Pure lookup: returns the shared catalog object (or None). Callers must not
    mutate its catalog description; per-list text goes in `list_descriptions`.
    """
    for catalog_number in catalog_numbers:
        listing = listing_named(catalog_number)
        if listing:
            _object = catalogs.get_object(*listing)
            if _object:
                return _object
    return None


def resolve_entry(entry: ObsListEntry, catalogs: Catalogs):
    """
    Catalog-keyed resolution of one observing list entry, or None.

    A SkySafari entry's catalog numbers are source spellings, so each goes
    through resolve_object. Every other entry's catalog code and sequence were
    already parsed by its reader (see ObsListEntry), or are the native
    format's own catalog key, so they are looked up as they are.
    """
    if entry.catalog_names:
        return resolve_object(entry.catalog_names, catalogs)
    if entry.catalog_code and entry.sequence:
        return catalogs.get_object(entry.catalog_code, entry.sequence)
    return None


def _coordinate_object(entry: ObsListEntry, index: int) -> CompositeObject:
    """
    Creates a CompositeObject from an ObsListEntry's coordinates
    when catalog resolution fails.
    """
    const = ""
    if entry.ra is not None and entry.dec is not None:
        try:
            const = sf_utils.radec_to_constellation(entry.ra, entry.dec)
        except Exception:
            pass
    virtual_id = VirtualIDManager.mint_id()
    # Only known type codes may reach the object: a raw source string like
    # "Nebula" matches no Type filter entry, so the object would import but
    # never display. Unknown types become '?' and stay visible.
    obj_type = entry.obj_type if entry.obj_type in OBJ_TYPES else "?"
    return CompositeObject(
        id=virtual_id,
        object_id=virtual_id,
        ra=entry.ra,
        dec=entry.dec,
        obj_type=obj_type,
        const=const,
        size=entry.size,
        # Coordinate objects always carry catalog code OBS (see Catalog
        # CONTEXT.md). A name like "CGCS135" parses to a bogus catalog code that
        # resolves to nothing, so don't let it leak onto the object -- it breaks
        # display and the OBS whitelist. The original designation lives in names.
        catalog_code="OBS",
        sequence=index + 1,
        # No description fallback to the name: that just duplicates the name
        # (shown as the title) in the description area.
        description=entry.description,
        names=[entry.name],
        mag=entry.mag,
    )


# Latin genitive constellation names (as used in variable/Bayer designations
# like "VY Andromedae") -> IAU 3-letter abbreviation. PiFinder stores the short
# form ("VY And"), so a name is normalized to this before matching.
CONSTELLATION_GENITIVE_ABBR: dict = {
    "andromedae": "And",
    "antliae": "Ant",
    "apodis": "Aps",
    "aquarii": "Aqr",
    "aquilae": "Aql",
    "arae": "Ara",
    "arietis": "Ari",
    "aurigae": "Aur",
    "bootis": "Boo",
    "caeli": "Cae",
    "camelopardalis": "Cam",
    "cancri": "Cnc",
    "canum venaticorum": "CVn",
    "canis majoris": "CMa",
    "canis minoris": "CMi",
    "capricorni": "Cap",
    "carinae": "Car",
    "cassiopeiae": "Cas",
    "centauri": "Cen",
    "cephei": "Cep",
    "ceti": "Cet",
    "chamaeleontis": "Cha",
    "circini": "Cir",
    "columbae": "Col",
    "comae berenices": "Com",
    "coronae australis": "CrA",
    "coronae borealis": "CrB",
    "corvi": "Crv",
    "crateris": "Crt",
    "crucis": "Cru",
    "cygni": "Cyg",
    "delphini": "Del",
    "doradus": "Dor",
    "draconis": "Dra",
    "equulei": "Equ",
    "eridani": "Eri",
    "fornacis": "For",
    "geminorum": "Gem",
    "gruis": "Gru",
    "herculis": "Her",
    "horologii": "Hor",
    "hydrae": "Hya",
    "hydri": "Hyi",
    "indi": "Ind",
    "lacertae": "Lac",
    "leonis": "Leo",
    "leonis minoris": "LMi",
    "leporis": "Lep",
    "librae": "Lib",
    "lupi": "Lup",
    "lyncis": "Lyn",
    "lyrae": "Lyr",
    "mensae": "Men",
    "microscopii": "Mic",
    "monocerotis": "Mon",
    "muscae": "Mus",
    "normae": "Nor",
    "octantis": "Oct",
    "ophiuchi": "Oph",
    "orionis": "Ori",
    "pavonis": "Pav",
    "pegasi": "Peg",
    "persei": "Per",
    "phoenicis": "Phe",
    "pictoris": "Pic",
    "piscium": "Psc",
    "piscis austrini": "PsA",
    "puppis": "Pup",
    "pyxidis": "Pyx",
    "reticuli": "Ret",
    "sagittae": "Sge",
    "sagittarii": "Sgr",
    "scorpii": "Sco",
    "sculptoris": "Scl",
    "scuti": "Sct",
    "serpentis": "Ser",
    "sextantis": "Sex",
    "tauri": "Tau",
    "telescopii": "Tel",
    "trianguli": "Tri",
    "trianguli australis": "TrA",
    "tucanae": "Tuc",
    "ursae majoris": "UMa",
    "ursae minoris": "UMi",
    "velorum": "Vel",
    "virginis": "Vir",
    "volantis": "Vol",
    "vulpeculae": "Vul",
}


def _normalize_designation(name: str):
    """
    If `name` ends in a Latin genitive constellation ("VY Andromedae"),
    return it with the IAU abbreviation ("VY And"); otherwise None.
    """
    parts = name.strip().split()
    if len(parts) < 2:
        return None
    # Match the longest trailing genitive first ("Canum Venaticorum").
    for take in (2, 1):
        if len(parts) > take:
            genitive = " ".join(parts[-take:]).lower()
            abbr = CONSTELLATION_GENITIVE_ABBR.get(genitive)
            if abbr:
                return " ".join(parts[:-take] + [abbr])
    return None


_DIGITS = re.compile(r"\d+")
# The zeros at the start of a digit run that has more digits after them.
_LEADING_ZEROS = re.compile(r"(?<!\d)0+(?=\d)")


def _name_text(name: str) -> str:
    """
    The text part of _name_key: the normalized name (ui_utils.normalize,
    which ignores case, spaces and hyphens) with each digit run written as
    its number, so "NGC 0497" gives "ngc497".
    """
    text = normalize(name)
    if not text.isascii():
        # int() also reads non-ASCII digits, and str() writes them in ASCII.
        return _DIGITS.sub(lambda m: str(int(m.group())), text)
    if "0" in text:
        return _LEADING_ZEROS.sub("", text)
    return text


def _name_key(name: str) -> tuple:
    """
    The name-index key of ``name``: _name_text and its digit groups as
    numbers.
    The digit groups keep "M 2-9" (2, 9), a Minkowski nebula, apart from
    "M 29" (29). "Sh 2-71" and "Sh2 71" both give (2, 71), and "NGC 0497" and
    "NGC 497" both give (497,), so these still match.
    """
    return (_name_text(name), tuple(int(d) for d in _DIGITS.findall(name)))


class _ArrayNames:
    """
    The names of one ArrayCatalog for name lookup: the hash of each name's
    _name_text and the name's row, sorted by hash. This takes about 12 bytes
    per name. The rows of one hash stay in row order.

    A row is only a candidate: _NameIndex.get compares the full _name_key of
    its names, so a hash collision or other digit groups ("M 29" and
    "M 2-9" have the same text) give no false match.
    """

    def __init__(self, hashes: np.ndarray, rows: np.ndarray):
        self.hashes = hashes
        self.rows = rows

    def candidates(self, text: str) -> np.ndarray:
        """The rows, in row order, that can have a name with this text."""
        h = hash(text)
        start = int(np.searchsorted(self.hashes, h, side="left"))
        end = int(np.searchsorted(self.hashes, h, side="right"))
        return self.rows[start:end]


def _build_name_index(catalog: ArrayCatalog) -> _ArrayNames:
    """Read every name of ``catalog`` and make its _ArrayNames."""
    hashes: List[int] = []
    rows: List[int] = []
    for name, row in catalog.iter_names():
        text = _name_text(name)
        if text:
            hashes.append(hash(text))
            rows.append(row)
    hash_array = np.array(hashes, dtype=np.int64)
    order = np.argsort(hash_array, kind="stable")
    return _ArrayNames(hash_array[order], np.array(rows, dtype=np.int64)[order])


# The _ArrayNames of each ArrayCatalog. The columns of an ArrayCatalog are
# read-only, so its names are read once. A new catalog object (for example
# after the catalogs are built again) gets its own entry, and the entry of a
# catalog that is gone is removed with it.
_array_name_indexes: "weakref.WeakKeyDictionary[ArrayCatalog, _ArrayNames]" = (
    weakref.WeakKeyDictionary()
)


def _array_names(catalog: ArrayCatalog) -> _ArrayNames:
    """The kept _ArrayNames of ``catalog``, made at the first call."""
    names = _array_name_indexes.get(catalog)
    if names is None:
        names = _build_name_index(catalog)
        _array_name_indexes[catalog] = names
    return names


class _NameIndex:
    """
    Name lookup over every catalog, for name-based resolution. Keys are
    _name_key, so spacing/case variants like "NGC 6205" and "NGC6205"
    collapse together. The catalogs are searched in catalog order and the
    first listing with the name wins, so a name resolves to one stable
    object.

    An ArrayCatalog uses its kept _ArrayNames. The names of the other
    catalogs (planets, comets) change at run time, so they are read again
    for each index.
    """

    def __init__(self, catalogs: Catalogs):
        self._parts: List[Tuple[CatalogBase, Union[_ArrayNames, dict]]] = []
        for catalog in catalogs.get_catalogs(only_selected=False):
            if isinstance(catalog, ArrayCatalog):
                self._parts.append((catalog, _array_names(catalog)))
            else:
                objects: dict = {}
                for obj in catalog.get_objects():
                    for name in obj.names:
                        key = _name_key(name)
                        if key[0] and key not in objects:
                            objects[key] = obj
                self._parts.append((catalog, objects))

    def get(self, key: tuple) -> Optional[CompositeObject]:
        """The object with a name of ``key``, or None. For an ArrayCatalog
        only this object is made."""
        for catalog, names in self._parts:
            if isinstance(names, dict):
                obj = names.get(key)
                if obj is not None:
                    return obj
                continue
            assert isinstance(catalog, ArrayCatalog)
            for row in names.candidates(key[0]):
                if any(_name_key(n) == key for n in catalog.columns.names(row)):
                    return catalog.row(int(row))
        return None


# The parsed observing list of each file path, with the file's
# (mtime, size, inode) when it was read. A changed file is parsed again.
_parsed_lists: Dict[str, Tuple[tuple, ObsList]] = {}


def _read_obs_list(filepath: str) -> ObsList:
    """The parsed observing list in ``filepath``, from _parsed_lists when the
    file did not change."""
    try:
        stat = os.stat(filepath)
    except OSError:
        # read_file raises the error for a file that cannot be read.
        return formats_read_file(filepath)
    stamp = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
    cached = _parsed_lists.get(filepath)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    obs_list = formats_read_file(filepath)
    _parsed_lists[filepath] = (stamp, obs_list)
    return obs_list


def resolve_by_name(name: str, name_index):
    """
    Resolve an entry to a catalog object by name (see _name_key: case-,
    space- and hyphen-insensitive, but the digit groups must match), also
    trying a constellation-normalized variant ("VY Andromedae" -> "VY And").
    ``name_index.get(key)`` returns the object or None (see _NameIndex).
    Returns the shared catalog object or None.

    A designation with a bare "A", "B" or "H" prefix ("H 24", "B 33") is not
    matched by name: catalogs use those names for different objects (a double
    star in SAC, a Herschel 400 or Barnard object in PiFinder), and the
    designation parser refuses them for the same reason.
    """
    if not name or is_ambiguous_designation(name):
        return None
    keys = [_name_key(name)]
    designation = _normalize_designation(name)
    if designation:
        keys.append(_name_key(designation))
    for key in keys:
        obj = name_index.get(key)
        if obj is not None:
            return obj
    return None


def read_list(catalogs: Catalogs, name):
    """
    Reads an observing list file in any supported format.
    Resolves entries against catalogs and returns a catalog list.
    """
    filepath = os.path.join(OBSLIST_DIR, name)

    try:
        obs_list = _read_obs_list(filepath)
    except Exception as e:
        logger.critical("Failed to read observing list %s: %s", name, e)
        return {
            "result": "error",
            "objects_parsed": 0,
            "message": str(e),
            "catalog_objects": [],
        }

    list_catalog: list = []
    name_index = None  # built lazily, only if an entry needs name resolution
    errors = 0
    last_error: Exception | None = None
    try:
        for i, entry in enumerate(obs_list.entries):
            try:
                _object = None

                _object = resolve_entry(entry, catalogs)

                # No catalog match: try resolving by object name (handles lists
                # that identify objects only by name, e.g. "VY Andromedae").
                if not _object and entry.name:
                    if name_index is None:
                        name_index = _NameIndex(catalogs)
                    _object = resolve_by_name(entry.name, name_index)

                # Resolved objects are shared catalog instances: record this
                # list's description under the list name rather than clobbering
                # the catalog one.
                if _object and entry.description:
                    _object.list_descriptions[obs_list.name] = entry.description

                # Fall back to coordinate-based object
                if not _object and (entry.ra or entry.dec):
                    _object = _coordinate_object(entry, i)

                if _object:
                    list_catalog.append(_object)
            except Exception as e:
                # One malformed entry (bad coords, a lookup that errors) must not
                # sink the whole list: log it, skip it, keep resolving the rest.
                errors += 1
                last_error = e
                logger.warning(
                    "Skipping observing list entry %d (%r): %s",
                    i,
                    getattr(entry, "name", "?"),
                    e,
                )
    except Exception as e:
        # Safety net for a failure outside the per-entry guard (e.g. the entries
        # iterable itself raises). Mirror the file-read error-dict contract so
        # UIObsList.key_right shows its message instead of crashing the UI. Use
        # len(list_catalog), not len(obs_list.entries): if entries was the thing
        # that raised, touching it again here would re-raise and defeat the net.
        logger.critical("Failed to resolve observing list %s: %s", name, e)
        return {
            "result": "error",
            "objects_parsed": len(list_catalog),
            "message": str(e),
            "catalog_objects": list_catalog,
        }

    # Every entry raised: this is systemic (e.g. the catalog DB is unavailable),
    # not a few bad rows. Report it as an error rather than a silent "0 objects".
    if obs_list.entries and errors == len(obs_list.entries):
        logger.critical(
            "Failed to resolve any entries in observing list %s: %s",
            name,
            last_error,
        )
        return {
            "result": "error",
            "objects_parsed": len(obs_list.entries),
            "message": str(last_error),
            "catalog_objects": list_catalog,
        }

    return {
        "result": "success",
        "objects_parsed": len(obs_list.entries),
        "message": "Complete",
        "catalog_objects": list_catalog,
    }


def get_lists(subdir=""):
    """
    Returns entries (folders and observing list files) under OBSLIST_DIR/subdir.
    Each entry is a dict with 'name', 'type' ('folder' or 'file'),
    and either 'subdir' (for folders) or 'path' (for files).

    When multiple files share the same stem (e.g. Messier.skylist and
    Messier.csv), an extension tag is appended to the display name:
    "Messier [skylist]".
    """
    target = os.path.join(OBSLIST_DIR, subdir)
    if not os.path.isdir(target):
        return []

    folders = []
    files = []
    stem_counts: dict = {}
    for name in sorted(os.listdir(target)):
        if name.startswith("."):
            continue
        full = os.path.join(target, name)
        if os.path.isdir(full):
            folders.append(
                {"name": name, "type": "folder", "subdir": os.path.join(subdir, name)}
            )
        else:
            for ext in SUPPORTED_EXTENSIONS:
                if name.endswith(ext):
                    stem = name[: -len(ext)]
                    tag = ext[1:]  # strip the dot
                    files.append(
                        {
                            "stem": stem,
                            "tag": tag,
                            "type": "file",
                            "path": os.path.join(subdir, name),
                        }
                    )
                    stem_counts[stem] = stem_counts.get(stem, 0) + 1
                    break

    entries = list(folders)
    for f in files:
        display = f["stem"]
        if stem_counts.get(f["stem"], 1) > 1:
            display = f"{f['stem']} [{f['tag']}]"
        entries.append({"name": display, "type": "file", "path": f["path"]})
    return entries
