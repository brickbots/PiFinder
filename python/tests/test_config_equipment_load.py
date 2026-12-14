"""Config must survive an equipment section it cannot decode (#291).

A telescope written with a string aperture aborted ``main()`` at
``Equipment.from_dict`` before the UI came up — the PiFinder booted to
nothing until someone ssh'd in and hand-edited config.json.  The web forms
validate everything they write now, but a config from an older release (or
a hand edit) must still boot.
"""

import json

import pytest

from PiFinder import config


@pytest.fixture
def config_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config.utils, "data_dir", tmp_path)
    return tmp_path


def write_config(config_dir, equipment):
    (config_dir / "config.json").write_text(json.dumps({"equipment": equipment}))


@pytest.mark.unit
def test_undecodable_equipment_falls_back_to_defaults(config_dir, caplog):
    write_config(
        config_dir,
        {
            "telescopes": [
                {
                    "make": "Celestron",
                    "name": "Deep Space",
                    "aperture_mm": "not a number",
                    "focal_length_mm": "1960",
                    "obstruction_perc": 13.0,
                    "mount_type": "equatorial",
                    "flip_image": True,
                    "flop_image": True,
                    "reverse_arrow_a": True,
                    "reverse_arrow_b": True,
                }
            ],
            "eyepieces": [],
        },
    )

    cfg = config.Config()

    assert cfg.equipment.telescopes  # the defaults, not an aborted boot
    assert "Could not load saved equipment" in caplog.text


@pytest.mark.unit
def test_decimal_aperture_written_as_a_string_still_loads(config_dir):
    """The exact config from #291: measurements are floats, so "279.5" is
    now a value the dataclasses can read rather than one that aborts."""
    write_config(
        config_dir,
        {
            "telescopes": [
                {
                    "make": "Celestron",
                    "name": "Deep Space",
                    "aperture_mm": "279.5",
                    "focal_length_mm": "1960",
                    "obstruction_perc": 13.0,
                    "mount_type": "equatorial",
                    "flip_image": True,
                    "flop_image": True,
                    "reverse_arrow_a": True,
                    "reverse_arrow_b": True,
                }
            ],
            "eyepieces": [],
        },
    )

    cfg = config.Config()

    assert cfg.equipment.telescopes[0].aperture_mm == 279.5
    assert cfg.equipment.telescopes[0].name == "Deep Space"


@pytest.mark.unit
def test_corrupt_config_json_falls_back_to_defaults(config_dir, caplog):
    (config_dir / "config.json").write_text("{truncated")

    cfg = config.Config()

    assert cfg.get_option("display_brightness") is not None
    assert "Could not load config" in caplog.text


@pytest.mark.unit
def test_undecodable_locations_falls_back_to_empty(config_dir, caplog):
    (config_dir / "config.json").write_text(
        json.dumps({"locations": {"locations": [{"latitude": "bad"}]}})
    )

    cfg = config.Config()

    assert cfg.locations.locations == []
    assert "Could not load saved locations" in caplog.text


@pytest.mark.unit
def test_saved_typed_eyepieces_are_removed_at_load(config_dir):
    nagler = {
        "make": "TeleVue",
        "name": "Nagler",
        "focal_length_mm": 31.0,
        "afov": 82,
        "field_stop": 0,
    }
    typed = {
        "make": "Custom",
        "name": "31mm",
        "focal_length_mm": 31,
        "afov": 50,
        "field_stop": 0,
    }
    write_config(
        config_dir,
        {
            "telescopes": [],
            "eyepieces": [nagler, typed],
            "active_eyepiece_index": 1,
        },
    )

    cfg = config.Config()

    assert [e.name for e in cfg.equipment.eyepieces] == ["Nagler"]
    assert cfg.equipment.active_eyepiece.name == "Nagler"
    saved = json.loads((config_dir / "config.json").read_text())
    assert [e["name"] for e in saved["equipment"]["eyepieces"]] == ["Nagler"]
