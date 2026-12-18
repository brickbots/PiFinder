"""
Common observing list format library.

Reads and writes astronomical observing lists in multiple formats:
- SkySafari (.skylist)
- CSV (.csv)
- Plain Text (.txt)
- Stellarium (.sol)
- Autostar Tour (.txt)
- Argo Navis (.txt)
- NexTour (.hct)
- EQMOD Tour (.lst)
- AstroPlanner (.apd), read only
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional, cast

from skyfield.constants import T0 as J2000

from PiFinder.calc_utils import (
    dec_to_dms_exact,
    dms_to_dec,
    epoch_to_epoch,
    ra_to_deg,
    ra_to_hms_exact,
)
from PiFinder.composite_object import MagnitudeObject, SizeObject
from PiFinder.designations import designation, parse_designation


# ── Data model ──────────────────────────────────────────────────────────


@dataclass
class ObsListEntry:
    """Common interchange format for a single observing list object."""

    name: str
    ra: float  # RA in degrees (0-360), J2000
    dec: float  # Dec in degrees (-90 to +90), J2000
    obj_type: str = ""
    mag: MagnitudeObject = field(default_factory=lambda: MagnitudeObject([]))
    # The PiFinder listing (catalog code and sequence) the entry names, or ""
    # and 0. Readers fill it through _parse_catalog_name, so it is always a
    # PiFinder catalog code and never a source spelling such as "Cr".
    catalog_code: str = ""
    sequence: int = 0
    description: str = ""
    size: SizeObject = field(default_factory=lambda: SizeObject([]))
    catalog_names: list[str] = field(default_factory=list)
    # Coordinate epoch of ra/dec. PiFinder is always J2000 (the reader precesses
    # non-J2000 inputs to J2000); a library caller may construct other epochs and
    # the writer will stamp them.
    epoch: str = "J2000"


@dataclass
class ObsList:
    """An observing list with a name and list of entries."""

    name: str
    entries: list[ObsListEntry] = field(default_factory=list)
    # File-level default coordinate epoch; individual entries may override it.
    epoch: str = "J2000"


# ── Supported extensions ────────────────────────────────────────────────

SUPPORTED_EXTENSIONS = (
    ".skylist",
    ".csv",
    ".sol",
    ".hct",
    ".lst",
    ".txt",
    ".mtf",
    ".pifinder",
    ".apd",
)


# ── Coordinate helpers ──────────────────────────────────────────────────
# HMS/DMS conversion lives in calc_utils; only the string parsing and
# formatting specific to list formats is defined here.


def format_ra_string(ra: float) -> str:
    h, m, s = ra_to_hms_exact(ra)
    return f"{h}h {m}m {s:.1f}s"


def format_dec_string(dec: float) -> str:
    sign, d, m, s = dec_to_dms_exact(dec)
    return f"{sign}{d}\u00b0 {m}' {round(s)}\""


def _parse_ra_string(s: str) -> float:
    """Parse RA from 'Xh Xm X.Xs' or 'XhXmX.Xs' format to degrees."""
    match = re.match(r"(\d+)h\s*(\d+)m\s*([\d.]+)s", s.strip())
    if match:
        return ra_to_deg(
            int(match.group(1)), int(match.group(2)), float(match.group(3))
        )
    return 0.0


def _parse_dec_string(s: str) -> float:
    """Parse Dec from '+/-X deg X' X"' format to degrees."""
    match = re.match(r"([+-]?)(\d+)[°]\s*(\d+)['']\s*(\d+)", s.strip())
    if match:
        sign = match.group(1) or "+"
        return dms_to_dec(
            sign, int(match.group(2)), int(match.group(3)), float(match.group(4))
        )
    return 0.0


_TOUR_MARKERS = {"end of tour", "end of list", "end tour"}


def _is_tour_marker(name: str) -> bool:
    return name.strip().lower() in _TOUR_MARKERS


def _parse_hms_colon(s: str) -> float:
    """Parse RA from 'HH:MM:SS' to degrees."""
    parts = s.strip().split(":")
    if len(parts) == 3:
        return ra_to_deg(int(parts[0]), int(parts[1]), float(parts[2]))
    return 0.0


def _parse_dms_colon(s: str) -> float:
    """Parse Dec from '(+/-)DD:MM:SS' to degrees."""
    s = s.strip()
    sign = "+"
    if s.startswith("-"):
        sign = "-"
        s = s[1:]
    elif s.startswith("+"):
        s = s[1:]
    parts = s.split(":")
    if len(parts) == 3:
        return dms_to_dec(sign, int(parts[0]), int(parts[1]), float(parts[2]))
    return 0.0


def _parse_ra_flexible(s: str, assume_hours: bool = False) -> float:
    """Parse a CSV RA cell as decimal degrees, 'HH:MM:SS', or 'Xh Xm Xs'.

    A bare decimal is degrees by default; pass assume_hours=True (signalled by an
    hours-named header such as ra_h) to read it as hours. The colon and
    sexagesimal forms are already hours, so the hint only affects a bare decimal.
    """
    s = s.strip()
    if not s:
        return 0.0
    try:
        value = float(s)
        return value * 15.0 if assume_hours else value
    except ValueError:
        pass
    if ":" in s:
        return _parse_hms_colon(s)
    return _parse_ra_string(s)


def _parse_dec_flexible(s: str) -> float:
    """Parse a CSV Dec cell as decimal degrees, '+/-DD:MM:SS', or sexagesimal DMS."""
    s = s.strip()
    if not s:
        return 0.0
    try:
        return float(s)  # decimal degrees (-90 to +90)
    except ValueError:
        pass
    if ":" in s:
        return _parse_dms_colon(s)
    return _parse_dec_string(s)


def _parse_catalog_name(name: str) -> tuple[str, int]:
    """The PiFinder listing a designation names, as (catalog code, sequence).

    "NGC 224", "NGC224", "Sh 2-155" and "Collinder 399" all parse. Returns
    ("", 0) for a name that names no PiFinder listing: a common name, a
    compound designation such as "M 2-9", or a bare double-star prefix such
    as "H 24". It asks parse_designation, the parser the catalog import uses,
    so an observing list and the import read a designation the same way.
    """
    parsed = parse_designation(name)
    return parsed if parsed else ("", 0)


