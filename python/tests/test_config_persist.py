"""A save writes only its own keys into config.json.

Every process -- UI, camera, web server, integrator -- holds its own
``Config``, read when it started.  Saving used to dump that whole dict back
to disk, which reverted whatever the other processes had saved since.  The
case that surfaced it: leaving Align (Day) restores a manual exposure, the
camera process saves ``camera_exp`` from its boot-time copy, and the
alignment the UI saved moments before is gone after the next restart.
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
    camera = config.Config()  # loaded at the same boot, never reloaded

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
