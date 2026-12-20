"""The ui queue of the main loop: where a command that is not a string
goes. A GoTo or an Align from a planetarium app runs its handler, a
command of the sky simulator page goes to forward_dev_command, and a
command of a bad shape is skipped."""

import pytest

from PiFinder import main

pytestmark = pytest.mark.unit


def test_a_goto_runs_its_handler():
    # The shape that the LX200 server and the INDI device put.
    assert main.ui_command_route(("push_target", 83.8, -5.4)) == "push_target"


def test_an_align_runs_its_handler():
    # The shape that the INDI device puts.
    assert main.ui_command_route(("align_on_radec", 83.8, -5.4)) == "align_on_radec"


def test_an_observing_list_runs_its_handler():
    assert main.ui_command_route(("load_obslist", "/tmp/t.skylist")) == "load_obslist"


@pytest.mark.parametrize(
    "command",
    [
        ("sky_sim_start", {"name": "clouds"}),
        ("sky_sim_stop", None),
        ("mount_goto", {"ra": 83.8, "dec": -5.4}),
        ("mount_stop", None),
        ({"not": "hashable"}, None),
    ],
)
def test_a_dev_command_goes_to_forward_dev_command(command):
    assert main.ui_command_route(command) == "dev"


@pytest.mark.parametrize(
    "command",
    [(), ("unknown", 1, 2), ({"a": 1}, 1, 2), ["set_brightness"], {"type": "x"}, 7],
)
def test_a_bad_command_is_skipped(command):
    assert main.ui_command_route(command) is None