def _parse_catalog_fields(code: str, sequence: int, name: str) -> tuple[str, int]:
    """The listing named by a separate catalog and number field, else by name.

    A CSV "CatalogCode" column or a NexTour category is the source's own
    spelling ("Messier", "Cr"), so it goes through the same parser as a name.
    """
    if code and sequence:
        parsed = _parse_catalog_name(f"{code} {sequence}")
        if parsed[0]:
            return parsed
    return _parse_catalog_name(name)


# ── Type mapping tables ─────────────────────────────────────────────────

ARGO_TYPE_MAP: dict[str, str] = {
    "Gx": "GALAXY",
    "OC": "OPEN",
    "Gb": "GLOBULAR",
    "PN": "PLANETARY",
    "Nb": "NEBULA",
    "DN": "DARK",
    "*": "STAR",
    "D*": "DOUBLE",
    "***": "TRIPLE",
    "C+N": "NEBULA",
    "Kt": "NEBULA",
    "Ast": "ASTERISM",
    "Pla": "STAR",
    "CM": "COMET",
    "AS": "ASTEROID",
    "Sat": "USER",
    "?": "USER",
}
ARGO_TYPE_MAP_INV: dict[str, str] = {}
for _k, _v in ARGO_TYPE_MAP.items():
    if _v not in ARGO_TYPE_MAP_INV:
        ARGO_TYPE_MAP_INV[_v] = _k

CELESTRON_TYPE_MAP: dict[str, str] = {
    "Gx": "Galaxy",
    "OC": "Open Cluster",
    "Gb": "Globular Cluster",
    "PN": "Planetary Nebula",
    "Nb": "Nebula",
    "DN": "Nebula",
    "*": "Star",
    "D*": "Double Star",
    "***": "Triple Star",
    "C+N": "Nebula",
    "Kt": "Nebula",
    "Ast": "Asterism",
    "Pla": "Star",
    "CM": "Star",
    "AS": "Star",
    "Sat": "Star",
    "?": "Star",
}
CELESTRON_TYPE_MAP_INV: dict[str, str] = {}
for _k, _v in CELESTRON_TYPE_MAP.items():
    if _v not in CELESTRON_TYPE_MAP_INV:
        CELESTRON_TYPE_MAP_INV[_v] = _k


def _skylist_object_id(obj_type: str) -> str:
    if obj_type in ("*", "D*", "***"):
        return "2,-1,-1"
    if obj_type in ("Pla", "AS"):
        return "1,-1,-1"
    return "4,-1,-1"


# ── SkySafari (.skylist) ────────────────────────────────────────────────


def write_skylist(obs_list: ObsList) -> str:
    lines = ["SkySafariObservingListVersion=3.0"]
    for i, entry in enumerate(obs_list.entries):
        # Write a designation the reader parses back to the same listing:
        # "Herschel 24", not "H 24", which the parser reads as a double star.
        catalog_num = (
            designation(entry.catalog_code, entry.sequence)
            if entry.catalog_code and entry.sequence
            else None
        ) or entry.name
        lines.extend(
            [
                "SkyObject=BeginObject",
                f"  ObjectID={_skylist_object_id(entry.obj_type)}",
                f"  CatalogNumber={catalog_num}",
                f"  DefaultIndex={i}",
            ]
        )
        if entry.ra or entry.dec:
            lines.append(f"  EndObjectRA={entry.ra / 15.0}")
            lines.append(f"  EndObjectDec={entry.dec}")
        if entry.description:
            lines.append(f"  Comment={entry.description}")
        lines.append("EndObject=SkyObject")
    return "\n".join(lines) + "\n"


def read_skylist(text: str) -> ObsList:
    entries: list[ObsListEntry] = []
    catalog_numbers: list[str] = []
    comment = ""
    end_ra: Optional[float] = None
    end_dec: Optional[float] = None
    in_object = False

    for line in text.splitlines():
        line = line.strip()
        if line == "SkyObject=BeginObject":
            catalog_numbers = []
            comment = ""
            end_ra = None
            end_dec = None
            in_object = True
        elif line == "EndObject=SkyObject" and in_object:
            name = (
                catalog_numbers[0].strip()
                if catalog_numbers
                else f"OBJ {len(entries) + 1}"
            )
            catalog_code, sequence = _parse_catalog_name(name)
            ra = end_ra * 15.0 if end_ra is not None else 0.0
            dec = end_dec if end_dec is not None else 0.0
            entries.append(
                ObsListEntry(
                    name=name,
                    ra=ra,
                    dec=dec,
                    catalog_code=catalog_code,
                    sequence=sequence,
                    description=comment,
                    catalog_names=list(catalog_numbers),
                )
            )
            in_object = False
        elif line.startswith("CatalogNumber=") and in_object:
            catalog_numbers.append(line.split("=", 1)[1])
        elif line.startswith("Comment=") and in_object:
            comment = line.split("=", 1)[1].strip()
        elif line.startswith("EndObjectRA=") and in_object:
            try:
                end_ra = float(line.split("=", 1)[1])
            except ValueError:
                pass
        elif line.startswith("EndObjectDec=") and in_object:
            try:
                end_dec = float(line.split("=", 1)[1])
            except ValueError:
                pass

    return ObsList(name="", entries=entries)


# ── CSV (.csv) ──────────────────────────────────────────────────────────

_CSV_HEADER = "Name,RA,Dec,Magnitude,Type,CatalogCode,Sequence"

# CSV from other tools varies in header case, separators, and naming. Map a
# normalized form (lowercased, alphanumerics only) onto the canonical columns.
_CSV_HEADER_ALIASES = {
    "name": "Name",
    "ra": "RA",
    "radeg": "RA",
    "raj2000": "RA",
    "rah": "RA",
    "rahr": "RA",
    "rahrs": "RA",
    "rahours": "RA",
    "dec": "Dec",
    "de": "Dec",
    "decl": "Dec",
    "decdeg": "Dec",
    "decj2000": "Dec",
    "magnitude": "Magnitude",
    "mag": "Magnitude",
    "vmag": "Magnitude",
    "type": "Type",
    "objtype": "Type",
    "catalogcode": "CatalogCode",
    "catalog": "CatalogCode",
    "sequence": "Sequence",
    "seq": "Sequence",
}

