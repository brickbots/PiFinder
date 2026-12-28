# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Branch Model

- **`main`** is the integration / development branch. **All PRs target `main`.**
- **`release`** is the production branch — code is promoted from `main` to `release` as part of a release cut. Do not open PRs directly against `release`.
- Feature branches: branch off `main` and PR back to `main`.

Note: the auto-detected "Main branch" shown in the Claude Code env block may currently read `release` (because the GitHub default branch points there). Disregard that — the rule above is authoritative for this repo.

### Agent worktrees

Worktrees must be rooted on **`main`**. The harness's `fresh` base resolves to this clone's `origin/HEAD`, which may point at `release` (the GitHub default) — in which case `EnterWorktree` lands on `release`, not `main`. CLAUDE.md cannot change this; it is decided by the harness before any instruction here is read.

After `EnterWorktree`, **verify the base before making changes**: if `git merge-base HEAD origin/main` does not equal `origin/main`'s tip, the worktree is on the wrong branch — run `git reset --hard origin/main` and proceed from there.

Maintainers can make `fresh` root on `main` automatically per clone (without changing GitHub's default branch) by repointing the local default-branch pointer:

```bash
git remote set-head origin main
```

**No tetra3 submodule on this branch.** Unlike upstream `main`, the solver
(`cedar-solve`/Tetra3) is an ordinary uv dependency (pinned git rev in
`python/pyproject.toml`), so worktrees need no `git submodule` step. A new
rev needs `uv lock` and a new source hash in `nixos/pkgs/cedar-solve-src.nix`
(that file gives the procedure).

## Development Commands

**This branch uses uv2nix (pyproject.toml + uv.lock), not nox/requirements*.txt.**
All Python tooling comes from the flake dev shell (`nix develop`, or direnv with
the repo's `.envrc`). The shell is built from `python/uv.lock`, the same Nix
environment as the PiFinder service. Do not run `uv sync`: it builds a separate
`.venv` of manylinux wheels, and on NixOS those fail to load `libstdc++`.

`python/scripts/check.sh` runs every check. It enters the dev shell by itself
when needed. CI (`.github/workflows/nox.yml`, which keeps the upstream "nox"
check name) and the pre-commit hooks call this script, so local runs and CI
run the same commands with the same tools.

```bash
cd python/
scripts/check.sh              # all checks: lint, types, smoke, unit, integration
scripts/check.sh lint         # ruff check + ruff format --check
scripts/check.sh format       # ruff format (writes the files)
scripts/check.sh types        # mypy PiFinder
scripts/check.sh unit         # pytest -m unit (also: smoke, integration)
scripts/check.sh indi         # mount tests with the device's INDI (not in "all")
```

The integration stage skips the web tests, which need Selenium and a running
PiFinder. The pytest stages run with an empty temporary HOME, as on a CI
runner, so they never see your `~/PiFinder_data`. Ruff is pinned in the uv
`dev` group (0.4.8, the pin of upstream main's noxfile). To change a
dependency, edit `pyproject.toml` and run `uv lock` inside the dev shell. The shell sets `UV_NO_SYNC` and `UV_PROJECT_ENVIRONMENT`
so `uv` uses the Nix environment and never creates `.venv`.

**Running the application:** use `run-dev.sh` from the repository root, on
macOS, Linux and in WSL2. It is the only supported way to start PiFinder on a
development computer.

```bash
./run-dev.sh                 # -fh --camera debug --keyboard local -x
./run-dev.sh --lang de       # extra PiFinder.main options come last and win
```

On Windows, `.\run-dev.ps1` starts `run-dev.sh` in WSL2 (the checkout must be
in the WSL home folder). The script enters the Nix dev shell (`shell.nix`),
starts `cedar-detect-server -p 50551` from that shell, then PiFinder. It
refuses to start when ports 50551, 80, 8080 or 4030 are in use, and Ctrl+C or
closing the window stops every process it started. Do not start PiFinder with
`uv run` or with a cedar-detect binary from another folder: `bin/` holds only
the license.

**Testing without a sky (sky simulator):** to test mount control (INDI GoTo,
sync, refine), push-to screens or anything that needs a position, use the sky
simulator. It replaces the plate solves with solves from a model, and can
follow the INDI telescope simulator as the mount:

```bash
python/scripts/sky_sim.sh --mount --sky-sim clouds   # PiFinder + indiserver, web on :8080
```

Drive and check it over HTTP (login once, password `solveit`): start tours and
scenarios, send a GoTo, read the mount phase and the pointing from
`/dev/skysim/api/state`, press keys with `/api/key`, take the screen with
`/api/screen`. Reference: `docs/source/api.rst` ("Sky simulator"). Guide:
`docs/source/dev_guide.rst` ("Simulating the sky"). Built-in tours and
scenarios are `.pifinder` files in `sky_sim/`.

**Merge conflicts in `python/locale`:** do not resolve the `.po` and `.mo`
files by hand. Run `python scripts/merge_translations.py` from `python/` (in
the dev shell). It keeps the messages of both sides and compiles the `.mo`
files, and removes a message that a merge gave twice without a conflict.
Run it after each merge that changes `python/locale`, also with no
conflict. Then run the unit tests: `tests/test_i18n_catalogs.py` and
`tests/test_merge_translations.py` check the catalogs.

## Reference Documentation

Before working in an area of the codebase, check whether it has reference docs:

- **`CONTEXT-MAP.md`** (repo root) — index of bounded contexts and how they relate. Start here for any cross-context question.
- **`docs/ax/<area>/CONTEXT.md`** — canonical glossary for each context (Catalog, Positioning, SQM…). These define the project's vocabulary: what each domain term means, which words to avoid, and how related concepts compose. **Use these terms when reading, writing, and discussing code.**
- **`docs/ax/<area>.md`** — architecture deep-dives (data flow, lifecycle, gotchas) alongside each CONTEXT.md.
- **`docs/adr/NNNN-*.md`** — short architecture-decision records capturing the *why* behind non-obvious or hard-to-reverse choices.

When a `CONTEXT.md` defines a term, prefer that term over synonyms in code comments, commit messages, and PR descriptions. If you encounter language in code or chat that conflicts with a CONTEXT.md, flag it.

## Architecture Overview

**Multi-Process Design:** PiFinder uses a process-based architecture where each major subsystem runs in its own process, communicating via queues and shared state objects:

- **Main Process** (`main.py` and the `PiFinder.app` package, ADR 0059) - UI event loop, menu system, user interaction. `main.py` reads the options and the log setup, `app/hardware.py` selects the hardware, `app/processes.py` holds the table of the child processes, and `app/app.py` runs the loop with the handlers of `app/handlers/`
- **Camera Process** - Image capture from various camera types (Pi, debug)
- **Solver Process** - Plate solving using Tetra3/Cedar libraries for star pattern recognition
- **GPS Process** - Location/time via GPSD or UBlox direct interface
- **IMU Process** - Motion tracking with BNO055 sensor
- **Integrator Process** - Combines solver + IMU data for real-time positioning
- **Web Server Process** - Web interface and SkySafari integration as a telescope 
- **Position Server Process** - External protocol support

**State Management:**
- `SharedStateObj` - Process-shared state using multiprocessing managers
- `UIState` - UI-specific state management

**Database Layer:**
- SQLite backend (`astro_data/pifinder_objects.db`)
- `ObjectsDatabase` - Astronomical catalog management (NGC, Messier, etc.)
- `ObservationsDatabase` - Session logging and observation tracking
- Modular catalog import system supporting multiple astronomical databases

**Hardware Abstraction:**
- Camera interface supporting IMX296 (global shutter), IMX290/462, HQ cameras
- Display system for SSD1351 OLED and ST7789 LCD with night vision preservation using red channel only
- Hardware keypad with PWM brightness control
- GPS integration via GPSD or direct UBlox protocol
- IMU sensor integration for motion detection and telescope orientation

## Key Directories

- `python/PiFinder/` - Core application modules
- `python/PiFinder/ui/` - User interface components (menus, screens, charts)
- `python/PiFinder/db/` - Database abstraction layer
- `astro_data/` - Astronomical catalogs and object databases
- `python/tests/` - Test suite (smoke, unit, integration markers)
- `case/` - 3D printable enclosure files
- `docs/` - Documentation and build guides

## Configuration

**Config Files:**
- `default_config.json` - System defaults
- `~/PiFinder_data/config.json` - User settings
- Equipment profiles for telescopes and eyepieces
- Display, camera, GPS, and solver parameters

**Hardware Configuration:**
- Camera selection: Pi Camera, debug mode, no camera
- Display type: OLED vs LCD with brightness/orientation settings
- Input method: hardware keypad, local keyboard, web interface
- GPS receiver: GPSD daemon vs direct UBlox protocol

## Testing Strategy

Tests use pytest with custom markers for different test types. The smoke tests provide quick validation while unit tests cover isolated functionality. Integration tests validate end-to-end workflows including the multi-process architecture.

**Key test areas:**
- Calculation utilities and coordinate transformations
- Catalog data validation and import processes
- Menu structure and navigation logic
- Multi-process logging and communication
- Hardware interface abstractions
- Website testing

### Website testing setup

**Testing Framework:** Uses Selenium WebDriver with Pytest for automated browser testing of the web interface

**Infrastructure Requirements:**
- Dev shell `nix develop .#web`: the default dev shell plus Chromium and chromedriver from the pinned nixpkgs. It sets `CHROME_BINARY`. The web test workflow uses it.
- Selenium Grid server at localhost:4444 (configurable via SELENIUM_GRID_URL environment variable). 
  This server is started outside of the test code, for maximum flexibility
- Chrome browser in headless mode for test execution
- Tests automatically skip if Selenium Grid is unavailable

**Test Coverage Areas:**
- **Web Interface** (`test_web_interface.py`): Basic page loading, image display, status table elements (Mode, coordinates, software version)
- **Location Management** (`test_web_locations.py`): Location CRUD operations, DMS coordinate entry, default switching, GPS integration via remote interface
- **Network Configuration** (`test_web_network.py`): WiFi settings form validation, network management, restart flows, modal dialogs
- **Remote Control** (`test_web_remote.py`): Authentication, virtual keypad, menu navigation, marking menus, API endpoint validation
- **Equipment Management** (`test_web_equipment.py`): Telescope and eyepiece CRUD operations, active equipment selection, form validation
- **Observation Tracking** (`test_web_observations.py`): Session list display, observation counters, detail pages, TSV export functionality

**Authentication:** All protected pages use default password "solveit"

**Responsive Testing:** Tests run on both desktop (1920x1080) and mobile (375x667) viewports

**API Integration:** Extensive use of `/api/current-selection` endpoint to validate UI state changes and ensure web interface accurately reflects PiFinder's internal state

**Helper Utilities:** Shared utilities in `web_test_utils.py` for login flows, key simulation, and state validation with recursive dictionary comparison

## Code Quality

- **Linting:** Ruff with a Python 3.13 target (`python/pyproject.toml`), Black-compatible formatting
- **Type Checking:** MyPy with gradual typing adoption
- **Code Style:** 88-character line length, double quotes, space indentation
- **Comments:** describe what the code does now, not how it changed. No "previously / no longer / used to / moved from" — history lives in git/jj, not in comments.
- **No position in the log:** users share the log and the diagnostics records. Log a GPS message or a location with `PiFinder/location_log.py`: `quality()` for the state and the accuracy, `log_position()` for the position (it goes to `location.log`). The altitude and the azimuth of a target also give the position. `without_site()` removes the site from the text of a mount driver. This applies to `print` and `console.write` too, because they go to the system journal.
- **I18n Support:** Babel integration for multi-language UI

## NixOS Development

**CRITICAL: Never run `nix build` or `nix eval` on Pi 4 targets.** The Pi 4 lacks sufficient resources and will hang/crash. Always build on pi5.local (GitHub Actions runner), push to Attic, then trigger the upgrade service:
```bash
# Build on pi5
ssh pi5.local 'nix build --no-link --print-out-paths github:mrosseel/PiFinder/nixos#nixosConfigurations.pifinder.config.system.build.toplevel'
# Push to Attic (so Pi can download signed paths)
ssh pi5.local 'attic push pifinder:pifinder <store-path>'
# Trigger upgrade on target Pi (downloads from Attic, activates, reboots)
ssh pifinder@<target-ip> 'echo "<store-path>" > /run/pifinder/upgrade-ref && sudo systemctl start --no-block pifinder-upgrade.service'
# Monitor progress
ssh pifinder@<target-ip> 'cat /run/pifinder/upgrade-status'
```

**Netboot deployment (dev Pi on proxnix NFS):**
```bash
./deploy-image-to-nfs.sh    # Build and deploy to NFS
```

**Power control (Shelly plug via Home Assistant):**
```bash
~/.local/bin/pifinder-power-off.sh   # Turn off PiFinder
~/.local/bin/pifinder-power-on.sh    # Turn on PiFinder
```

**Check Pi status:**
```bash
ssh pifinder@192.168.5.146           # SSH to netboot Pi
systemctl status pifinder            # Check service status
journalctl -u pifinder -f            # Follow service logs
```
