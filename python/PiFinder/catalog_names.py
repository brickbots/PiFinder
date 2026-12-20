"""
The catalog name table: each catalog code with its catalog display name and
the menu group it is listed in.

This table is the single source for the Objects > By Catalog menu, the
Set Filters > Catalogs menu and the catalog labels on the object details
screen. The names are English msgids. They are extracted for translation here
and translated where they are shown. The designation prefixes are proper names
and are not translated.
"""

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple


# override locally the gettext marker function, i.e. the strings are not translated on load, but extracted. See `del _` below the table.
def _(key: str) -> str:
    return key


@dataclass(frozen=True)
class NamedCatalog:
    """One catalog in the catalog name table."""

    code: str  # catalog code, e.g. "Col"
    name: str  # catalog display name (English msgid), e.g. "Collinder"
    group: Optional[str] = None  # submenu name (msgid); None = top level only
    # The proper name astronomers write before the number ("Collinder 24").
    # Not translated. None: the code is the prefix ("NGC 7000", "H 244").
    designation: Optional[str] = None


DSO = _("DSO...")
STARS = _("Stars...")
SMALL_BODIES = _("Small bodies...")
SATELLITES = _("Satellites...")

# One row per catalog. In a group the rows are in menu order, and the groups
# are in the order of their first row.
CATALOG_NAMES: Tuple[NamedCatalog, ...] = (
    NamedCatalog("PL", _("Planets")),
    NamedCatalog("Abl", _("Abell Pn"), DSO, "Abell"),
    NamedCatalog("Arp", _("Arp Galaxies"), DSO),
    NamedCatalog("B", _("Barnard"), DSO, "Barnard"),
    NamedCatalog("C", _("Caldwell"), DSO),
    NamedCatalog("Col", _("Collinder"), DSO, "Collinder"),
    NamedCatalog("EGC", _("E.G. Globs"), DSO),
    # Har and Lyn sequences are our row numbers, not the catalog's own numbers
    # ("Lynga 3" is a different cluster), so they keep the code.
    NamedCatalog("Har", _("Harris Globs"), DSO),
    NamedCatalog("H", _("Herschel 400"), DSO),
    NamedCatalog("IC", _("IC"), DSO),
    NamedCatalog("Lyn", _("Lynga Opn Cl"), DSO),
    NamedCatalog("M", _("Messier"), DSO),
    NamedCatalog("NGC", _("NGC"), DSO),
    NamedCatalog("PK", _("PK Planetary"), DSO),
    NamedCatalog("Sh2", _("Sharpless"), DSO, "Sharpless"),
    NamedCatalog("Ta2", _("TAAS 200"), DSO),
    NamedCatalog("Str", _("Bright Named"), STARS),
    NamedCatalog("Nam", _("Named Stars"), STARS),
    NamedCatalog("SaM", _("SAC Doubles"), STARS),
    NamedCatalog("SaA", _("SAC Asterisms"), STARS),
    NamedCatalog("SaR", _("SAC Red Stars"), STARS),
    NamedCatalog("RDS", _("RASC Doubles"), STARS),
    NamedCatalog("WDS", _("WDS Doubles"), STARS),
    NamedCatalog("TLK", _("TLK 90 Variables"), STARS),
    NamedCatalog("CM", _("Comets"), SMALL_BODIES),
    NamedCatalog("MP", _("Asteroids"), SMALL_BODIES),
    NamedCatalog("SA", _("Satellites"), SATELLITES),
)

# Remove local definition and reactivate the global gettext function (that translates)
del _

# The catalogs at the top level of the catalog menus, before the groups.
TOP_LEVEL: Tuple[str, ...] = ("M", "NGC", "PL")

CATALOGS_BY_CODE: Dict[str, NamedCatalog] = {c.code: c for c in CATALOG_NAMES}


def designation_prefix(catalog_code: str) -> str:
    """The prefix of a listing's label: the catalog's proper name, or the code."""
    catalog = CATALOGS_BY_CODE.get(catalog_code)
    if catalog is None or catalog.designation is None:
        return catalog_code
    return catalog.designation


def catalog_menu_items(
    leaf: Dict[str, Any], submenu: Dict[str, Any]
) -> List[Dict[str, Any]]:
    """
    Menu items for all catalogs: the TOP_LEVEL catalogs, then one submenu per
    group. ``leaf`` holds the extra keys of a catalog item, ``submenu`` the
    extra keys of a group item ("DSO..."). Names stay msgids: UITextMenu
    translates them when it draws them.
    """

    def item(catalog: NamedCatalog) -> Dict[str, Any]:
        return {"name": catalog.name, **leaf, "value": catalog.code}

    items = [item(CATALOGS_BY_CODE[code]) for code in TOP_LEVEL]
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for catalog in CATALOG_NAMES:
        if catalog.group is None:
            continue
        if catalog.group not in groups:
            groups[catalog.group] = []
            items.append(
                {"name": catalog.group, **submenu, "items": groups[catalog.group]}
            )
        groups[catalog.group].append(item(catalog))
    return items