# Normalized RA headers that declare the column is in hours (e.g. ra_h, ra_hours)
# rather than the default degrees. Only affects a bare-decimal RA value.
_CSV_RA_HOURS_HEADERS = {"rah", "rahr", "rahrs", "rahours"}


def _csv_header_key(header: str) -> str:
    return re.sub(r"[^a-z0-9]", "", header.strip().lower())


def _normalize_csv_header(header: str) -> str:
    """Map a raw CSV header onto a canonical column name, or '' if unknown."""
    return _CSV_HEADER_ALIASES.get(_csv_header_key(header), "")


def write_csv(obs_list: ObsList) -> str:
    """Serialize an ObsList to CSV. CSV is an import format, not a save format;
    this writer exists only to drive the read/write round-trip test."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        ["Name", "RA", "Dec", "Magnitude", "Type", "CatalogCode", "Sequence"]
    )
    for entry in obs_list.entries:
        mag_str = (
            f"{entry.mag.filter_mag:.1f}"
            if entry.mag.filter_mag != MagnitudeObject.UNKNOWN_MAG
            else ""
        )
        writer.writerow(
            [
                entry.name,
                format_ra_string(entry.ra),
                format_dec_string(entry.dec),
                mag_str,
                entry.obj_type,
                entry.catalog_code,
                entry.sequence,
            ]
        )
    return buf.getvalue()


def read_csv(text: str) -> ObsList:
    entries: list[ObsListEntry] = []
    reader = csv.DictReader(io.StringIO(text))
    for row in reader:
        fields: dict[str, str] = {}
        ra_in_hours = False
        for raw_key, value in row.items():
            if raw_key is None or value is None:
                continue
            key = _csv_header_key(raw_key)
            canonical = _CSV_HEADER_ALIASES.get(key, "")
            if canonical:
                fields[canonical] = value.strip()
                if canonical == "RA" and key in _CSV_RA_HOURS_HEADERS:
                    ra_in_hours = True

        name = fields.get("Name", "")
        ra_str = fields.get("RA", "")
        dec_str = fields.get("Dec", "")
        mag_str = fields.get("Magnitude", "")
        obj_type = fields.get("Type", "")
        catalog_code = fields.get("CatalogCode", "")
        seq_str = fields.get("Sequence", "0")

        ra = _parse_ra_flexible(ra_str, assume_hours=ra_in_hours)
        dec = _parse_dec_flexible(dec_str)
        mag: Optional[float] = None
        if mag_str:
            try:
                mag = float(mag_str)
            except ValueError:
                pass
        try:
            sequence = int(seq_str)
        except ValueError:
            sequence = 0
        catalog_code, sequence = _parse_catalog_fields(catalog_code, sequence, name)

        entries.append(
            ObsListEntry(
                name=name,
                ra=ra,
                dec=dec,
                obj_type=obj_type,
                mag=MagnitudeObject([mag] if mag is not None else []),
                catalog_code=catalog_code,
                sequence=sequence,
            )
        )
    return ObsList(name="", entries=entries)


# ── Plain Text (.txt) ──────────────────────────────────────────────────


def write_text(obs_list: ObsList) -> str:
    return "\n".join(entry.name for entry in obs_list.entries) + "\n"


def read_text(text: str) -> ObsList:
    entries: list[ObsListEntry] = []
    for line in text.splitlines():
        name = line.strip()
        if not name:
            continue
        catalog_code, sequence = _parse_catalog_name(name)
        entries.append(
            ObsListEntry(
                name=name,
                ra=0.0,
                dec=0.0,
                catalog_code=catalog_code,
                sequence=sequence,
            )
        )
    return ObsList(name="", entries=entries)


# ── Stellarium (.sol) ──────────────────────────────────────────────────

# Stellarium's 2.0 export writes object types as English display names
# (NebulaMgr type strings), keyed here lowercased -> PiFinder type code.
# Unknown types map to "?" so they still pass the default Type filter.
STELLARIUM_TYPE_MAP: dict[str, str] = {
    "galaxy": "Gx",
    "active galaxy": "Gx",
    "radio galaxy": "Gx",
    "interacting galaxy": "Gx",
    "galaxy pair": "Gx",
    "galaxy triplet": "Gx",
    "group of galaxies": "Gx",
    "quasar": "Gx",
    "blazar": "Gx",
    "bll object": "Gx",
    "open star cluster": "OC",
    "open cluster": "OC",
    "star cluster": "OC",
    "stellar association": "OC",
    "globular star cluster": "Gb",
    "globular cluster": "Gb",
    "nebula": "Nb",
    "emission nebula": "Nb",
    "reflection nebula": "Nb",
    "bipolar nebula": "Nb",
    "protoplanetary nebula": "Nb",
    "hii region": "Nb",
    "emission object": "Nb",
    "interstellar matter": "Nb",
    "supernova remnant": "Nb",
    "supernova candidate": "Nb",
    "supernova remnant candidate": "Nb",
    "molecular cloud": "Nb",
    "planetary nebula": "PN",
    "possible planetary nebula": "PN",
    "dark nebula": "DN",
    "cluster associated with nebulosity": "C+N",
    "star": "*",
    "symbiotic star": "*",
    "emission-line star": "*",
    "double star": "D*",
    "asterism": "Ast",
    "planet": "Pla",
    "moon": "Pla",
    "minor planet": "AS",
    "asteroid": "AS",
    "dwarf planet": "Pla",
    "comet": "CM",
    "region of the sky": "?",
}


def _map_stellarium_type(type_str: str) -> str:
    """Map a Stellarium type string to a PiFinder type code.

    Already-valid codes pass through (v1.0 files written by PiFinder store
    codes); anything else unrecognized becomes '?' rather than leaking a raw
    display string that no Type filter would ever select.
    """
    if not type_str:
        return ""
    if type_str in ARGO_TYPE_MAP:  # ARGO_TYPE_MAP keys the PiFinder code set
        return type_str
    return STELLARIUM_TYPE_MAP.get(type_str.strip().lower(), "?")


def write_stellarium(obs_list: ObsList) -> str:
    data = {
        "version": "1.0",
        "shortName": obs_list.name,
        "description": "Exported from PiFinder",
        "objects": [
            {
                "designation": entry.name,
                "objtype": entry.obj_type,
                "ra": format_ra_string(entry.ra),
                "dec": format_dec_string(entry.dec),
                "magnitude": f"{entry.mag.filter_mag:.2f}"
                if entry.mag.filter_mag != MagnitudeObject.UNKNOWN_MAG
                else "",
            }
            for entry in obs_list.entries
        ],
    }
    return json.dumps(data, indent=2)


def read_stellarium(text: str) -> ObsList:
    data = json.loads(text)
    name = data.get("shortName", "")
    objects = data.get("objects", [])
    # Version 2.0 (Stellarium's current export) nests objects one level down:
    # observingLists -> {olud} -> {name, objects}. Import the default list,
    # falling back to the first one.
    observing_lists = data.get("observingLists")
    if isinstance(observing_lists, dict) and observing_lists:
        olud = data.get("defaultListOlud", "")
        obs_list_data = observing_lists.get(olud, next(iter(observing_lists.values())))
        name = obs_list_data.get("name", "") or name
        objects = obs_list_data.get("objects", [])
    entries: list[ObsListEntry] = []
    for obj in objects:
        designation = obj.get("designation", "")
        # v1.0 wrote 'objtype'; v2.0 writes 'type'.
        obj_type = _map_stellarium_type(obj.get("objtype", "") or obj.get("type", ""))
        ra = _parse_ra_string(obj.get("ra", ""))
        dec = _parse_dec_string(obj.get("dec", ""))
        mag: Optional[float] = None
        mag_str = obj.get("magnitude", "")
        if mag_str:
            try:
                mag = float(mag_str)
            except ValueError:
                pass
        catalog_code, sequence = _parse_catalog_name(designation)
        entries.append(
            ObsListEntry(
                name=designation,
                ra=ra,
                dec=dec,
                obj_type=obj_type,
                mag=MagnitudeObject([mag] if mag is not None else []),
                catalog_code=catalog_code,
                sequence=sequence,
            )
        )
    return ObsList(name=name, entries=entries)


# ── Autostar Tour (.txt) ───────────────────────────────────────────────


def write_autostar(obs_list: ObsList) -> str:
    title = obs_list.name[:15]
    lines = ["/ PiFinder export", f'TITLE "{title}"']
    for entry in obs_list.entries:
        h, m, s = ra_to_hms_exact(entry.ra)
        ra_str = f"{h:02d}:{m:02d}:{round(s):02d}"
        sign, d, dm, ds = dec_to_dms_exact(entry.dec)
        sign_char = "-" if sign == "-" else ""
        dec_str = f"{sign_char}{d:02d}d{dm:02d}m{round(ds):02d}s"
        obj_title = entry.name[:16]
        mag_str = (
            f" mag {entry.mag.filter_mag:.1f}"
            if entry.mag.filter_mag != MagnitudeObject.UNKNOWN_MAG
            else ""
        )
        lines.append(
            f'USER {ra_str} {dec_str} "{obj_title}" "{entry.obj_type}{mag_str}"'
        )
    return "\n".join(lines) + "\n"


def read_autostar(text: str) -> ObsList:
    entries: list[ObsListEntry] = []
    name = ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("TITLE "):
            match = re.match(r'TITLE\s+"([^"]*)"', line)
            if match:
                name = match.group(1)
            continue
        if not line.startswith("USER "):
            continue
        # USER HH:MM:SS ±DDdMMmSSs "name" "type mag"
        match = re.match(
            r'USER\s+(\d{2}:\d{2}:\d{2})\s+([+-]?\d{1,2}d\d{2}m\d{2}s)\s+"([^"]*)"\s+"([^"]*)"',
            line,
        )
        if not match:
            continue
        ra = _parse_hms_colon(match.group(1))
        dec_str = match.group(2)
        dec_match = re.match(r"([+-]?)(\d+)d(\d+)m(\d+)s", dec_str)
        dec = 0.0
        if dec_match:
            dec_sign = "-" if dec_match.group(1) == "-" else "+"
            dec = dms_to_dec(
                dec_sign,
                int(dec_match.group(2)),
                int(dec_match.group(3)),
                float(dec_match.group(4)),
            )
        obj_name = match.group(3)
        type_mag = match.group(4)
        obj_type = ""
        mag: Optional[float] = None
        mag_match = re.match(r"(\S+)\s+mag\s+([\d.]+)", type_mag)
        if mag_match:
            obj_type = mag_match.group(1)
            try:
                mag = float(mag_match.group(2))
            except ValueError:
                pass
        else:
            obj_type = type_mag.strip()

        catalog_code, sequence = _parse_catalog_name(obj_name)
        entries.append(
            ObsListEntry(
                name=obj_name,
                ra=ra,
                dec=dec,
                obj_type=obj_type,
                mag=MagnitudeObject([mag] if mag is not None else []),
                catalog_code=catalog_code,
                sequence=sequence,
            )
        )
    return ObsList(name=name, entries=entries)


# ── Argo Navis (.txt) ──────────────────────────────────────────────────


def write_argo(obs_list: ObsList) -> str:
    lines: list[str] = []
    for entry in obs_list.entries:
        h, m, s = ra_to_hms_exact(entry.ra)
        ra_str = f"{h:02d}:{m:02d}:{round(s):02d}"
        sign, d, dm, ds = dec_to_dms_exact(entry.dec)
        dec_str = f"{sign}{d:02d}:{dm:02d}:{round(ds):02d}"
        atype = ARGO_TYPE_MAP.get(entry.obj_type, "USER")
        mag_str = (
            f"{entry.mag.filter_mag:.1f}"
            if entry.mag.filter_mag != MagnitudeObject.UNKNOWN_MAG
            else "ANY"
        )
        lines.append(f"{entry.name}|{ra_str}|{dec_str}|{atype}|{mag_str}|")
    return "\r\n".join(lines) + "\r\n"


def read_argo(text: str) -> ObsList:
    entries: list[ObsListEntry] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("|")
        if len(parts) < 5:
            continue
        obj_name = parts[0].strip()
        ra = _parse_hms_colon(parts[1])
        dec = _parse_dms_colon(parts[2])
        obj_type = ARGO_TYPE_MAP_INV.get(parts[3].strip(), "")
        mag: Optional[float] = None
        mag_str = parts[4].strip()
        if mag_str and mag_str != "ANY":
            try:
                mag = float(mag_str)
            except ValueError:
                pass
        catalog_code, sequence = _parse_catalog_name(obj_name)
        entries.append(
            ObsListEntry(
                name=obj_name,
                ra=ra,
                dec=dec,
                obj_type=obj_type,
                mag=MagnitudeObject([mag] if mag is not None else []),
                catalog_code=catalog_code,
                sequence=sequence,
            )
        )
    return ObsList(name="", entries=entries)


# ── NexTour (.hct) ─────────────────────────────────────────────────────


def write_nextour(obs_list: ObsList) -> str:
    lines: list[str] = []
    for entry in obs_list.entries:
        ra_hours = entry.ra / 15.0
        ra_h = int(ra_hours)
        ra_m = (ra_hours - ra_h) * 60
        dec_sign = "+" if entry.dec >= 0 else "-"
        dec_abs = abs(entry.dec)
        dec_d = int(dec_abs)
        dec_m = (dec_abs - dec_d) * 60
        category = entry.catalog_code or "User"
        obj_num = str(entry.sequence) if entry.sequence else ""
        ctype = CELESTRON_TYPE_MAP.get(entry.obj_type, "Star")
        mag_str = (
            f"{entry.mag.filter_mag:.1f}"
            if entry.mag.filter_mag != MagnitudeObject.UNKNOWN_MAG
            else ""
        )
        lines.append(
            f"{category}#{obj_num}#{entry.name}#{ctype}#{mag_str}#"
            f"#{ra_h}#{ra_m:.1f}#{dec_sign}#{dec_d}#{dec_m:.1f}#"
        )
    return "\r\n".join(lines) + "\r\n"


def _detect_nextour_variant(text: str) -> str:
    """Detect which NexTour variant: 'coord_first' or 'catalog_first'."""
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        # coord-first variant starts with HH:MM:SS
        if re.match(r"\d{2}:\d{2}:\d{2}", line):
            return "coord_first"
        return "catalog_first"
    return "catalog_first"


def _read_nextour_coord_first(text: str) -> ObsList:
    """Parse coord-first NexTour: RA#±Dec#Name#..."""
    entries: list[ObsListEntry] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split("#")
        if len(parts) < 3:
            continue
        ra_str = parts[0].strip()
        dec_str = parts[1].strip()
        obj_name = parts[2].strip()
        if not obj_name or not re.match(r"\d{2}:\d{2}:", ra_str):
            continue
        ra = _parse_hms_colon(ra_str)
        dec = _parse_dms_colon(dec_str)
        if _is_tour_marker(obj_name):
            continue
        catalog_code, sequence = _parse_catalog_name(obj_name)
        entries.append(
            ObsListEntry(
                name=obj_name,
                ra=ra,
                dec=dec,
                catalog_code=catalog_code,
                sequence=sequence,
            )
        )
    return ObsList(name="", entries=entries)


