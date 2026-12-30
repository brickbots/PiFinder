---
name: pifinder-remote
description: >-
  Run the PiFinder app headlessly and drive it like a user — launch it with no
  pygame window or physical display, send keypad presses to navigate menus,
  capture the screen as a PNG, read live state (plate solve, location,
  IMU, SQM), and stop it cleanly. Use this whenever a task needs the running
  PiFinder UI rather than its code: starting or stopping the app, navigating
  menus or pressing keys, taking screenshots, checking what the screen or the
  solver shows, reproducing a UI bug, or verifying a UI-affecting change.
---

# Driving PiFinder headlessly

PiFinder normally renders to a physical OLED/LCD (or a pygame emulator window)
and is driven by a hardware keypad. This skill runs it in a **headless** mode —
no pygame, no SDL window, no hardware — while still rendering every frame, and
drives it entirely over PiFinder's HTTP API. That lets you launch the app,
navigate its menus, see exactly what's on screen, read its live state, and shut
it down, all from the command line.

Everything goes through one helper: **`scripts/pf_remote.py`** (Python standard
library only, so any `python3` runs it). Run it inside the flake dev shell
(`nix develop` at the repo root, see CLAUDE.md). `launch` prefers a venv in
the checkout (`python/venv`, `python/.venv`, `.venv` or `venv`). The dev shell
makes none, so `launch` runs PiFinder with the interpreter that runs the
script: the dev shell Python. Delete an old venv that is still in the
checkout. `cedar-detect-server` comes from the dev shell `PATH`.
Run `python3 <skill>/scripts/pf_remote.py -h` for the full command list.

## The loop

```bash
S=.claude/skills/pifinder-remote/scripts/pf_remote.py   # adjust path as needed

python3 $S launch            # start cedar + headless PiFinder (rev4, 176x176), wait for API
python3 $S launch -fb        # ...with the rev4 battery icon + a simulated discharge
python3 $S launch --display headless   # the 128x128 v3/v2.5 panel instead
python3 $S screen -o /tmp/pf.png   # capture the current screen as PNG
python3 $S key DOWN DOWN RIGHT     # send keypad presses, in order
python3 $S status            # aggregated live state as JSON
python3 $S stop              # graceful shutdown, then guaranteed teardown
```

After `launch` succeeds, the other commands find the running instance (URL +
PIDs) from a small state file in the temp dir — you don't need to pass the URL.
**Read the PNG that `screen` writes** (use the Read tool on the path it prints)
to see the UI; that is how you "look at" PiFinder.

## Commands

| Command | What it does |
|---|---|
| `launch` | Starts `cedar-detect-server` then PiFinder headless (`-fh --camera debug --keyboard none --display headless_176 -x`), in its own process group, and waits until `/api/status` answers. Records state for the other commands. `--display {headless_176,headless,headless_320}` picks the panel — **default `headless_176`**, rev4's 176×176; `headless` is the 128×128 panel on v3/v2.5. `-fb`/`--fakebattery` adds the rev4 battery monitor: the title-bar battery icon plus a full simulated discharge (low-battery warnings, blind-floor shutdown). |
| `screen [-o PATH]` | Saves `GET /api/screen` (the live display) as a PNG and prints the path. 176×176 by default, 128×128 under `--display headless`. |
| `key BTN [BTN ...]` | POSTs each button to `/api/key` in order (default 0.4s apart, `--delay` to change). |
| `status` / `solution` / `location` | Pretty-prints `GET /api/status` / `/api/solution` / `/api/location`. |
| `get PATH` | GETs any other endpoint, e.g. `get /api/imu`, `get /api/sqm`. |
| `stop` | Best-effort graceful `/api/stop`, then escalates to SIGTERM/SIGKILL on the process group so nothing is orphaned. |
| `kill` | Skips the graceful step; force-kills the recorded process groups (recovery). |
| `logs [-n N]` | Tails the captured PiFinder and cedar startup logs (first place to look if `launch` fails). |
| `ready` | Polls until the API answers; useful after a manual launch. |

`/api/key`, `/api/stop` and `/api/camera/*` need the Web UI login. `key` and `stop` log in on the first 401 with `PIFINDER_PASSWORD` (default `solveit`; a device with a new SD image has its own password, see Start > Connect, then RIGHT); a headless dev run accepts any password.

## Keypad buttons

PiFinder has a small keypad. Pass these names to `key` (case-sensitive), or a
raw integer keycode:

- Directions / actions: `UP` `DOWN` `LEFT` `RIGHT` `PLUS` `MINUS` `SQUARE`
- Long press (held): `LNG_LEFT` `LNG_UP` `LNG_DOWN` `LNG_RIGHT` `LNG_SQUARE`
- Alt (function) variants: `ALT_UP` `ALT_DOWN` `ALT_LEFT` `ALT_RIGHT` `ALT_PLUS` `ALT_MINUS` `ALT_SQUARE` `ALT_0`
- Number keys: pass the digit as an integer, e.g. `key 1 2 3`

