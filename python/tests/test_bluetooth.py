"""The Bluetooth devices, the pairing answers (PiFinder.bluetooth) and the
Bluetooth screen (PiFinder.ui.bluetooth)."""

import json

import pytest

import PiFinder.i18n  # noqa: F401
from PiFinder import bluetooth, utils
from PiFinder.bluetooth import (
    ADAPTER,
    DEVICE,
    AgentRejected,
    BluetoothDevice,
    BluetoothSession,
    BluetoothState,
    answer_agent,
    read_devices,
)
from PiFinder.ui import bluetooth as ui_bluetooth

pytestmark = pytest.mark.unit

HCI = "/org/bluez/hci0"
KEYBOARD = f"{HCI}/dev_01"
HEADSET = f"{HCI}/dev_02"


def device(**props):
    return {DEVICE: {"Adapter": HCI, "Address": "00:00", **props}}


# ----------------------------------------------------------------- devices


@pytest.mark.parametrize(
    "props",
    [
        {"Icon": "input-keyboard"},
        {"Icon": "audio-headset"},
        {"Class": 0x002540},  # a classic keyboard
        {"Class": 0x240404},  # a headset
        {"Appearance": 0x03C1},  # an LE keyboard
        {"UUIDs": ["00001812-0000-1000-8000-00805F9B34FB"]},
    ],
)
def test_keyboards_and_headsets_are_in_the_list(props):
    assert len(read_devices({KEYBOARD: device(**props)}, HCI)) == 1


@pytest.mark.parametrize(
    "props", [{}, {"Icon": "phone", "Class": 0x5A020C}, {"Appearance": 0x0340}]
)
def test_other_devices_are_not_in_the_list(props):
    assert read_devices({KEYBOARD: device(**props)}, HCI) == ()


def test_paired_devices_are_first_then_by_name():
    objects = {
        HCI: {ADAPTER: {}},
        "/a": device(Icon="input-keyboard", Alias="Beta"),
        "/b": device(Icon="input-keyboard", Alias="alpha"),
        "/c": device(Icon="audio-headset", Alias="Zulu", Paired=True, Connected=True),
        "/d": {DEVICE: {"Adapter": "/org/bluez/hci1", "Icon": "input-keyboard"}},
    }
    devices = read_devices(objects, HCI)
    assert [d.name for d in devices] == ["Zulu", "alpha", "Beta"]
    assert devices[0].paired and devices[0].connected
    assert bluetooth.find_adapter(objects) == HCI


# ------------------------------------------------------------------- agent


def test_the_passkey_has_six_digits():
    assert answer_agent("DisplayPasskey", (KEYBOARD, 42, 0), KEYBOARD) == (
        None,
        "000042",
    )


@pytest.mark.parametrize(
    "method,args",
    [
        ("RequestConfirmation", (KEYBOARD, 1)),
        ("RequestAuthorization", (KEYBOARD,)),
        ("AuthorizeService", (KEYBOARD, "1124")),
        ("RequestPinCode", (KEYBOARD,)),
    ],
)
@pytest.mark.parametrize("pairing", [None, HEADSET])
def test_only_the_chosen_device_can_pair(method, args, pairing):
    with pytest.raises(AgentRejected):
        answer_agent(method, args, pairing)
    answer_agent(method, args, KEYBOARD)


def test_a_request_during_another_request_does_nothing():
    session = BluetoothSession()
    session._set(available=True)
    session.connect(KEYBOARD)
    session.forget(HEADSET)
    assert session.state.busy == KEYBOARD


# ------------------------------------------------------------------- power


def test_bluetooth_is_off_by_default():
    defaults = json.loads((utils.pifinder_dir / "default_config.json").read_text())
    assert defaults[bluetooth.OPTION] == "Off"


@pytest.mark.parametrize("option,starts", [("Off", 0), ("On", 1)])
def test_the_screen_searches_only_when_bluetooth_is_on(monkeypatch, option, starts):
    started = []
    monkeypatch.setattr(
        BluetoothSession, "start", lambda session: started.append(session)
    )
    monkeypatch.setattr(ui_bluetooth.UIBluetooth, "_is_on", lambda _ui: option == "On")
    ui = screen(None)
    ui.active()
    assert len(started) == starts


# ------------------------------------------------------------------ screen


class FakeSession:
    def __init__(self, *devices, **state):
        self.state = BluetoothState(available=True, devices=devices, **state)
        self.calls = []

    def __getattr__(self, name):
        return lambda path: self.calls.append((name, path))


def screen(session):
    ui = ui_bluetooth.UIBluetooth.__new__(ui_bluetooth.UIBluetooth)
    ui._session = session
    ui._focus = ui._open = None
    ui._action_index = 0
    return ui


NEW = BluetoothDevice(KEYBOARD, "Keyboard")
CONNECTED = BluetoothDevice(HEADSET, "Headset", paired=True, connected=True)


def test_right_opens_a_device_and_right_again_connects_it():
    session = FakeSession(NEW)
    ui = screen(session)
    ui.key_right()
    assert session.calls == []
    ui.key_right()
    assert session.calls == [("connect", KEYBOARD)]
    assert ui.key_left() is False
    assert ui.key_left() is True


def test_a_paired_device_can_be_disconnected_or_forgotten():
    session = FakeSession(CONNECTED)
    ui = screen(session)
    ui.key_right()
    ui.key_right()
    ui.key_down()
    ui.key_right()
    assert session.calls == [("disconnect", HEADSET), ("forget", HEADSET)]


def test_the_focus_stays_on_a_device_when_the_list_changes():
    session = FakeSession(NEW)
    ui = screen(session)
    ui.key_down()
    session.state = BluetoothState(available=True, devices=(CONNECTED, NEW))
    ui.key_right()
    assert ui._open == KEYBOARD


def test_no_action_while_a_device_is_busy():
    session = FakeSession(NEW, busy=KEYBOARD)
    ui = screen(session)
    ui.key_right()
    ui.key_right()
    assert session.calls == []