def _read_nextour_catalog_first(text: str) -> ObsList:
    """Parse web-export NexTour: category#objNum#name#type#mag##raH#raM#sign#decD#decM#"""
    entries: list[ObsListEntry] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("#")
        if len(parts) < 12:
            continue
        category = parts[0].strip()
        obj_num_str = parts[1].strip()
        obj_name = parts[2].strip()
        ctype = parts[3].strip()
        mag_str = parts[4].strip()
        # parts[5] is empty (double hash)
        ra_h_str = parts[6].strip()
        ra_m_str = parts[7].strip()
        dec_sign = parts[8].strip()
        dec_d_str = parts[9].strip()
        dec_m_str = parts[10].strip()

        try:
            ra_h = int(ra_h_str)
            ra_m = float(ra_m_str)
            ra = (ra_h + ra_m / 60.0) * 15.0
        except ValueError:
            ra = 0.0
        try:
            dec_d = int(dec_d_str)
            dec_m = float(dec_m_str)
            dec = dec_d + dec_m / 60.0
            if dec_sign == "-":
                dec = -dec
        except ValueError:
            dec = 0.0

        obj_type = CELESTRON_TYPE_MAP_INV.get(ctype, "")
        mag: Optional[float] = None
        if mag_str:
            try:
                mag = float(mag_str)
            except ValueError:
                pass
        try:
            obj_num = int(obj_num_str)
        except ValueError:
            obj_num = 0

        catalog_code, obj_num = _parse_catalog_fields(
            category if category != "User" else "", obj_num, obj_name
        )
        entries.append(
            ObsListEntry(
                name=obj_name,
                ra=ra,
                dec=dec,
                obj_type=obj_type,
                mag=MagnitudeObject([mag] if mag is not None else []),
                catalog_code=catalog_code,
                sequence=obj_num,
            )
        )
    return ObsList(name="", entries=entries)


