import json
import pytest
import threading
from PiFinder.db import objects_db
from PiFinder.catalogs import CatalogBackgroundLoader, Names


@pytest.mark.unit
def test_object_counts():
    """
    This tests the count in each catalog along with total count
    and will need to be updated with each catalog update
    """
    db = objects_db.ObjectsDatabase()

    catalog_counts = {
        "NGC": 7840,
        "WDS": 131303,
        "IC": 5386,
        "M": 110,  # 106 from names.dat + 4 added by post-processing (M24, M40, M45, M102)
        "C": 109,
        "Col": 471,
        "Ta2": 200,
        "H": 400,
        "SaA": 114,
        "SaM": 2157,  # 5 rows SAC marks as rejected pairs ("rej.") are skipped
        "SaR": 333,
        "Str": 78,
        "EGC": 102,
        "RDS": 110,
        "B": 343,
        "Sh2": 313,
        "Abl": 79,
        "Arp": 337,  # should be 338, arp-1 is missing from the original sqlite source database !
        "TLK": 93,
        "Har": 147,
        "Lyn": 1151,
        "Nam": 578,
    }

    # catalog count
    num_catalogs = len(list(db.get_catalogs()))
    assert num_catalogs == 22
    actual_catalogs = [row["catalog_code"] for row in db.get_catalogs()]
    expected_catalogs = list(catalog_counts.keys())
    missing_catalogs = set(expected_catalogs) - set(actual_catalogs)
    extra_catalogs = set(actual_catalogs) - set(expected_catalogs)
    assert (
        not missing_catalogs and not extra_catalogs
    ), f"Catalog mismatch. Missing catalogs: {sorted(missing_catalogs)}. Extra catalogs: {sorted(extra_catalogs)}"

    # Catalog Counts
    for catalog_code, count in catalog_counts.items():
        assert len(list(db.get_catalog_objects_by_catalog_code(catalog_code))) == count


@pytest.mark.unit
def test_missing_catalog_data():
    db = objects_db.ObjectsDatabase()
    # missing data

    dec_zero_objects = []
    for obj in db.get_objects():
        assert obj["ra"] != 0
        assert obj["ra"] is not None
        assert obj["dec"] is not None
        assert obj["const"] != ""
        if obj["dec"] == 0:
            dec_zero_objects.append(obj)

    # Exactly one object with dec=0 is expected: Lyn 239 (Dolidze 23 / C0640+000)
    # which genuinely sits on the celestial equator in Monoceros
    assert len(dec_zero_objects) == 1, (
        f"Expected exactly 1 object with dec=0 (Lyn 239 / Dolidze 23), "
        f"got {len(dec_zero_objects)}: {[o['id'] for o in dec_zero_objects]}"
    )


def coords_are_close(coord1, coord2, tolerance=0.02):
    """
    Helper function to compare coordinates with floating point tolerance.

    Args:
        coord1: First coordinate value
        coord2: Second coordinate value
        tolerance: Acceptable difference (default 0.01 degrees)

    Returns:
        bool: True if coordinates are within tolerance
    """
    return abs(coord1 - coord2) <= tolerance


