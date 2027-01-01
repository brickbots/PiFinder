#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
Finds, pairs and removes Bluetooth devices through BlueZ on D-Bus: keyboards
and remotes, and headsets and speakers. See docs/adr/0070-bluetooth-devices.md.

A ``BluetoothSession`` exists while the Bluetooth screen is open. It searches
for devices and answers the questions of a pairing. All D-Bus work runs in the
thread of the session, in its own GLib context: the default context belongs to
the NetworkManager client of ``sys_utils``. The screen reads ``state`` and
calls ``connect``, ``disconnect`` and ``forget``, which return at once.

When the session stops, its D-Bus connection closes. BlueZ then stops the
search and removes the agent, so nothing can pair while the screen is closed.

The keys of a connected keyboard do not come through here: the kernel makes an
input device, and ``keyboard_pi`` reads it. The sound of a headset or speaker
goes through the ALSA device of the bluealsa service.
"""

import logging
import threading
from dataclasses import dataclass, replace
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

logger = logging.getLogger("Bluetooth")

BLUEZ = "org.bluez"
ADAPTER = "org.bluez.Adapter1"
DEVICE = "org.bluez.Device1"
AGENT = "org.bluez.Agent1"
AGENT_MANAGER = "org.bluez.AgentManager1"
OBJECT_MANAGER = "org.freedesktop.DBus.ObjectManager"
PROPERTIES = "org.freedesktop.DBus.Properties"

AGENT_PATH = "/org/pifinder/bluetooth_agent"
# The PiFinder shows a code and the user types it on the keyboard.
AGENT_CAPABILITY = "DisplayOnly"
AGENT_XML = """
<node><interface name="org.bluez.Agent1">
  <method name="Release"/>
  <method name="Cancel"/>
  <method name="RequestPinCode">
    <arg type="o" direction="in"/><arg type="s" direction="out"/></method>
  <method name="DisplayPinCode">
    <arg type="o" direction="in"/><arg type="s" direction="in"/></method>
  <method name="RequestPasskey">
    <arg type="o" direction="in"/><arg type="u" direction="out"/></method>
  <method name="DisplayPasskey">
    <arg type="o" direction="in"/><arg type="u" direction="in"/>
    <arg type="q" direction="in"/></method>
  <method name="RequestConfirmation">
    <arg type="o" direction="in"/><arg type="u" direction="in"/></method>
  <method name="RequestAuthorization">
    <arg type="o" direction="in"/></method>
  <method name="AuthorizeService">
    <arg type="o" direction="in"/><arg type="s" direction="in"/></method>