def read_nextour(text: str) -> ObsList:
    variant = _detect_nextour_variant(text)
    if variant == "coord_first":
        return _read_nextour_coord_first(text)
    return _read_nextour_catalog_first(text)


# ── EQMOD Tour (.lst) ──────────────────────────────────────────────────


def write_eqmod(obs_list: ObsList) -> str:
    lines = ["!J2000", f"# {obs_list.name} - exported from PiFinder"]
    for entry in obs_list.entries:
        ra_hours = entry.ra / 15.0
        lines.append(f"{ra_hours:.4f}; {entry.dec:.4f}; {entry.name}")
    return "\n".join(lines) + "\n"


def read_eqmod(text: str) -> ObsList:
    entries: list[ObsListEntry] = []
    name = ""
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("!"):
            continue
        if line.startswith("#"):
            if not name:
                name = line.lstrip("# ").split(" - ")[0].strip()
            continue
        parts = line.split(";")
        if len(parts) < 3:
            continue
        try:
            ra_hours = float(parts[0].strip())
            ra = ra_hours * 15.0
        except ValueError:
            continue
        try:
            dec = float(parts[1].strip())
        except ValueError:
            continue
        obj_name = parts[2].strip()
        if _is_tour_marker(obj_name):
            continue
        catalog_code, sequence = _parse_catalog_name(obj_name)
        entries.append(
            ObsListEntry(
                name=obj_name,
                ra=ra,
                dec=dec,
                catalog_code=catalog_code,
                sequence=sequence,
            )
        )
    return ObsList(name=name, entries=entries)


