"""The image snapshot and the debug snapshot keys
(PiFinder.main.save_debug_snapshot): the three waits, the files in the
debug dump folder and the messages."""

import datetime
import json
import pickle
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from PIL import Image

from PiFinder import main as main_module
from PiFinder.keyboard_interface import KeyboardInterface as K

pytestmark = pytest.mark.unit


@pytest.fixture
def rig(monkeypatch, tmp_path):
    events: list = []
    monkeypatch.setattr(
        main_module, "time", SimpleNamespace(sleep=lambda s: events.append(s))
    )
    monkeypatch.setattr(
        main_module,
        "uuid",
        SimpleNamespace(uuid1=lambda: "abcd1234-0000-0000-0000-000000000000"),
    )
    monkeypatch.setattr(main_module.utils, "debug_dump_dir", tmp_path)
    camera = Image.new("L", (32, 32), 20)
    menu_manager = Mock()
    menu_manager.message.side_effect = lambda *a, **k: events.append(("message", a, k))
    menu_manager.stack = [SimpleNamespace(screen=Image.new("RGB", (16, 16)))]
    shared_state = Mock()
    shared_state.solution.return_value = {"RA": 1.0}
    shared_state.location.return_value = "Location(here)"
    shared_state.datetime.return_value = datetime.datetime(
        2026, 1, 2, 3, 4, 5, tzinfo=datetime.timezone.utc
    )
    console = Mock()

    def dump(keycode: int) -> None:
        main_module.save_debug_snapshot(
            keycode, camera, menu_manager, shared_state, {"ui": "state"}, console
        )

    return SimpleNamespace(
        dump=dump,
        events=events,
        path=tmp_path,
        menu_manager=menu_manager,
        shared_state=shared_state,
        console=console,
    )


def test_alt_left_saves_the_image_after_three_seconds(rig, caplog):
    caplog.set_level("INFO", logger="main")
    rig.dump(K.ALT_LEFT)
    assert rig.events == [
        ("message", ("Saving: 2", 1), {}),
        1,
        ("message", ("Saving: 1", 1), {}),
        1,
        ("message", ("Saving...", 1), {}),
        1,
        ("message", ("Image Saved",), {"timeout": 1}),
    ]
    assert sorted(p.name for p in rig.path.iterdir()) == [
        "abcd1234_raw.png",
        "abcd1234_sub.png",
    ]
    assert Image.open(rig.path / "abcd1234_sub.png").mode == "RGB"
    rig.console.write.assert_called_once_with("Image saved: abcd1234")
    assert "Image saved: abcd1234" in caplog.text


def test_alt_right_also_saves_the_state(rig, caplog):
    caplog.set_level("INFO", logger="main")
    rig.dump(K.ALT_RIGHT)
    assert sorted(p.name for p in rig.path.iterdir()) == [
        "abcd1234_datetime.json",
        "abcd1234_location.dbg",
        "abcd1234_raw.png",
        "abcd1234_screenshot.png",
        "abcd1234_solution.dbg",
        "abcd1234_sub.png",
        "abcd1234_uistate.pkl",
    ]
    assert (rig.path / "abcd1234_solution.dbg").read_text() == "{'RA': 1.0}"
    assert (rig.path / "abcd1234_location.dbg").read_text() == "Location(here)"
    assert json.loads((rig.path / "abcd1234_datetime.json").read_text()) == (
        "2026-01-02T03:04:05+00:00"
    )
    with open(rig.path / "abcd1234_uistate.pkl", "rb") as f:
        assert pickle.load(f) == {"ui": "state"}
    rig.console.write.assert_called_once_with("Debug dump: abcd1234")
    assert rig.menu_manager.message.call_args_list[-1] == call(
        "Debug Info Saved", timeout=1
    )
    assert "Debug dump: abcd1234" in caplog.text


def test_alt_right_without_a_time_saves_no_time_file(rig):
    rig.shared_state.datetime.return_value = None
    rig.dump(K.ALT_RIGHT)
    assert not (rig.path / "abcd1234_datetime.json").exists()
    assert (rig.path / "abcd1234_uistate.pkl").exists()