def check_messier_objects():
    """
    Validate specific Messier objects have correct coordinates and data.
    """
    db = objects_db.ObjectsDatabase()

    # Test M45 - Pleiades (should have been added by post-processing)
    m45_catalog_obj = db.get_catalog_object_by_sequence("M", 45)
    assert m45_catalog_obj is not None, "M45 should exist in catalog_objects table"

    m45_obj = db.get_object_by_id(m45_catalog_obj["object_id"])
    assert m45_obj is not None, "M45 object should exist in objects table"

    # Validate M45 coordinates (Pleiades)
    # Expected: RA=56.85°, Dec=+24.117°
    assert coords_are_close(
        m45_obj["ra"], 56.85
    ), f"M45 RA should be ~56.85°, got {m45_obj['ra']}"
    assert coords_are_close(
        m45_obj["dec"], 24.117
    ), f"M45 Dec should be ~24.117°, got {m45_obj['dec']}"

    # Validate M45 object type and constellation
    assert (
        m45_obj["obj_type"] == "OC"
    ), f"M45 should be type 'OC' (open cluster), got '{m45_obj['obj_type']}'"
    assert (
        m45_obj["const"] == "Tau"
    ), f"M45 should be in Taurus (Tau), got '{m45_obj['const']}'"

    # Test M40 - Winnecke 4 (should have been added by post-processing)
    m40_catalog_obj = db.get_catalog_object_by_sequence("M", 40)
    assert m40_catalog_obj is not None, "M40 should exist in catalog_objects table"

    m40_obj = db.get_object_by_id(m40_catalog_obj["object_id"])
    assert m40_obj is not None, "M40 object should exist in objects table"

    # Validate M40 coordinates (Winnecke 4)
    # Expected: RA=185.552°, Dec=+58.083°
    assert coords_are_close(
        m40_obj["ra"], 185.552
    ), f"M40 RA should be ~185.552°, got {m40_obj['ra']}"
    assert coords_are_close(
        m40_obj["dec"], 58.083
    ), f"M40 Dec should be ~58.083°, got {m40_obj['dec']}"

    # Validate M40 object type and constellation
    assert (
        m40_obj["obj_type"] == "D*"
    ), f"M40 should be type 'D*' (double star), got '{m40_obj['obj_type']}'"
    assert (
        m40_obj["const"] == "UMa"
    ), f"M40 should be in Ursa Major (UMa), got '{m40_obj['const']}'"


def check_ngc_objects():
    """
    Validate specific NGC objects have correct coordinates and object types.
    Tests 5 well-known NGC objects with known coordinates and classifications.
    """
    db = objects_db.ObjectsDatabase()

    # Test well-known NGC objects with their expected data
    test_objects = [
        {
            "ngc": 104,
            "name": "47 Tucanae",
            "ra": 6.023,  # RA = 00h 24m 05.2s
            "dec": -72.081,  # Dec = -72° 04' 51"
            "obj_type": "Gb",  # Globular cluster
            "const": "Tuc",  # Tucana
        },
        {
            # Regression: Steinicke TYPE "I" (concentration class) + GCL
            # cross-ID must map to Gb, not Irregular galaxy. See
            # preprocess_steinicke_type() in steinicke_loader.py.
            "ngc": 7006,
            "name": "NGC 7006 (GCL 119)",
            "ra": 315.373,  # RA = 21h 01m 29.5s
            "dec": 16.188,  # Dec = +16° 11' 17"
            "obj_type": "Gb",  # Globular cluster
            "const": "Del",  # Delphinus
        },
        {
            # Regression: same as NGC 7006; M 75 was also mis-typed as Gx.
            "ngc": 6864,
            "name": "M 75 (GCL 116)",
            "ra": 301.520,  # RA = 20h 06m 04.8s
            "dec": -21.921,  # Dec = -21° 55' 17"
            "obj_type": "Gb",  # Globular cluster
            "const": "Sgr",  # Sagittarius
        },
        {
            "ngc": 224,
            "name": "Andromeda Galaxy",
            "ra": 10.685,  # RA = 00h 42m 44.3s
            "dec": 41.269,  # Dec = +41° 16' 09"
            "obj_type": "Gx",  # Galaxy
            "const": "And",  # Andromeda
        },
        {
            "ngc": 1976,
            "name": "Orion Nebula",
            "ra": 83.822,  # RA = 05h 35m 17.3s
            "dec": -5.391,  # Dec = -05° 23' 27"
            "obj_type": "Nb",  # Nebula
            "const": "Ori",  # Orion
        },
        {
            "ngc": 2168,
            "name": "M35",
            "ra": 92.275,  # RA = 06h 09m 06s
            "dec": 24.350,  # Dec = +24° 21' 00"
            "obj_type": "OC",  # Open cluster
            "const": "Gem",  # Gemini
        },
        {
            "ngc": 7009,
            "name": "Saturn Nebula",
            "ra": 316.0417,  # RA = 21h 04m 10.8s
            "dec": -11.3631,  # Dec = -11° 22' 18"
            "obj_type": "PN",  # Planetary nebula
            "const": "Aqr",  # Aquarius
        },
    ]

    for test_obj in test_objects:
        ngc_num = test_obj["ngc"]
        name = test_obj["name"]

        # Get object from database
        catalog_obj = db.get_catalog_object_by_sequence("NGC", ngc_num)
        assert (
            catalog_obj is not None
        ), f"NGC {ngc_num} ({name}) should exist in catalog"

        obj = db.get_object_by_id(catalog_obj["object_id"])
        assert obj is not None, f"NGC {ngc_num} ({name}) object should exist"

        # Check coordinates (allow 0.1 degree tolerance for coordinate precision)
        assert coords_are_close(
            obj["ra"], test_obj["ra"], tolerance=0.1
        ), f"NGC {ngc_num} ({name}) RA should be ~{test_obj['ra']}°, got {obj['ra']}°"

        assert coords_are_close(
            obj["dec"], test_obj["dec"], tolerance=0.1
        ), f"NGC {ngc_num} ({name}) Dec should be ~{test_obj['dec']}°, got {obj['dec']}°"

        # Check object type
        assert (
            obj["obj_type"] == test_obj["obj_type"]
        ), f"NGC {ngc_num} ({name}) should be type '{test_obj['obj_type']}', got '{obj['obj_type']}'"

        # Check constellation (if provided)
        if test_obj["const"]:
            assert (
                obj["const"] == test_obj["const"]
            ), f"NGC {ngc_num} ({name}) should be in {test_obj['const']}, got '{obj['const']}'"

        print(
            f"✓ NGC {ngc_num} ({name}): RA={obj['ra']:.3f}°, Dec={obj['dec']:.3f}°, Type={obj['obj_type']}, Const={obj['const']}"
        )