# ── PiFinder (.pifinder) ───────────────────────────────────────────────


def write_pifinder(obs_list: ObsList) -> str:
    file_epoch = obs_list.epoch or "J2000"
    objects = []
    for entry in obs_list.entries:
        if entry.catalog_code and entry.sequence:
            obj: dict = {
                "catalog_code": entry.catalog_code,
                "sequence": entry.sequence,
            }
        else:
            obj = {
                "name": entry.name,
                "obj_type": entry.obj_type or "?",
                "ra": entry.ra,
                "dec": entry.dec,
            }
            # A per-entry epoch is written only when it overrides the file
            # default; the file-level epoch (below) keeps every file self-describing.
            entry_epoch = entry.epoch or "J2000"
            if entry_epoch != file_epoch:
                obj["epoch"] = entry_epoch
            if entry.mag.filter_mag != MagnitudeObject.UNKNOWN_MAG:
                obj["mag"] = {
                    "mags": entry.mag.mags,
                    "filter_mag": entry.mag.filter_mag,
                }
            if entry.size.extents:
                extents: dict = {"shape": entry.size.extents}
                geometry = entry.size.geometry
                # The reader requires 'geometry' for nested (RA/Dec) shapes;
                # infer it from the shape's nesting when it isn't already set.
                first = entry.size.extents[0]
                if not geometry and isinstance(first, (list, tuple)):
                    geometry = (
                        "segments"
                        if (first and isinstance(first[0], (list, tuple)))
                        else "polyline"
                    )
                if geometry:
                    extents["geometry"] = geometry
                if entry.size.position_angle:
                    extents["position_angle"] = entry.size.position_angle
                obj["extents"] = extents
        if entry.description:
            obj["notes"] = entry.description
        objects.append(obj)
    data = {
        "version": 1,
        "name": obs_list.name,
        "epoch": file_epoch,
        "objects": objects,
    }
    return json.dumps(data, indent=2)


_EPOCH_JD = {
    "J2000": J2000,
}


def _epoch_to_jd(epoch_str: str) -> float:
    """Convert epoch string like 'J2000' or 'J2016.0' to Julian Date."""
    if epoch_str in _EPOCH_JD:
        return _EPOCH_JD[epoch_str]
    if epoch_str.startswith("J"):
        year = float(epoch_str[1:])
        return J2000 + (year - 2000.0) * 365.25
    raise ValueError(f"Unsupported epoch: {epoch_str}")


def _precess_to_j2000(ra_deg: float, dec_deg: float, from_jd: float) -> tuple:
    """Precess (ra_deg, dec_deg) from given epoch to J2000."""
    if from_jd == J2000:
        return ra_deg, dec_deg
    ra_h_from = ra_deg / 15.0
    ra_h, dec = epoch_to_epoch(from_jd, J2000, ra_h_from, dec_deg)
    return ra_h._degrees, dec.degrees


class PiFinderFormatError(ValueError):
    """Raised when a .pifinder file fails validation."""


def _validate_pifinder(data: dict) -> None:
    """Validate top-level .pifinder structure."""
    if not isinstance(data, dict):
        raise PiFinderFormatError("Root must be a JSON object")
    for key in ("version", "name", "objects"):
        if key not in data:
            raise PiFinderFormatError(f"Missing required field: {key}")
    if data["version"] != 1:
        raise PiFinderFormatError(f"Unsupported version: {data['version']}")
    if "epoch" in data and not isinstance(data["epoch"], str):
        raise PiFinderFormatError("'epoch' must be a string")
    if not isinstance(data["objects"], list):
        raise PiFinderFormatError("'objects' must be an array")


def _validate_pifinder_object(obj: dict, index: int) -> None:
    """Validate a single object entry."""
    prefix = f"objects[{index}]"
    if not isinstance(obj, dict):
        raise PiFinderFormatError(f"{prefix}: must be a JSON object")
    if "catalog_code" in obj:
        if "sequence" not in obj:
            raise PiFinderFormatError(f"{prefix}: catalog entry missing 'sequence'")
    else:
        for key in ("name", "obj_type", "ra", "dec"):
            if key not in obj:
                raise PiFinderFormatError(f"{prefix}: custom entry missing '{key}'")
        extents = obj.get("extents")
        if extents is not None:
            if not isinstance(extents, dict):
                raise PiFinderFormatError(f"{prefix}: 'extents' must be an object")
            if "shape" not in extents:
                raise PiFinderFormatError(f"{prefix}: extents missing 'shape'")
            shape = extents["shape"]
            if isinstance(shape, list) and shape and isinstance(shape[0], list):
                if "geometry" not in extents:
                    raise PiFinderFormatError(
                        f"{prefix}: nested shape requires 'geometry' "
                        f"('polyline' or 'segments')"
                    )


