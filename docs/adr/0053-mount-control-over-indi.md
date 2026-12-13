# Mount control uses a local indiserver, a pure-Python INDI client and a driver FIFO

**Status: accepted.** Implemented in mrosseel#125. Based on the mount control state machine of brickbots#367.

PiFinder can move a GoTo mount: goto the selected object, sync to the plate solve, move in small steps, and refine the position with a new plate solve. The build is generic: PiFinder does not know which mount a user has. INDI has drivers for most mounts, from OnStep/OnStepX and SkyWatcher to iOptron, Celestron and Meade, so PiFinder talks to the mount through INDI.

## Decision

- **INDI from nixpkgs.** The NixOS image includes core INDI and the 3rd-party mount drivers (eqmod, celestronaux, starbook), with no camera drivers. All parts are in the public binary cache, so nothing compiles on the device.
- **One `indiserver` service with no driver, only while mount control is on.** It runs as `pifinder` with group `dialout` on port 7625, which the firewall opens only with the Mount Network setting. Port 7624 is the PiFinder INDI device for SkySafari. The service runs only while `/var/lib/pifinder/mount/enabled` exists. PiFinder creates or removes that file when the Mount Control setting changes, and starts or stops the service with a sudo rule for exactly these two commands. PiFinder starts the driver of the selected mount by writing `start <driver> -n "<device>"` to `/run/indi/fifo`, and stops it with `stop`. A driver change needs no service restart.
- **The mount list comes from INDI.** PiFinder reads the "Telescopes" group of the INDI driver XML files. The config stores the model label, for example "SAL-33", which is unique.
- **A pure-Python INDI client** (`indi_client.py`) speaks the INDI XML protocol over TCP with the standard library. It finds the telescope device by the `DRIVER_INTERFACE` bit, not by its name.
- **The mount process always runs.** While mount control is off it only waits for a `reload_config` command, which makes it read the settings again and apply them at once.
- **The mount stays safe when PiFinder stops or loses control.** On exit (also on SIGTERM) the mount process stops a continuous move and a slew. The mount keeps tracking. A connect turns off a continuous move that still runs. STOP is sent in every phase, and it runs before the command that runs now. A settings change stops a move first. A lost connection to indiserver or to the driver starts a new connect. A failed stop, goto or sync does not connect again by itself, because a connect unparks the mount and starts tracking.
- **The mount gets JNow coordinates.** Catalog positions and plate solves are J2000. The mount process converts them in one place (`calc_utils.j2000_to_jnow`).
- **REFINE uses only a plate solve whose exposure ended after the mount settled.** It compares that solve with the target, syncs and moves again, and stops after 3 rounds.
- **USB serial contention is solved in the system, not at run time.** ModemManager is off. While mount control is on with a USB connection, PiFinder writes the mount port to `/var/lib/pifinder/mount/usb`. A udev rule keeps gpsd hotplug off the tty with that name or link. A GPS on any other port, also on a CP210x or Prolific bridge, still goes to gpsd.

## Considered options

- **Build INDI from source on the device (rejected).** brickbots#367 did this. It takes 30 to 60 minutes, stops PiFinder during the build and runs `apt upgrade`.
- **`pyindi-client` (rejected).** It is a SWIG binding to the C++ library. It must compile on the device, CI needs a PPA and `swig`, and nixpkgs does not have it. PiFinder uses only a few INDI operations, and about 550 lines of Python do them.
- **`indiwebmanager` (rejected).** It is a FastAPI service, installed from a fork branch, that starts `indiserver`. The FIFO of `indiserver` does the same job. In #367, turning mount control on or off also rebooted the device.
- **Direct LX200/NexStar serial code, no INDI (rejected).** Two protocols cover many mounts, but not all. INDI covers OnStepX and many others, and it keeps a later path open to KStars and NINA (`indi_alpaca_server`).
- **A sudo helper that takes a port from gpsd (rejected).** It worked, but gpsd still opened the port first at boot and probed the mount controller at several baud rates. It also added a root command for the pifinder user. The fixed udev rule has no race and adds no privilege.
- **Restart PiFinder after a settings change (rejected).** It was the first version. The reload command applies the change at once.

## Consequences

- With a USB mount and a USB GPS on two generic bridges, the port numbers (`ttyUSB0`, `ttyUSB1`) can change between plug-ins. The user then selects the `/dev/serial/by-id` link of the mount. After a change of the mount port or of mount control, a device that is already plugged in needs a replug, and PiFinder tells the user.
- With mount control off, the image has INDI (about 65 MiB) but runs no INDI process.
- `indiserver` binds a local socket with a fixed default name, so only one runs per machine. The tests start theirs with a private socket (`-u`).
- The tests run against the device's INDI (`nix shell .#indi`, from `nixos/pkgs/indi.nix`). Other INDI versions differ: in INDI 2.2.4 the telescope simulator syncs through the alignment subsystem.
- The closed-loop sky simulator (`--sky-sim`, `sky_sim.py`) makes plate solves from the mount position with a pointing error, so goto, refine and sync can be tested with no sky. It replaces the solver output in the integrator, as a telemetry replay does.
- PiFinder does not change a pointing model: neither the one inside the mount controller (for example OnStepX) nor the INDI alignment subsystem. Some drivers, for example the AZ-GTi driver and the newer telescope simulator, do a sync through the alignment subsystem, so turning it off breaks the sync. A controller pointing model can disagree with the plate solve; REFINE corrects small errors.
- WiFi mounts use the driver's TCP connection. An empty host or port keeps the driver default, for example UDP 11880 on the AZ-GTi driver.
- INDI applies `TELESCOPE_TRACK_RATE` only in the `TRACK_CUSTOM` track mode. Drift compensation sets that mode first, and a new goto goes back to sidereal. A mount without custom tracking keeps sidereal tracking and skips drift compensation.
- After a sync, the driver confirms with a position update in state Ok, and that reply can come after the next goto was sent. A slew therefore ends only after the driver reported Busy for it, or after 3 s.
- The keypad scanner sends hold events for the arrows (`keypad.HoldTracker`): HOLD_<arrow> after 0.4 s and HOLD_END after the release key. The mount page moves the mount with INDI `TELESCOPE_MOTION_NS/WE` while an arrow is held, and stops at HOLD_END, at any other command, when the page closes, or after 30 s. INDI drivers move an alt-az mount with these switches in altitude and azimuth, not in sky directions, so on an alt-az mount (`TELESCOPE_MOUNT_TYPE` ALTAZ, or "Alt-Az" in the model label) a held arrow makes one step. Other screens ignore the hold events. A USB keyboard and the web keypad send releases only, so they make steps, not continuous moves.
- Presets live in the config (`mount_control_presets`). A user preset with the name of a built-in preset overrides it.