def check_ic_objects():
    """
    Validate specific IC objects have correct coordinates and object types.
    Tests 5 well-known IC objects with known coordinates and classifications.
    """
    db = objects_db.ObjectsDatabase()

    # Test 5 well-known IC objects with their expected data
    test_objects = [
        {
            "ic": 434,
            "name": "Horsehead Nebula",
            "ra": 85.253,  # RA = 05h 41m 01s
            "dec": -2.457,  # Dec = -02° 27' 25"
            "obj_type": "Nb",  #  Emission Nebula
            "const": "Ori",  # Orion
        },
        {
            "ic": 1396,
            "name": "Elephant's Trunk Nebula",
            "ra": 324.725,  # RA = 21h 36m 33s
            "dec": 57.486,  # Dec = +57° 30' 00"
            "obj_type": "Nb",  # Emission nebula
            "const": "Cep",  # Cepheus
        },
        {
            "ic": 405,
            "name": "Flaming Star Nebula",
            "ra": 79.07,  # RA = 05h 16m 17s (hand corrected on simbad image)
            "dec": 34.383,  # Dec = +34° 34' 12.2"
            "obj_type": "Nb",  # Emission/reflection nebula
            "const": "Aur",  # Auriga
        },
        {
            "ic": 1805,
            "name": "Heart Nebula",
            "ra": 38.200,  # RA = 02h 32m 48s
            "dec": 61.450,  # Dec = +61° 27' 00"
            # Cluster with nebula: Trumpler class "n" (#676)
            "obj_type": "C+N",
            "const": "Cas",  # Cassiopeia
        },
        {
            "ic": 10,
            "name": "Galaxy in Sculptor",
            "ra": 5.072,  # RA = 00h 20m 37s
            "dec": 59.303,  # Dec = -33° 45' 04"
            "obj_type": "Gx",  # Galaxy
            "const": "Cas",  # Cassiopeia
        },
    ]

    for test_obj in test_objects:
        ic_num = test_obj["ic"]
        name = test_obj["name"]

        # Get object from database
        catalog_obj = db.get_catalog_object_by_sequence("IC", ic_num)
        assert catalog_obj is not None, f"IC {ic_num} ({name}) should exist in catalog"

        obj = db.get_object_by_id(catalog_obj["object_id"])
        assert obj is not None, f"IC {ic_num} ({name}) object should exist"

        # Check coordinates (allow 0.1 degree tolerance for coordinate precision)
        assert coords_are_close(
            obj["ra"], test_obj["ra"], tolerance=0.1
        ), f"IC {ic_num} ({name}) RA should be ~{test_obj['ra']}°, got {obj['ra']}°"

        assert coords_are_close(
            obj["dec"], test_obj["dec"], tolerance=0.1
        ), f"IC {ic_num} ({name}) Dec should be ~{test_obj['dec']}°, got {obj['dec']}°"

        # Check object type
        assert (
            obj["obj_type"] == test_obj["obj_type"]
        ), f"IC {ic_num} ({name}) should be type '{test_obj['obj_type']}', got '{obj['obj_type']}'"

        # Check constellation (if provided)
        if test_obj["const"]:
            assert (
                obj["const"] == test_obj["const"]
            ), f"IC {ic_num} ({name}) should be in {test_obj['const']}, got '{obj['const']}'"

        print(
            f"✓ IC {ic_num} ({name}): RA={obj['ra']:.3f}°, Dec={obj['dec']:.3f}°, Type={obj['obj_type']}, Const={obj['const']}"
        )


