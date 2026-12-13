# The boot firmware partition follows the confirmed generation

**Status: proposed.** Postponed until after the first stable release with the migration from Pi OS. This change touches the boot path of every device, so it needs its own release and hardware checks.

A NixOS generation defines the kernel, the initrd, the kernel device trees and the overlays: extlinux on btrfs names them (`FDTDIR`, `nixos/hardware.nix`). The FAT partition is outside the generations. It holds the boot firmware (`start4.elf`, `fixup4.dat`), `config.txt`, the armstub, U-Boot and the device trees that the firmware gives to U-Boot. Nix builds these files (`firmwareCommands` in `flake.nix`), but only the SD image and the migration write them. `pifinder-uboot-update` is the only service that changes FAT, and it changes only U-Boot. So a fix in `config.txt` or in the firmware does not reach a device in the field.

This is the normal NixOS state on a Raspberry Pi. The nixpkgs SD image writes the firmware partition one time. On a PC, `nixos-rebuild switch` changes the EFI partition in place, and a rollback does not roll back the boot loader. Community Raspberry Pi modules copy the firmware to FAT at each switch, without a safe fallback.

## Decision

- **The FAT payload is a derivation in the system closure** (`pifinder-firmware`, from `firmwareCommands`). Each generation names its FAT files.
- **FAT has two slots,** `slot-a/` and `slot-b/`. Each slot has a full set: firmware, armstub, U-Boot and device trees. `config.txt` selects a slot with `os_prefix`, `start_file`, `fixup_file` and `kernel`. Only `config.txt`, the boot counter files (ADR 0038) and the slots are at the top level.
- **A new payload goes in with the Pi 4 tryboot.** When a confirmed generation has a payload that is different from the active slot, a service writes it to the other slot, checks each file, writes `tryboot.txt` for that slot and reboots with the tryboot flag. The firmware reads `tryboot.txt` for this one boot only. When the watchdog confirms that boot, the service writes `config.txt` for the new slot. When that boot fails, the next power cycle uses the old `config.txt` and the old slot. No card reader is necessary.
- **This replaces `pifinder-uboot-update`.**
- **A rollback keeps the newest confirmed payload.** An older generation boots with newer firmware. The Raspberry Pi firmware supports older kernels, so this is the same as on Pi OS.

## Before the work starts

- Tryboot needs a bootloader EEPROM that supports it (2021 or later). Find the EEPROM version of the field devices, and keep the one-slot update for a device without tryboot.
- The reboot with the tryboot flag goes through the Raspberry Pi kernel to the firmware. Check that it works when U-Boot started the kernel.
- The FAT partition is 256 MB on a new SD image (`sdImage.firmwareSize`) and on a migrated card. The payload uses about 24 MB, mostly firmware for the Pi 2 and 3 and `start*.elf` variants that PiFinder does not use, so two slots fit. SD images from before 3.1.3 have a 30 MB FAT partition: two full slots do not fit there, but two slots for the Pi 4 and CM4 only (about 3 MB each) do.

## Considered options

- **Leave FAT as it is (rejected).** A firmware or `config.txt` fix then needs a new SD card or a card reader on every device.
- **Copy the payload to FAT at each switch, as community modules do (rejected).** A power loss or a bad payload during the copy leaves a device that does not boot.
- **Two slots and tryboot (chosen).** The Raspberry Pi firmware has the fallback built in, so a bad payload costs one power cycle.

## Tests

- A VM test of the payload compare, the slot write and check, and the `config.txt` and `tryboot.txt` files.
- QEMU does not run the Pi 4 bootloader, so tryboot needs a hardware check on a Pi 4 and a CM4: a good payload, a payload that does not boot, and a power loss during the slot write.