Navigation model: `RIGHT` (or `SQUARE`) generally drills into the highlighted
item, `LEFT` goes back, `UP`/`DOWN` move the selection, `LNG_LEFT` returns to
the top menu. After any input, take a fresh `screen` to confirm what happened —
the screen is the ground truth, menu order changes between versions.

## How it works (and why stop is built this way)

- **Headless rendering.** The launch passes `--display headless_176`, which
  selects the in-memory `DisplayHeadless176` driver (`python/PiFinder/displays.py`,
  backed by `luma.core.device.dummy`). It renders at 176×176 with rev4's
  `Layout176` font and spacing profile, so what you capture matches the real
  rev4 panel rather than merely being scaled up. `--display headless` gives the
  128×128 `DisplayHeadless` used by v3/v2.5. The UI render loop already calls
  `shared_state.set_screen()` beside every hardware draw, so the current frame
  is always available at `GET /api/screen` regardless of display driver. No
  pygame/SDL/X is needed.
- **Input.** `--keyboard none` runs a no-op keyboard process; `POST /api/key`
  injects into the same `keyboard_queue` the main loop reads, so menu
  navigation behaves exactly as with the real keypad.
- **Solving works headless.** With `--camera debug`, PiFinder cycles through
  sample frames and `cedar-detect-server` + the solver produce real plate
  solves, so `status`/`solution` return live RA/Dec/constellation.
- **Stopping is deliberately two-stage.** PiFinder is multi-process; its workers
  run bare `while True` loops, aren't daemonized, and don't watch a stop flag.
  Clean shutdown depends on `SIGINT` reaching the whole process group at once
  (what a terminal Ctrl-C does). `POST /api/stop` does that from inside the app.
  The main process then runs its shutdown and ends after about a second, and
  `stop` prints `pifinder group: already gone`. `launch` starts PiFinder in its
  **own session/process group, isolated from the launcher**, and `stop`
  escalates with `SIGTERM`→`SIGKILL` on that group after a short grace period
  if a process still runs. `stop` returns as soon as the process is actually
  gone, so no process is left even when the graceful path stalls.
- **Use a short `TMPDIR`, the same one for each command.** `launch` and the
  other commands find the run from a state file in the temp dir, and the
  multiprocessing sockets of PiFinder are in that dir too. `nix develop` sets
  a new `TMPDIR` for each shell, so a later command does not find the state
  file of `launch`. Run each command as
  `nix develop -c env TMPDIR=/tmp/pf HOME=... python3 $S <command>` with one
  short dir: a socket path must be shorter than 108 characters.

## Running in a git worktree

A fresh worktree needs no copy step. `astro_data/hip_main.dat` and
`astro_data/pifinder_objects.db` are tracked files. The solver (`cedar-solve`)
is a uv dependency, not a submodule. Start `nix develop` in the worktree, then
run `pf_remote.py` from it. `--repo PATH` runs PiFinder from another checkout
instead, with the Python of the current shell.

## When startup fails

`launch` waits up to `--timeout` seconds (default 90) for the API. The **first**
launch in a fresh checkout rebuilds the catalog cache (~90s, one time); later
launches come up in a few seconds. If it times out:

1. `python3 $S logs` — read the PiFinder/cedar startup logs.
2. Confirm that you run `pf_remote.py` inside the dev shell (`nix develop`).
   Outside it, the PiFinder imports and `cedar-detect-server` are missing.
   `launch` takes `cedar-detect-server` from the dev shell `PATH`. A
   `cedar-detect-server*` file in `bin/` takes priority, and the repo has none.
3. The API binds port 80 when it can, else 8080; `launch` probes both and
   records the winner. Pass `--base-url http://host:port` to override.
4. If a previous run left something behind, `python3 $S kill` clears it.

## Notes

- Repo location is auto-detected (this skill lives under the repo). Override
  with `--repo /path/to/PiFinder` or the `PIFINDER_REPO` env var.
- This skill requires two small pieces of in-repo support that ship with it:
  the `headless` display driver and the `POST /api/stop` endpoint
  (`python/PiFinder/api_extensions.py`). They're already in this branch.
- The screen is 176×176 (rev4's panel, the default) or 128×128 under
  `--display headless`, and is rendered mostly in the red channel (PiFinder's
  night-vision palette); that's expected, not a rendering bug.
- Plain `-fh` emulates **rev3**: no battery process and no title-bar battery
  icon. Add `-fb` when the shot or check involves the battery.