@pytest.mark.unit
def test_catalog_data_validation():
    """
    Test that critical catalog objects have correct coordinates and data.
    This validates the post-processing has correctly added missing objects
    and that coordinates match expected astronomical values.
    """
    check_messier_objects()
    check_ngc_objects()
    check_ic_objects()


# The catalog-audit fixes (#670) as the committed database holds them.


def listing_object(db, catalog_code, sequence):
    """The sky object a catalog listing belongs to."""
    listing = db.get_catalog_object_by_sequence(catalog_code, sequence)
    assert listing is not None, f"{catalog_code} {sequence} should exist"
    return db.get_object_by_id(listing["object_id"])


def object_listings(db, object_id):
    """The sky object's listings, as designators."""
    return {
        f"{row['catalog_code']} {row['sequence']}"
        for row in db.get_catalog_objects_by_object_id(object_id)
    }


def object_names(db, object_id):
    """The sky object's names in import order, repeats dropped, as the device loads them."""
    db.cursor.execute(
        "SELECT common_name FROM names WHERE object_id = ? ORDER BY rowid;",
        (object_id,),
    )
    return list(dict.fromkeys(row["common_name"] for row in db.cursor.fetchall()))


def objects_named(db, name):
    db.cursor.execute(
        "SELECT DISTINCT object_id FROM names WHERE common_name = ?;", (name,)
    )
    return [row["object_id"] for row in db.cursor.fetchall()]


@pytest.fixture(scope="module")
def hipparcos():
    from PiFinder.catalog_imports.star_identity import load_hipparcos

    return load_hipparcos()


def hip_position(hipparcos, hip):
    i = hipparcos.index_of(hip)
    return hipparcos.ra[i], hipparcos.dec[i]


@pytest.mark.unit
def test_messier_preferred_names():
    db = objects_db.ObjectsDatabase()
    m82 = object_names(db, listing_object(db, "M", 82)["id"])
    assert m82[0] == "Cigar Galaxy"
    assert not any(name.lower() == "bode's nebulae" for name in m82)
    m57 = object_names(db, listing_object(db, "M", 57)["id"])
    assert m57[0] == "Ring Nebula"


@pytest.mark.unit
def test_not_found_description():
    db = objects_db.ObjectsDatabase()
    listing = db.get_catalog_object_by_sequence("NGC", 56)
    assert listing["description"].startswith(
        "Not found: nothing at Dreyer's position (Steinicke).\n"
    )
    assert db.get_object_by_id(listing["object_id"])["obj_type"] == "?"


@pytest.mark.unit
def test_mizar_is_one_double_star():
    db = objects_db.ObjectsDatabase()
    assert len(objects_named(db, "Mizar")) == 1
    mizar = listing_object(db, "Nam", 65378)
    assert mizar["obj_type"] == "D*"
    assert object_listings(db, mizar["id"]) == {
        "Str 56",
        "SaM 2054",
        "WDS 70779",
        "Nam 65378",
    }
    assert object_names(db, mizar["id"])[0] == "Mizar"
    # A double star is filtered by its brightest magnitude.
    mag = json.loads(mizar["mag"])
    assert mag["mags"] == [2.23, 4.0]
    assert mag["filter_mag"] == 2.23


@pytest.mark.unit
def test_vega_takes_hipparcos_values(hipparcos):
    db = objects_db.ObjectsDatabase()
    vega = listing_object(db, "Nam", 91262)
    assert object_listings(db, vega["id"]) >= {"Str 77", "SaM 1241", "WDS 94640"}
    # Its WDS pairs are optical, and every WDS pair is a double star.
    assert vega["obj_type"] == "D*"
    assert json.loads(vega["mag"])["filter_mag"] == 0.03
    ra, dec = hip_position(hipparcos, 91262)
    assert vega["ra"] == pytest.approx(ra, abs=1e-9)
    assert vega["dec"] == pytest.approx(dec, abs=1e-9)