</interface></node>
"""
REJECTED = "org.bluez.Error.Rejected"

# The config option "bluetooth": the chip has power only when it is "On".
OPTION = "bluetooth"

REFRESH_MS = 1000
CALL_TIMEOUT_MS = 10_000
# The user must find and type a code of six digits.
PAIR_TIMEOUT_MS = 90_000
CONNECT_TIMEOUT_MS = 40_000

# The services that make a device useful here.
SERVICES = tuple(
    f"0000{short}-0000-1000-8000-00805f9b34fb"
    for short in (
        "1124",  # keyboard, remote, mouse
        "1812",  # the same, for Bluetooth LE
        "110b",  # sound to a headset or speaker
        "1108",  # headset with a microphone
        "111e",  # hands-free set with a microphone
    )
)
ICONS = ("input-", "audio-")
# Major device classes "audio/video" and "peripheral", and the LE appearance
# category "human interface device".
MAJOR_CLASSES = (0x04, 0x05)
APPEARANCE_HID = 0x0F


@dataclass(frozen=True)
class BluetoothDevice:
    path: str
    name: str
    paired: bool = False
    connected: bool = False


@dataclass(frozen=True)
class BluetoothState:
    """What the screen shows."""

    # None until BlueZ answers the first time.
    available: Optional[bool] = None
    devices: Tuple[BluetoothDevice, ...] = ()
    # The device that is paired, connected, disconnected or removed now.
    busy: Optional[str] = None
    # The code to type on the keyboard.
    code: Optional[str] = None
    # The path of the last device with an error, until the next request.
    failed: Optional[str] = None


def is_supported(props: Mapping[str, Any]) -> bool:
    """Whether these Device1 properties are of an input or audio device."""
    if str(props.get("Icon", "")).startswith(ICONS):
        return True
    if (int(props.get("Class", 0)) >> 8) & 0x1F in MAJOR_CLASSES:
        return True
    if int(props.get("Appearance", 0)) >> 6 == APPEARANCE_HID:
        return True
    return any(str(uuid).lower() in SERVICES for uuid in props.get("UUIDs", ()))


def read_devices(
    objects: Mapping[str, Mapping[str, Mapping[str, Any]]], adapter: str
) -> Tuple[BluetoothDevice, ...]:
    """The supported devices of an adapter: the paired ones first, then by name."""
    devices: List[BluetoothDevice] = []
    for path, interfaces in objects.items():
        props = interfaces.get(DEVICE)
        if props is None or props.get("Adapter") != adapter:
            continue
        if not is_supported(props):
            continue
        devices.append(
            BluetoothDevice(
                path=path,
                name=str(props.get("Alias") or props.get("Address") or "?"),
                paired=bool(props.get("Paired", False)),
                connected=bool(props.get("Connected", False)),
            )
        )
    devices.sort(key=lambda d: (not d.paired, d.name.lower(), d.path))
    return tuple(devices)


def find_adapter(objects: Mapping[str, Mapping[str, Any]]) -> Optional[str]:
    return min((p for p, i in objects.items() if ADAPTER in i), default=None)


class AgentRejected(Exception):
    """The answer "no" to a question of BlueZ."""


def answer_agent(
    method: str, args: Tuple[Any, ...], pairing: Optional[str]
) -> Tuple[Optional[Tuple[str, Tuple[Any, ...]]], Optional[str]]:
    """Answer a question of BlueZ during a pairing.

    Returns (reply, code): the D-Bus reply as (signature, values) or None for
    an empty reply, and the code to show or None. Only the device that the
    user chose gets an answer: all others are rejected.
    """
    if method in ("Release", "Cancel"):
        return None, None
    if not args or args[0] != pairing:
        raise AgentRejected(method)
    if method == "DisplayPasskey":
        return None, f"{args[1]:06d}"
    if method == "DisplayPinCode":
        return None, str(args[1])
    if method == "RequestPinCode":
        # An old device without keys has a fixed code, nearly always this one.
        return ("(s)", ("0000",)), None
    if method in ("RequestConfirmation", "RequestAuthorization", "AuthorizeService"):
        return None, None
    raise AgentRejected(method)


class BluetoothSession:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state = BluetoothState()
        self._thread: Optional[threading.Thread] = None
        self._stopping = False
        # These belong to the thread of the session.
        self._glib: Any = None
        self._gio: Any = None
        self._context: Any = None
        self._loop: Any = None
        self._bus: Any = None
        self._adapter: Optional[str] = None
        self._pairing: Optional[str] = None

    # ------------------------------------------------------------------
    # For the screen
    # ------------------------------------------------------------------

    @property
    def state(self) -> BluetoothState:
        with self._lock:
            return self._state

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="Bluetooth", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stopping = True
        self._post(self._quit)

    def connect(self, path: str) -> None:
        """Connect a device. Pairs with it first if that is necessary."""
        self._request(path, self._begin_connect)

    def disconnect(self, path: str) -> None:
        self._request(path, self._begin_disconnect)

    def forget(self, path: str) -> None:
        """Remove the pairing."""
        self._request(path, self._begin_forget)

    # ------------------------------------------------------------------
    # The thread
    # ------------------------------------------------------------------

    def _set(self, **changes: Any) -> None:
        with self._lock:
            self._state = replace(self._state, **changes)

    def _request(self, path: str, begin: Callable[[str], None]) -> None:
        with self._lock:
            if self._state.busy is not None or not self._state.available:
                return
            self._state = replace(self._state, busy=path, code=None, failed=None)
        self._post(begin, path)

    def _post(self, function: Callable, *args: Any) -> None:
        """Run a function in the thread of the session."""
        if self._context is None:
            return

        def once(*_ignored: Any) -> bool:
            function(*args)
            return False

        source = self._glib.idle_source_new()
        source.set_callback(once)
        source.attach(self._context)

    def _run(self) -> None:
        try:
            import gi

            gi.require_version("Gio", "2.0")
            from gi.repository import Gio, GLib
        except (ImportError, ValueError) as e:
            logger.info("No Bluetooth on this machine: %s", e)
            self._set(available=False)
            return
        self._gio, self._glib = Gio, GLib
        context = GLib.MainContext.new()
        context.push_thread_default()
        try:
            self._loop = GLib.MainLoop.new(context, False)
            self._context = context
            self._open_bus()
            self._refresh()
            timer = GLib.timeout_source_new(REFRESH_MS)
            timer.set_callback(self._refresh)
            timer.attach(context)
            if not self._stopping:
                self._loop.run()
            timer.destroy()
        except GLib.Error as e:
            logger.warning("Bluetooth: %s", e.message)
            self._set(available=False, busy=None, code=None)
        finally:
            self._context = None
            if self._bus is not None:
                try:
                    self._bus.close_sync(None)
                except GLib.Error as e:
                    logger.debug("Close of the D-Bus connection: %s", e.message)
            context.pop_thread_default()

    def _quit(self) -> None:
        if self._pairing is not None:
            self._call(self._pairing, DEVICE, "CancelPairing")
        self._loop.quit()

    def _open_bus(self) -> None:
        """Open an own connection, so that its close ends all of the session."""
        Gio = self._gio
        address = Gio.dbus_address_get_for_bus_sync(Gio.BusType.SYSTEM, None)
        flags = (
            Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
            | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
        )
        self._bus = Gio.DBusConnection.new_for_address_sync(address, flags, None, None)
        node = Gio.DBusNodeInfo.new_for_xml(AGENT_XML)
        self._bus.register_object(
            AGENT_PATH, node.interfaces[0], self._on_agent_call, None, None
        )

    def _call(
        self,
        path: str,
        interface: str,
        method: str,
        signature: str = "",
        args: Tuple[Any, ...] = (),
        then: Optional[Callable[[Any, Optional[str]], None]] = None,
        timeout: int = CALL_TIMEOUT_MS,
    ) -> None:
        """Call BlueZ. ``then(result, error)`` gets the D-Bus error name, or
        None after success."""
        GLib = self._glib

        def done(bus: Any, async_result: Any, *_ignored: Any) -> None:
            result, error = None, None
            try:
                result = bus.call_finish(async_result)
            except GLib.Error as e:
                error = self._gio.DBusError.get_remote_error(e) or e.message
                logger.info("Bluetooth %s %s: %s", method, path, e.message)
            if then is not None:
                then(result, error)

        self._bus.call(
            BLUEZ,
            path,
            interface,
            method,
            GLib.Variant(f"({signature})", args) if signature else None,
            None,
            self._gio.DBusCallFlags.NONE,
            timeout,
            None,
            done,
        )

    def _set_property(
        self,
        path: str,
        interface: str,
        name: str,
        value: bool,
        then: Optional[Callable[[Any, Optional[str]], None]] = None,
    ) -> None:
        variant = self._glib.Variant("b", value)
        self._call(path, PROPERTIES, "Set", "ssv", (interface, name, variant), then)

    def _refresh(self, *_ignored: Any) -> bool:
        self._call("/", OBJECT_MANAGER, "GetManagedObjects", then=self._on_objects)
        return True

    def _on_objects(self, result: Any, error: Optional[str]) -> None:
        objects: Dict[str, Any] = {} if result is None else result.unpack()[0]
        adapter = find_adapter(objects)
        if adapter is None:
            self._adapter = None
            self._set(available=False, devices=(), busy=None, code=None)
            return
        if adapter != self._adapter:
            self._adapter = adapter
            self._prepare_adapter(adapter)
        self._set(available=True, devices=read_devices(objects, adapter))

    def _prepare_adapter(self, adapter: str) -> None:
        self._call(
            "/org/bluez",
            AGENT_MANAGER,
            "RegisterAgent",
            "os",
            (AGENT_PATH, AGENT_CAPABILITY),
        )
        self._set_property(adapter, ADAPTER, "Powered", True, self._search)

    def _search(self, *_ignored: Any) -> None:
        if self._adapter is not None:
            self._call(self._adapter, ADAPTER, "StartDiscovery")

    # ------------------------------------------------------------------
    # Requests. Each one ends in _finish.
    # ------------------------------------------------------------------

    def _finish(self, path: str, error: Optional[str]) -> None:
        self._pairing = None
        self._set(busy=None, code=None, failed=path if error else None)
        self._refresh()
        self._search()

    def _begin_connect(self, path: str) -> None:
        # One radio does both: a search during a pairing makes it fail.
        self._call(
            self._adapter or "/",
            ADAPTER,
            "StopDiscovery",
            then=lambda _result, _error: self._pair(path),
        )

    def _pair(self, path: str) -> None:
        if any(d.path == path and d.paired for d in self.state.devices):
            self._trust(path)
            return
        self._pairing = path

        def paired(_result: Any, error: Optional[str]) -> None:
            self._set(code=None)
            if error and error != "org.bluez.Error.AlreadyExists":
                self._finish(path, error)
            else:
                self._trust(path)

        self._call(path, DEVICE, "Pair", then=paired, timeout=PAIR_TIMEOUT_MS)

    def _trust(self, path: str) -> None:
        """A trusted keyboard can connect again without a question."""

        def trusted(_result: Any, error: Optional[str]) -> None:
            if error:
                self._finish(path, error)
                return
            self._call(
                path,
                DEVICE,
                "Connect",
                then=lambda _result, error: self._finish(path, error),
                timeout=CONNECT_TIMEOUT_MS,
            )

        self._set_property(path, DEVICE, "Trusted", True, trusted)

    def _begin_disconnect(self, path: str) -> None:
        self._call(
            path,
            DEVICE,
            "Disconnect",
            then=lambda _result, error: self._finish(path, error),
        )

    def _begin_forget(self, path: str) -> None:
        self._call(
            self._adapter or "/",
            ADAPTER,
            "RemoveDevice",
            "o",
            (path,),
            then=lambda _result, error: self._finish(path, error),
        )

    # ------------------------------------------------------------------
    # The agent
    # ------------------------------------------------------------------

    def _on_agent_call(
        self,
        _bus: Any,
        _sender: str,
        _path: str,
        _interface: str,
        method: str,
        parameters: Any,
        invocation: Any,
        *_ignored: Any,
    ) -> None:
        try:
            reply, code = answer_agent(method, parameters.unpack(), self._pairing)
        except AgentRejected:
            logger.warning("Bluetooth: rejected %s", method)
            invocation.return_dbus_error(REJECTED, "Not requested")
            return
        self._set(code=code)
        invocation.return_value(
            None if reply is None else self._glib.Variant(reply[0], reply[1])
        )
