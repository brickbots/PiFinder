"""The processes share config.json, and each one holds its own ``Config``.

A save writes only its own keys, so it does not revert a setting that another
process saved. ``get_option`` follows the file, so a setting from the menu
reaches each process without a command.
"""

import json
import os
import stat

import pytest

from PiFinder import config


@pytest.fixture
def config_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config.utils, "data_dir", tmp_path)
    return tmp_path


def write_config(config_dir, settings):
    (config_dir / "config.json").write_text(json.dumps(settings))


def read_config(config_dir):
    return json.loads((config_dir / "config.json").read_text())


def read_settings(config_dir):
    """config.json without the markers that the filter migrations write at
    the first load of a saved config."""
    return {
        k: v
        for k, v in read_config(config_dir).items()
        if not k.startswith("migration.")
    }


@pytest.mark.unit
def test_a_stale_process_saving_one_key_keeps_everything_else(config_dir):
    write_config(config_dir, {"camera_exp": 400000, "target_pixel": [256, 256]})
    ui = config.Config()
    camera = config.Config()

    ui.set_option("target_pixel", [120.0, 330.0])
    camera.set_option("camera_exp", 200000)

    on_disk = read_config(config_dir)
    assert on_disk["target_pixel"] == [120.0, 330.0]
    assert on_disk["camera_exp"] == 200000


@pytest.mark.unit
def test_an_alignment_survives_the_camera_saving_an_exposure(config_dir):
    """The reported sequence, end to end through a telescope's point."""
    write_config(config_dir, {"camera_exp": 400000})
    ui = config.Config()
    camera = config.Config()

    ui.save_target_pixel((120.0, 330.0))
    camera.set_option("camera_exp", 400000)

    assert config.Config().active_target_pixel() == (120.0, 330.0)


@pytest.mark.unit
def test_resetting_filters_removes_filters_saved_by_other_processes(config_dir):
    write_config(config_dir, {"filter.magnitude": 10, "language": "de"})
    stale = config.Config()
    other = config.Config()
    other.set_option("filter.altitude", 20)

    stale.reset_filters()

    assert read_settings(config_dir) == {"language": "de"}


@pytest.mark.unit
def test_the_first_save_creates_the_file(config_dir):
    config.Config().set_option("language", "fr")

    assert read_config(config_dir) == {"language": "fr"}


@pytest.mark.unit
def test_an_unreadable_file_is_replaced_by_what_this_process_knows(config_dir):
    write_config(config_dir, {"language": "de", "camera_exp": 1})
    cfg = config.Config()
    (config_dir / "config.json").write_text('{"language": "de", "came')

    cfg.set_option("camera_exp", 2)

    assert read_settings(config_dir) == {"language": "de", "camera_exp": 2}


@pytest.mark.unit
def test_the_write_keeps_the_file_mode_and_leaves_no_temp_file(config_dir):
    write_config(config_dir, {"language": "de"})
    os.chmod(config_dir / "config.json", 0o644)

    config.Config().set_option("language", "es")

    mode = stat.S_IMODE(os.stat(config_dir / "config.json").st_mode)
    assert mode == 0o644
    leftovers = [p.name for p in config_dir.iterdir() if p.suffix == ".tmp"]
    assert leftovers == []


@pytest.mark.unit
def test_reset_filters_restores_an_item_removed_from_a_default_list(config_dir):
    """A multi-select menu edits the list from get_option in place."""
    write_config(config_dir, {})
    cfg = config.Config()

    selected = cfg.get_option("filter.object_types")
    assert "Gx" in selected
    selected.remove("Gx")
    cfg.set_option("filter.object_types", selected)

    cfg.reset_filters()

    assert "Gx" in cfg.get_option("filter.object_types")
    assert "filter.object_types" not in read_config(config_dir)


@pytest.mark.unit
def test_a_new_rev4_saves_its_own_screen_direction(config_dir):
    config.Config().save_board_screen_direction(is_rev4=True)

    assert read_config(config_dir) == {"screen_direction": "rev4_right"}
    # The camera and the integrator read their own Config.
    assert config.Config().get_option("screen_direction") == "rev4_right"