@pytest.mark.unit
@pytest.mark.parametrize(
    "listing, listings, obj_type",
    [
        # Atria's only pair, WFC 179 (11.45 at 92"), is flagged optical (U).
        ("Nam 82273", {"WDS 85313", "Nam 82273"}, "D*"),
        # Suhail's only pair, SEE 109, is 12.6 mag fainter (2.21/14.8).
        ("Nam 44816", {"WDS 50823", "Nam 44816"}, "D*"),
        # Arcturus's only pair, HDS 2003, is flagged dubious (X).
        ("Nam 69673", {"Str 28", "WDS 74543", "Nam 69673"}, "*"),
    ],
)
def test_every_wds_pair_but_a_dubious_one_is_a_double_star(listing, listings, obj_type):
    db = objects_db.ObjectsDatabase()
    code, sequence = listing.split()
    star = listing_object(db, code, int(sequence))
    assert object_listings(db, star["id"]) == listings
    assert star["obj_type"] == obj_type


@pytest.mark.unit
def test_wds_listings_by_type():
    db = objects_db.ObjectsDatabase()
    counts = dict(
        db.conn.execute(
            "SELECT o.obj_type, COUNT(*) FROM catalog_objects c"
            " JOIN objects o ON o.id = c.object_id"
            " WHERE c.catalog_code = 'WDS' GROUP BY o.obj_type"
        ).fetchall()
    )
    assert counts == {"D*": 120706, "*": 10597}


@pytest.mark.unit
def test_sam_1019_is_hip_44804(hipparcos):
    # SAC's position for STF 1316 is 14' off; the WDS designation identifies it.
    db = objects_db.ObjectsDatabase()
    star = listing_object(db, "SaM", 1019)
    assert object_listings(db, star["id"]) == {"SaM 1019", "WDS 50812"}
    ra, dec = hip_position(hipparcos, 44804)
    assert star["ra"] == pytest.approx(ra, abs=1e-9)
    assert star["dec"] == pytest.approx(dec, abs=1e-9)


@pytest.mark.unit
@pytest.mark.parametrize(
    "listing, joined",
    [
        (("IC", 2145), "NGC 2086"),  # Corwin: IC 2145 = NGC 2086
        (("NGC", 771), "Nam 9598"),  # Corwin: NGC 771 = 50 Cas (Gang)
        (("WDS", 99456), "Nam 94645"),  # Gumala, by a hip correction
    ],
)
def test_identifications_join_one_sky_object(listing, joined):
    db = objects_db.ObjectsDatabase()
    sky_object = listing_object(db, *listing)
    assert object_listings(db, sky_object["id"]) == {
        f"{listing[0]} {listing[1]}",
        joined,
    }


@pytest.mark.unit
def test_iau_names_keep_their_diacritics():
    db = objects_db.ObjectsDatabase()
    star = listing_object(db, "Nam", 88567)
    assert object_names(db, star["id"])[0] == "Dhanuśarāgra"
    assert objects_named(db, "Gumala") == [listing_object(db, "Nam", 94645)["id"]]


@pytest.mark.unit
def test_collinder_399_has_three_separate_names():
    # collinder2.txt's comma list is three names. collinder.txt's "4-5 Vul.",
    # the Flamsteed numbers of the Coathanger's stars, is not a name.
    db = objects_db.ObjectsDatabase()
    coathanger = listing_object(db, "Col", 399)
    assert object_listings(db, coathanger["id"]) == {"Col 399", "Ta2 173", "Lyn 847"}
    names = object_names(db, coathanger["id"])
    assert names[:4] == [
        "Col 399",
        "Al Sufi's Cluster",
        "Brocchi's Cluster",
        "Coathanger",
    ]
    assert "4-5 Vul." not in names
    assert not any("," in name for name in names)