def _precess_size_to_j2000(size: SizeObject, from_jd: float) -> SizeObject:
    """Precess all RA/Dec coordinates in a SizeObject to J2000."""
    if from_jd == J2000:
        return size
    if size.is_segments:
        # Segments-mode extents: list of [[ra,dec],[ra,dec]] segments.
        new_segments = []
        for seg in cast("list[list[list[float]]]", size.extents):
            new_seg = []
            for pt in seg:
                ra, dec = _precess_to_j2000(pt[0], pt[1], from_jd)
                new_seg.append([ra, dec])
            new_segments.append(new_seg)
        return SizeObject(
            cast("list[list[float]]", new_segments),
            size.position_angle,
            geometry=size.geometry,
        )
    if size.is_vertices:
        new_vertices = []
        for pt in cast("list[list[float]]", size.extents):
            ra, dec = _precess_to_j2000(pt[0], pt[1], from_jd)
            new_vertices.append([ra, dec])
        return SizeObject(new_vertices, size.position_angle, geometry=size.geometry)
    return size


def read_pifinder(text: str) -> ObsList:
    data = json.loads(text)
    _validate_pifinder(data)
    name = data["name"]
    file_epoch = data.get("epoch", "J2000")
    entries: list[ObsListEntry] = []
    for i, obj in enumerate(data["objects"]):
        _validate_pifinder_object(obj, i)
        notes = obj.get("notes", "")
        if "catalog_code" in obj:
            entries.append(
                ObsListEntry(
                    name=f"{obj['catalog_code']} {obj['sequence']}",
                    ra=0.0,
                    dec=0.0,
                    catalog_code=obj["catalog_code"],
                    sequence=obj["sequence"],
                    description=notes,
                )
            )
        else:
            epoch_str = obj.get("epoch", file_epoch)
            from_jd = _epoch_to_jd(epoch_str)

            raw_mag = obj.get("mag")
            if isinstance(raw_mag, dict):
                mag_obj = MagnitudeObject(raw_mag.get("mags", []))
            elif raw_mag is not None:
                mag_obj = MagnitudeObject([float(raw_mag)])
            else:
                mag_obj = MagnitudeObject([])

            ra, dec = _precess_to_j2000(float(obj["ra"]), float(obj["dec"]), from_jd)

            extents_data = obj.get("extents")
            if extents_data:
                shape = extents_data["shape"]
                pa = extents_data.get("position_angle", 0.0)
                geometry = extents_data.get("geometry", "")
                size = _precess_size_to_j2000(
                    SizeObject(shape, pa, geometry=geometry), from_jd
                )
            else:
                size = SizeObject([])
            entries.append(
                ObsListEntry(
                    name=obj["name"],
                    ra=ra,
                    dec=dec,
                    obj_type=obj["obj_type"],
                    mag=mag_obj,
                    description=notes,
                    size=size,
                )
            )
    return ObsList(name=name, entries=entries)


# ── AstroPlanner (.apd) ────────────────────────────────────────────────
# An AstroPlanner plan file is an SQLite 3 database. Its Objects table has one
# row per entry: ID is the designation ("NGC7662", "CGCS5791", "M31"), Name is
# one name, a name and a nickname (NGC404 - "Mirach's Ghost") or a list of
# aliases ("M45, Pleiades"), RA is in hours and Dec in degrees (J2000), and
# SortOrder is the list order.

_SQLITE_HEADER = b"SQLite format 3\x00"

# AstroPlanner stores 999 (and sometimes 99) for an unknown magnitude.
_APD_NO_MAG = 99.0

# AstroPlanner type strings, lowercased -> PiFinder type code. Other strings
# map to "?".
ASTROPLANNER_TYPE_MAP: dict[str, str] = {
    "galaxy": "Gx",
    "galgrp": "Gx",
    "galclus": "Gx",
    "quasar": "Gx",
    "open": "OC",
    "star cloud": "OC",
    "open+d neb": "C+N",
    "globular": "Gb",
    "p neb": "PN",
    "neb": "Nb",
    "e neb": "Nb",
    "r neb": "Nb",
    "hii": "Nb",
    "snr": "Nb",
    "ppd": "Nb",
    "neb+dkneb+molcld": "Nb",
    "dkneb": "DN",
    "dk neb": "DN",
    "d neb": "DN",
    "star": "*",
    "var star": "*",
    "carbon": "*",
    "dbl": "D*",
    "carbon, dbl": "D*",
    "triple": "***",
    "mult": "***",
    "asterism": "Ast",
}

# An RTF font, color, style or info table: removed with its contents.
_RTF_TABLE_RE = re.compile(
    r"\{\\(?:fonttbl|colortbl|stylesheet|info)(?:[^{}]|\{[^{}]*\})*\}"
)
# The RTF tokens kept as text (a hex or Unicode character, a line break or an
# escaped brace) and the ones removed (other control words and group braces).
_RTF_TOKEN_RE = re.compile(
    r"\\'([0-9a-fA-F]{2})|\\u(-?\d+) ?|\\(par|line)\b ?|\\([\\{}])"
    r"|\\[a-zA-Z]+-?\d* ?|[{}]"
)


def _rtf_to_text(rtf: str) -> str:
    """The plain text of an RTF note, as AstroPlanner stores a formatted note."""

    def token(match: re.Match) -> str:
        hex_char, unicode_char, line_break, escaped = match.groups()
        if hex_char:
            return bytes([int(hex_char, 16)]).decode("cp1252", "replace")
        if unicode_char:
            return chr(int(unicode_char) % 0x10000)
        if line_break:
            return "\n"
        return escaped or ""

    return _RTF_TOKEN_RE.sub(token, _RTF_TABLE_RE.sub("", rtf))


