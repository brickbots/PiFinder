# NixOS tests

Each folder tests one part of the NixOS system. The README in the folder
tells how to run the test. The header comment of each test file gives the
details.

## VM tests

These are flake checks. Each one starts small x86_64 NixOS VMs and needs no
sudo. Run one with `nix build -L .#checks.x86_64-linux.<name>`.

| Folder | Check | What it tests |
| --- | --- | --- |
| [ap-security](ap-security/) | `ap-security` | The access point: a random name and passphrase on a new SD image, and the change of both. |
| [app-smoke](app-smoke/) | `app-smoke` | The full app with fake hardware: start, menus, GoTo, stop and restart. |
| [arp-conflict](arp-conflict/) | `arp-conflict` | Another device claims the address of the PiFinder: the route to the local network stays. |
| [camera-switch](camera-switch/) | `camera-switch` | The camera switch selects the correct boot entry for each camera. |
| [card-health](card-health/) | `card-health` | The card health verdict on a real btrfs file system: full, a damaged data block, read-only. |
| [diagnostics](diagnostics/) | `diagnostics` | Diagnostics records go to the device, the FAT partition and the data folder. |
| [file-share](file-share/) | `file-share` | The SMB share: login, no guest access, and each way to change the password. |
| [first-password](first-password/) | `first-password` | The random password of the `pifinder` user on a new SD image. |
| [migration-init](migration-init/) | `migration-init` | The Pi OS initramfs script that converts a card: each fault before the conversion starts Pi OS again, and a power loss at each later step continues to a correct card. |
| [migration-wifi](migration-wifi/) | `migration-wifi`, `migration-wifi-random`, `migration-wifi-sources` | WiFi after the move from Pi OS: the repair of the converted networks, the country and the AP fallback. |
| [packs](packs/) | `packs` | Data packs: download, adoption of kept files, update and delete. |
| [wifi-scan](wifi-scan/) | `wifi-scan` | The WiFi scan for the Network page: before a forced AP, in the grace period, and kept while the AP is up. |
| [stop-log](stop-log/) | `stop-log` | Each shutdown and restart writes a record with its request and the journal. |
| [space-guard](space-guard/) | `space-guard` | The space guard frees space on a full card and keeps the paths in use. |

The folder [common](common/) has the setup that more than one VM test uses.

## End-to-end scripts

These scripts run the real steps on a copy of a card or a store. Some need
sudo and about 40 GB of free space.

| Folder | What it tests | Time |
| --- | --- | --- |
| [delta-e2e](delta-e2e/) | An upgrade from one system to another with deltas, in a test store. | depends on the download |
| [migration-e2e](migration-e2e/) | The full move from a Pi OS 2.6.x card to NixOS, under QEMU raspi4b. | about 3 hours |
| [sd-image-e2e](sd-image-e2e/) | The first boot of a NixOS SD image, under QEMU raspi4b. | about 15 minutes |
| [update-cleanup](update-cleanup/) | `update-cleanup` | The clean-up of old versions at the end of an update, with its progress. |

## Run the full app in a VM

To test a UI change in a VM, copy [app-smoke](app-smoke/) and change its
steps. It runs the app as a service with fake hardware and presses keys
through the web remote.

- The debug camera gives a plate solve a few seconds after the start.
  `GET /api/solution` returns 503 until the first solve.
- Log in with `POST /login` (form field `password`) and keep the cookie.
- Press a key with `POST /key_callback` and the JSON body
  `{"button": "DOWN"}`. The names are in `button_dict` in
  `python/PiFinder/server.py`. `LNG_SQUARE` opens the marking menu.
- Read the screen state with `GET /api/current-selection`. A menu gives
  `current_item`, and an object list also gives `sort_order`.
- To find a crash or a restart, check that `NRestarts` is 0, that `MainPID`
  does not change, and that the journal has no `Traceback`. Read
  `systemctl show -p NRestarts -p MainPID` as `key=value` lines:
  `--value` does not keep the order of the `-p` options.
- With no internet, the comet download logs an error. This is normal.

Hardware checks on a Pi 4 and a rev 4 (CM4) are still necessary. QEMU does
not test the camera, the display, the keypad or the CM4. See
[RELEASE.md](../RELEASE.md#tests).