@pytest.mark.unit
@pytest.mark.parametrize(
    "sequence, listings",
    [
        # collinder.txt: "581 (M103)", "2632 (M44)", "IC4725 (M25)",
        # "Mel 15 (IC1805)", and "6374 (6383)" beside Col 335's "6383".
        (14, {"NGC 581", "M 103", "Col 14", "Lyn 44"}),
        (189, {"NGC 2632", "M 44", "Col 189", "Lyn 449"}),
        (382, {"IC 4725", "M 25", "Col 382", "Lyn 803"}),
        (26, {"IC 1805", "Col 26", "Sh2 190", "Lyn 77"}),
        (334, {"NGC 6383", "NGC 6374", "Col 334", "Col 335", "Lyn 730"}),
        # "(incorrectly) 3247": Collinder 220 is not NGC 3247.
        (220, {"Col 220"}),
        # "2384a" is a part of NGC 2384, not NGC 2384.
        (142, {"Col 142"}),
    ],
)
def test_collinder_joins_the_object_it_names(sequence, listings):
    db = objects_db.ObjectsDatabase()
    sky_object = listing_object(db, "Col", sequence)
    assert object_listings(db, sky_object["id"]) == listings


@pytest.mark.unit
def test_collinder_joins_keep_the_first_loaders_values():
    db = objects_db.ObjectsDatabase()
    # The Messier name stays first on M 44, and Collinder's names follow.
    m44 = object_names(db, listing_object(db, "Col", 189)["id"])
    assert m44[:2] == ["Beehive Cluster", "Praesepe"]
    assert "2632 (M44)" not in m44
    # IC 1805 keeps its type (#676) with Collinder 26 = Melotte 15 on it.
    ic1805 = listing_object(db, "Col", 26)
    assert ic1805["obj_type"] == "C+N"
    assert "Melotte 15" in object_names(db, ic1805["id"])
    assert object_names(db, listing_object(db, "Col", 220)["id"]) == ["Col 220"]
    assert object_names(db, listing_object(db, "Col", 142)["id"]) == [
        "Col 142",
        "NGC 2384a",
    ]


@pytest.mark.unit
def test_collinder_names_hold_no_raw_column_text():
    # No placeholder, parenthesised note, comma list or bare number.
    db = objects_db.ObjectsDatabase()
    db.cursor.execute("SELECT DISTINCT common_name FROM names WHERE origin = 'Col';")
    names = [row["common_name"] for row in db.cursor.fetchall()]
    assert len(names) == 939
    raw = [
        name
        for name in names
        if name == "nl" or "(" in name or "," in name or name.isdigit()
    ]
    assert raw == []


# The catalog fixes of #762.


@pytest.mark.unit
def test_ngc_1265_is_ugc_2651_and_not_ic_312():
    db = objects_db.ObjectsDatabase()
    ngc1265 = listing_object(db, "NGC", 1265)
    assert object_listings(db, ngc1265["id"]) == {"NGC 1265"}
    assert object_names(db, ngc1265["id"]) == ["NGC 1265"]
    # NED's UGC 2651, 03 18 15.66 +41 51 27.9, with RC3's V.
    assert ngc1265["ra"] == pytest.approx(49.5653, abs=0.0005)
    assert ngc1265["dec"] == pytest.approx(41.8577, abs=0.0005)
    assert ngc1265["const"] == "Per"
    assert json.loads(ngc1265["mag"])["filter_mag"] == 12.1
    assert json.loads(ngc1265["size"])["e"] == [114.0, 96.0]
    description = db.get_catalog_object_by_sequence("NGC", 1265)["description"]
    assert "UGC 2651" in description
    assert "D(z)" not in description  # Steinicke's distance is IC 312's

    # IC 312 keeps Steinicke's values.
    ic312 = listing_object(db, "IC", 312)
    assert object_listings(db, ic312["id"]) == {"IC 312"}
    assert object_names(db, ic312["id"]) == ["IC 312"]
    assert ic312["ra"] == pytest.approx(49.535, abs=0.0005)
    assert ic312["dec"] == pytest.approx(41.7544, abs=0.0005)
    assert json.loads(ic312["mag"])["filter_mag"] == 13.4
    assert json.loads(ic312["size"])["e"] == [60.0, 30.0]


@pytest.mark.unit
def test_ngc_2175_is_a_cluster_with_nebulosity():
    db = objects_db.ObjectsDatabase()
    ngc2175 = listing_object(db, "NGC", 2175)
    assert ngc2175["obj_type"] == "C+N"
    assert listing_object(db, "Col", 84)["id"] == ngc2175["id"]