def _decode_apd_text(raw: bytes) -> str:
    """A text cell as UTF-8, or as Windows-1252 when it is not valid UTF-8."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", "replace")


def _apd_names(cell: str) -> list[str]:
    """The names in a Name cell, split at commas, parentheses, " & " and " - "."""
    names: list[str] = []
    for part in re.split(r"[,()]|\s&\s|\s-\s", cell):
        part = part.strip().strip('"').strip()
        if part and part not in names:
            names.append(part)
    return names


def _apd_float(value: object) -> Optional[float]:
    """A numeric cell as a float, or None for NULL or a non-numeric value."""
    return float(value) if isinstance(value, (int, float)) else None


def _apd_notes(cell: str) -> str:
    text = _rtf_to_text(cell) if cell.startswith("{\\rtf") else cell
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def read_astroplanner(path: str) -> ObsList:
    """Read an AstroPlanner plan file. The file is opened read-only."""
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            conn.text_factory = _decode_apd_text
            rows = conn.execute(
                "SELECT ID, Name, RA, Dec, Magnitude, Type, Notes FROM Objects"
                " ORDER BY SortOrder, Number"
            ).fetchall()
    except sqlite3.Error as e:
        raise ValueError(f"Not an AstroPlanner file: {e}") from e

    entries: list[ObsListEntry] = []
    for id_cell, name_cell, ra_hours, dec, mag, obj_type, notes in rows:
        designation_cell = (id_cell or "").strip()
        name_cell = name_cell or ""
        names = _apd_names(name_cell)
        catalog_names = [designation_cell] if designation_cell else []
        catalog_names += [n for n in names if n not in catalog_names]
        catalog_code, sequence = next(
            (parsed for parsed in map(_parse_catalog_name, catalog_names) if parsed[0]),
            ("", 0),
        )
        # The name is the first name in the Name cell. A Name cell with commas
        # is an alias list or an author list, and then the name is the ID.
        name = names[0] if names and "," not in name_cell else designation_cell
        ra_hours, dec, mag = _apd_float(ra_hours), _apd_float(dec), _apd_float(mag)
        # RA and Dec of 0.0 mean "no coordinates", as in the other readers.
        if (
            ra_hours is None
            or dec is None
            or not (0.0 <= ra_hours < 24.0 and -90.0 <= dec <= 90.0)
        ):
            ra_hours, dec = 0.0, 0.0
        entries.append(
            ObsListEntry(
                name=name,
                ra=ra_hours * 15.0,
                dec=dec,
                obj_type=ASTROPLANNER_TYPE_MAP.get(obj_type.lower(), "?")
                if obj_type
                else "",
                mag=MagnitudeObject(
                    [mag] if mag is not None and abs(mag) < _APD_NO_MAG else []
                ),
                catalog_code=catalog_code,
                sequence=sequence,
                description=_apd_notes(notes or ""),
                catalog_names=catalog_names,
            )
        )
    return ObsList(name="", entries=entries)


# ── Format detection ───────────────────────────────────────────────────

_FORMAT_BY_EXT: dict[str, str] = {
    ".skylist": "skylist",
    ".sol": "stellarium",
    ".hct": "nextour",
    ".lst": "eqmod",
    ".csv": "csv",
    ".mtf": "autostar",
    ".pifinder": "pifinder",
}

_READERS: dict[str, Callable[[str], ObsList]] = {
    "skylist": read_skylist,
    "csv": read_csv,
    "text": read_text,
    "stellarium": read_stellarium,
    "autostar": read_autostar,
    "argo": read_argo,
    "nextour": read_nextour,
    "eqmod": read_eqmod,
    "pifinder": read_pifinder,
}

_WRITERS: dict[str, Callable[[ObsList], str]] = {
    "skylist": write_skylist,
    "csv": write_csv,
    "text": write_text,
    "stellarium": write_stellarium,
    "autostar": write_autostar,
    "argo": write_argo,
    "nextour": write_nextour,
    "eqmod": write_eqmod,
    "pifinder": write_pifinder,
}


def detect_format(text: str, filename: str = "") -> str:
    """Auto-detect observing list format by extension or content sniffing."""
    if filename:
        _, ext = os.path.splitext(filename.lower())
        fmt = _FORMAT_BY_EXT.get(ext)
        if fmt:
            return fmt

    stripped = text.lstrip()
    if "SkySafariObservingListVersion" in text:
        return "skylist"
    if stripped.startswith("{"):
        try:
            data = json.loads(text)
            # .pifinder writes an integer version; Stellarium writes a string
            # ("1.0"/"2.0"), so the type disambiguates the two JSON formats.
            if isinstance(data.get("version"), int) and "objects" in data:
                return "pifinder"
        except (json.JSONDecodeError, ValueError, AttributeError):
            pass
        return "stellarium"
    if stripped.startswith("!J2000"):
        return "eqmod"
    # Check for pipe-delimited lines (Argo Navis)
    for line in text.splitlines()[:10]:
        line = line.strip()
        if line and not line.startswith("#") and line.count("|") >= 4:
            return "argo"
    # Check for USER lines (Autostar)
    for line in text.splitlines()[:20]:
        if line.strip().startswith("USER "):
            return "autostar"
    # Check for a CSV header row: a Name column plus RA and/or Dec, any case.
    first_line = stripped.splitlines()[0] if stripped else ""
    if "," in first_line:
        headers = {_normalize_csv_header(h) for h in first_line.split(",")}
        if "Name" in headers and ("RA" in headers or "Dec" in headers):
            return "csv"

    return "text"


def read_file(path: str) -> ObsList:
    """Read an observing list file, auto-detecting the format.

    An AstroPlanner file is an SQLite database, not text: it is recognized by
    its .apd extension or by the SQLite header, before the text formats.
    """
    with open(path, "rb") as f:
        is_sqlite = f.read(len(_SQLITE_HEADER)) == _SQLITE_HEADER
    if is_sqlite or path.lower().endswith(".apd"):
        obs_list = read_astroplanner(path)
    else:
        with open(path, "r") as f:
            text = f.read()
        fmt = detect_format(text, os.path.basename(path))
        reader = _READERS.get(fmt, read_text)
        obs_list = reader(text)
    if not obs_list.name:
        obs_list.name = os.path.splitext(os.path.basename(path))[0]
    return obs_list


def write_file(obs_list: ObsList, path: str, fmt: str) -> None:
    """Write an observing list to a file in the specified format."""
    writer = _WRITERS.get(fmt)
    if not writer:
        raise ValueError(f"Unknown format: {fmt}")
    content = writer(obs_list)
    with open(path, "w") as f:
        f.write(content)