@pytest.mark.unit
def test_an_older_board_keeps_the_default_screen_direction(config_dir):
    cfg = config.Config()
    cfg.save_board_screen_direction(is_rev4=False)

    assert cfg.get_option("screen_direction") == "right"
    assert not (config_dir / "config.json").exists()


@pytest.mark.unit
@pytest.mark.parametrize("saved", ["right", "rev4_left", "v4_straight", "as_bloom"])
def test_a_saved_screen_direction_stays_on_a_rev4(config_dir, saved):
    write_config(config_dir, {"screen_direction": saved})
    config.Config().save_board_screen_direction(is_rev4=True)

    assert read_settings(config_dir) == {"screen_direction": saved}


@pytest.mark.unit
def test_a_card_that_cannot_be_written_does_not_stop_the_start(config_dir, monkeypatch):
    def no_space(*args, **kwargs):
        raise OSError("No space left on device")

    cfg = config.Config()
    monkeypatch.setattr(cfg, "_persist", no_space)
    cfg.save_board_screen_direction(is_rev4=True)

    assert cfg.get_option("screen_direction") == "rev4_right"


@pytest.mark.unit
def test_each_process_sees_a_setting_that_another_one_saved(config_dir):
    ui, integrator = config.Config(), config.Config()
    assert "images" not in integrator.get_option("telemetry_sections")

    # The first save makes the file, and the second one replaces it.
    for sections in (["solve", "images"], ["solve"]):
        ui.set_option("telemetry_sections", sections)
        assert integrator.get_option("telemetry_sections") == sections


@pytest.mark.unit
def test_a_process_that_saves_also_gets_the_settings_of_the_others(config_dir):
    ui, camera = config.Config(), config.Config()
    ui.set_option("language", "fr")
    camera.set_option("camera_exp", 200000)

    assert camera.get_option("language") == "fr"
    assert ui.get_option("camera_exp") == 200000


@pytest.mark.unit
def test_a_reset_of_the_filters_reaches_the_other_processes(config_dir):
    ui, other = config.Config(), config.Config()
    default = other.get_option("filter.altitude")
    ui.set_option("filter.altitude", 77)
    assert other.get_option("filter.altitude") == 77
    ui.reset_filters()
    assert other.get_option("filter.altitude") == default


@pytest.mark.unit
@pytest.mark.parametrize("damage", ["", '{"language": "de', "[]", None])
def test_a_damaged_file_does_not_change_the_settings(config_dir, damage):
    write_config(config_dir, {"language": "de"})
    cfg = config.Config()
    path = config_dir / "config.json"
    path.unlink() if damage is None else path.write_text(damage)
    assert cfg.get_option("language") == "de"


@pytest.mark.unit
def test_an_old_screen_direction_from_another_process_gets_its_new_name(config_dir):
    cfg = config.Config()
    write_config(config_dir, {"screen_direction": "v4_left"})
    assert cfg.get_option("screen_direction") == "rev4_left"


@pytest.mark.unit
def test_a_save_keeps_an_old_screen_direction_in_the_file(config_dir):
    write_config(config_dir, {"screen_direction": "v4_left"})
    cfg = config.Config()
    cfg.set_option("language", "de")

    assert read_settings(config_dir) == {
        "screen_direction": "v4_left",
        "language": "de",
    }
    assert cfg.get_option("screen_direction") == "rev4_left"


@pytest.mark.unit
def test_the_file_is_read_again_only_after_a_change(config_dir, monkeypatch):
    write_config(config_dir, {"language": "de"})
    cfg = config.Config()
    reads = []
    read = cfg._read_config_file
    monkeypatch.setattr(cfg, "_read_config_file", lambda: reads.append(1) or read())
    for _i in range(5):
        cfg.get_option("language")
    assert reads == []
    config.Config().set_option("language", "fr")
    for _i in range(5):
        assert cfg.get_option("language") == "fr"
    assert reads == [1]