@pytest.mark.unit
def test_caldwell_9_is_the_cave_nebula():
    db = objects_db.ObjectsDatabase()
    c9 = listing_object(db, "C", 9)
    assert object_listings(db, c9["id"]) == {"C 9", "Sh2 155"}
    names = object_names(db, c9["id"])
    assert "Cave Nebula" in names
    assert "CAVE" not in names


@pytest.mark.unit
@pytest.mark.parametrize(
    "catalog, sequence, ra, dec, filter_mag, extents",
    [
        # Corwin's and NED's IC 872, UGC 8349; no V is known for it.
        ("IC", 872, 199.2567, 6.3571, 99, [72.0, 54.0]),
        # NED's NGC 3911 is the western, fainter galaxy of the pair.
        ("NGC", 3911, 177.3421, 24.9385, 14.5, [60.0, 48.0]),
        ("NGC", 3920, 177.5249, 24.9200, 13.3, [60.0, 60.0]),
        # These two stay where Steinicke has them.
        ("IC", 3986, 195.2533, -32.4414, 11.9, [114.0, 90.0]),
        ("NGC", 6534, 268.7188, 64.4019, 14.7, [42.0]),
    ],
)
def test_galaxies_where_ned_and_steinicke_differ(
    catalog, sequence, ra, dec, filter_mag, extents
):
    db = objects_db.ObjectsDatabase()
    galaxy = listing_object(db, catalog, sequence)
    assert galaxy["ra"] == pytest.approx(ra, abs=0.0005)
    assert galaxy["dec"] == pytest.approx(dec, abs=0.0005)
    assert json.loads(galaxy["mag"])["filter_mag"] == filter_mag
    assert json.loads(galaxy["size"])["e"] == extents


@pytest.mark.unit
@pytest.mark.parametrize(
    "sequence, other, extents",
    [(6164, 6165, [60.0, 18.0]), (6165, 6164, [150.0, 30.0])],
)
def test_ngc_6164_and_6165_say_they_are_lobes(sequence, other, extents):
    db = objects_db.ObjectsDatabase()
    description = db.get_catalog_object_by_sequence("NGC", sequence)["description"]
    assert "lobe of a 6' nebula" in description
    assert f"NGC {other}" in description
    assert json.loads(listing_object(db, "NGC", sequence)["size"])["e"] == extents


@pytest.mark.unit
def test_background_loader():
    """
    Test that CatalogBackgroundLoader correctly loads objects in background.
    """
    # Load minimal test data
    db = objects_db.ObjectsDatabase()

    # Create a mock observations database for testing
    class MockObservationsDB:
        def check_logged(self, obj):
            return False

    obs_db = MockObservationsDB()

    # Get small sample of WDS objects for testing
    catalog_objects = list(db.get_catalog_objects_by_catalog_code("WDS"))[:100]
    catalog_objects_list = [dict(row) for row in catalog_objects]

    # Get objects dict
    objects = {row["id"]: dict(row) for row in db.get_objects()}

    # Get names
    common_names = Names()

    # Track completion
    loaded_count = 0
    completed = threading.Event()
    loaded_objects = []

    def on_progress(loaded, total, catalog):
        nonlocal loaded_count
        loaded_count = loaded

    def on_complete(objects):
        nonlocal loaded_objects
        loaded_objects = objects
        completed.set()

    # Create and start loader
    loader = CatalogBackgroundLoader(
        deferred_catalog_objects=catalog_objects_list,
        objects=objects,
        common_names=common_names,
        obs_db=obs_db,
        on_progress=on_progress,
        on_complete=on_complete,
    )

    # Configure for faster testing
    loader.batch_size = 10
    loader.yield_time = 0.001

    loader.start()

    # Wait for completion (5 second timeout)
    assert completed.wait(timeout=5.0), "Background loading did not complete in time"

    # Verify results
    assert loaded_count == 100, f"Expected 100 objects, got {loaded_count}"
    assert (
        len(loaded_objects) == 100
    ), f"Expected 100 loaded objects, got {len(loaded_objects)}"

    # Verify objects have details loaded
    for obj in loaded_objects[:10]:  # Check first 10
        assert obj._details_loaded, "Object should have details loaded"
        assert obj.mag_str != "...", "Object should have magnitude loaded"
        assert hasattr(obj, "names"), "Object should have names"
        assert obj.catalog_code == "WDS", "Object should be WDS catalog"
