# Bluetooth keyboards, remotes, headsets and speakers

Users want to connect a Bluetooth keyboard or remote. Headsets and speakers are for future functions: the app does not play or record sound through them yet.

## The fault that stopped Bluetooth

The Bluetooth chip of the Pi 4B and the CM4 is on UART0 with flow control (GPIO30-33). The kernel device tree gives UART0 only TXD and RXD, and leaves `bt_pins` as a placeholder that the Pi firmware fills in. U-Boot loads the device tree of the generation from the card and copies only some properties from the firmware. `bt_pins` is not one of them. CTS and RTS then stay inputs, the port waits for CTS, and each command to the chip times out (`command 0xfc18 tx timeout`).

## Decision

- **An overlay sets GPIO30 and GPIO31 to CTS0 and RTS0** (`bluetoothUartDtbo` in `nixos/hardware.nix`), for both boards.
- **BlueZ manages the devices. The app talks to it over D-Bus** (`PiFinder/bluetooth.py`) through Gio, in a thread with its own GLib context. The default context belongs to the NetworkManager client.
- **Bluetooth is off by default, and off means no power.** When the adapter is only down (`Powered = false`), the driver keeps the power line of the chip (`BT_ON`) high. So the driver `hci_uart` does not load at boot, and `pifinder-bluetooth.service` loads and unloads it. The app starts that unit for the setting `bluetooth`. BlueZ and BlueALSA start only when the adapter appears.
- **A pairing is only possible while Settings > Bluetooth > Devices is open.** The screen owns the D-Bus connection with the agent and the search. When it closes, BlueZ removes both. The agent answers only for the device that the user chose. The PiFinder is never discoverable.
- **The list shows only input and audio devices.** A search finds many phones, sensors and beacons.
- **The keys come through libinput, as for a USB keyboard** (`PiFinder/external_keyboard.py`). They act as the keypad keys: long press, repeat, and SQUARE with another key.
- **BlueALSA gives the sound of headsets and speakers** as the ALSA device `bluealsa`. It is a small system service. PipeWire needs a user session, which this device does not have. BlueALSA also routes the microphone sound of the Broadcom chip to the serial port.

## Consequences

- A paired keyboard connects again after a restart when Bluetooth is on.
- The pairing keys are in `/var/lib/bluetooth`. They are not in the user backup.
- The speakers and the microphone of a headset work at the same time only in the call mode (HFP), with the sound quality of a telephone. The mode with good sound (A2DP) has no microphone.
