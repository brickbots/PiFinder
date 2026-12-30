# Card health comes from the kernel counters

An SD card can get errors: it wears out, or the power stops during a write. The device shows nothing about this. The user sees only a later effect, such as an update that fails or an app that does not start. A scrub finds all damage, but it reads the full card. On a Raspberry Pi that takes minutes and makes the app slow during that time.

btrfs already counts the errors that it finds during normal operation. The kernel shows these counters as files in `/sys/fs/btrfs/<UUID>/devinfo/<devid>/error_stats` (kernel 5.14 and later). They are the counters of `btrfs device stats`.

## Decision

- **Card health is one verdict from values that the kernel already has.** `PiFinder/card_health.py` reads `/proc/self/mountinfo` and `/sys/fs/btrfs/<UUID>/`, and it calls `statvfs`. It starts no read and no write on the card.
- **The verdict has four values:**

  | Verdict | Cause |
  |---|---|
  | `FAULT` | A corruption or generation error counter is not 0, or the root is read-only. |
  | `WARN` | A write, read or flush error counter is not 0, or the free space is below 256 MiB (the limit of the space guard). |
  | `OK` | None of these, and the kernel shows the counters. |
  | `--` | None of these, and there are no counters: the root is not btrfs (a card before the migration, a development computer). |

- **Corruption and generation errors are a `FAULT` because they show damaged data on the card.** A write, read or flush error shows a transfer that failed. A bad contact or a power fault can also cause it, so it is a `WARN`.
- **A read-only root is a `FAULT`.** btrfs makes the file system read-only after a serious error. The device cannot save data or update in that state.
- **The Status screen shows three rows:** `CARD` (the verdict, with `RO` for a read-only card), `CARD ERR` (the counters that are not 0) and `CARD FREE` (the free space). It reads the values each 10 seconds.
- **`card_health.report()` gives the same data as text for a person.** The first line has the verdict and its causes. `python -m PiFinder.card_health` prints it.
- **The kernel messages are optional and do not change the verdict.** `kernel_errors()` gets the BTRFS error messages of this boot from `journalctl`. That starts a process, so the Status screen does not use it. The journal is in memory (`Storage=volatile`), so this also starts no read on the card. The Status screen and the report thus always give the same verdict.
- **The module uses only the standard library and never raises.** A service that runs as root can import it.
- **`read()` uses the root by default and accepts another mount point.** The card is always the root file system. The VM test `nixos/tests/card-health` uses the mount point of a second disk, where it can damage a data block.

## Considered options

- **A scrub on a timer (rejected).** It finds all damage, but it reads the full card while the user observes, and the device often runs on a battery.
- **Call `btrfs device stats` (rejected).** It gives the same counters, but it starts a process for each read. The files in sysfs need no process and no special rights.
- **Use the kernel messages for the verdict (rejected).** The messages are gone after a restart. The counters are on the card and stay.

## Consequences

- `OK` does not prove that the card is good. The counters show only the errors that the kernel found in data that it read or wrote. Damage in data that nothing reads stays hidden.
- A counter stays above 0 after the cause is gone, until `btrfs device stats -z /` sets it to 0. One old error thus keeps the verdict at `WARN` or `FAULT`.
- A card that is still ext4 gets no verdict. It gets `FAULT` only when it is read-only and `WARN` only when it is almost full.
- The 256 MiB limit is in two places: `LOW_FREE_BYTES` in the module and `lowSpaceBytes` in `nixos/services.nix`.
