# Mount

The Mount context moves a GoTo telescope mount through INDI: it starts the driver of the selected **mount model** in the local `indiserver`, connects the mount, and runs the **mount phases** (goto, refine, tracking). It runs as the **mount process**, which holds `shared_state` and reads the plate solve from it. See [ADR 0053](../../adr/0053-mount-control-over-indi.md).

The code is in `python/PiFinder/mount_client/`, the tests are in `python/tests/mount_client/`. The servers that make PiFinder look like a telescope to planetarium apps (LX200 and the INDI device) are in `python/PiFinder/telescope_server/`.

## Language

**Mount process**:
The `multiprocessing.Process` named `"MountControl"` that the main process starts at every boot (process table in `PiFinder/app/processes.py`) (`mount_client.control_indi.run`). It is idle while mount control is off. It receives commands on `command_queues["mountcontrol"]` and sends screen messages on `console_queue`.
_Avoid_: mount thread, mount service (the service is `indiserver`).

**Mount model**:
One `<device>` of the "Telescopes" group in the INDI driver XML files: a unique **label** (what the config stores, for example "SAL-33"), a manufacturer, the **driver** binary and the device name. Several models can share one driver; the SAL-33 uses `indi_lx200_OnStep`.
_Avoid_: mount type (that is Alt/Az or EQ, from `mount_type`), driver (the binary only).

**Mount Type**:
How the telescope stands: Alt/Az or Equatorial. One setting for the whole PiFinder (`mount_type`, "Alt/Az" or "EQ"): the Push-To numbers, the driver and the gotos use it. In code, `MountSettings.setup` holds it as `altaz` or `equatorial`. The user must answer after each selection of a mount (`mount_type_answered`). Without an answer `setup` is empty and the mount process does not connect. It is the only source for `is_altaz`, and it selects the driver of a SkyWatcher mount (`indi_drivers.model_for_setup`). See [ADR 0069](../../adr/0069-the-user-tells-the-mount-setup.md) and [ADR 0071](../../adr/0071-one-mount-type-in-equipment.md).
_Avoid_: mount setup, Push-To axes, mount mode, mount kind. The `mount_type` of a telescope record is not used.

**Mount Control**:
The switch (`mount_control`) that is on when PiFinder drives the mount. It does not tell if the mount has motors.
_Avoid_: motors, motor control.

**Goto guard**:
`goto_guard.GotoGuard`. It stops a refine or a build when the mount goes to a wrong place: more than 10° from the target, or more than 1° farther away after a refine round. The first slew after a connect is free.

**Driver FIFO**:
`/run/indi/fifo`. PiFinder writes `start <driver> -n "<device>"` and `stop ...` lines to it, and `indiserver` starts or stops the driver. PiFinder records the running driver in `/run/indi/running-driver`.

**Connection**:
`usb` (the driver's serial port and baud rate) or `wifi` (the driver's TCP connection with `host:port`). An empty host or port keeps the driver's own value.
_Avoid_: port (for WiFi, say address).

**Mount settings**:
`mount_client.settings.MountSettings`: on/off, model, connection, port, baud, address, minimum altitude, limit override, keep centred, tracking, sync. The config holds them as `mount_control*` options. A `reload_config` command makes the mount process apply changed settings at once.

**Preset**:
A named mount setup (model, connection, port, baud, address) that does not change on/off. Built-in presets cover common defaults. A user preset with the same name (case-insensitive) overrides a built-in one.

**Mount phase**:
`MountControlPhases`: `MOUNT_UNKNOWN` (off or init failed), `MOUNT_INIT_TELESCOPE`, `MOUNT_TRACKING`, `MOUNT_STOPPED`, `MOUNT_TARGET_ACQUISITION_MOVE` (slewing), `MOUNT_TARGET_ACQUISITION_REFINE`, `MOUNT_DRIFT_COMPENSATION`.

**Goto / sync / refine**:
**Goto** sends the target and the mount slews and tracks. **Sync** tells the mount where it points, from the last plate solve. PiFinder syncs by itself once after a connect, and before a goto with a fresh solve. **Refine** waits for a plate solve whose exposure ended after the mount settled, syncs to it and goes to the target again, at most 3 rounds, until the solve is within 0.01°. All three syncs go through `align`.

**Sync setting / pointing offset**:
`sync` (`mount_control_sync`, default on). Off, or with a driver that has no sync (ServoCat): PiFinder never sends a sync to the mount, so a pointing model in the mount (for example TPoint in TheSkyX) does not change. Each `align` sets the **pointing offset** instead: the mount position minus the plate solve (`_pointing_offset`, RA and Dec degrees, RA wrapped to ±180°). A goto and a refine round send the target plus the offset (`to_mount`). The status position, the distance to the target and the altitude checks use the sky position: the mount position minus the offset (`pointing`, `to_sky`). The SYNC command sets the offset, with the mount message "Offset set"; without a mount position it warns "No mount position". A connect sends no sync and starts with a zero offset. A follow starts with the offset (`_follow_offset` is solve minus mount). A change of the setting applies at once (a live field): the offset goes back to zero, keep centred ends, and the next plate solve syncs or sets the offset, as after a connect (`sync_setting_changed`). `MountInfo.pointing_offset` has the offset with the setting off, and the status page shows it as "Offset RA" and "Offset Dec". The offset is one shift in RA and Dec, so it is correct only near the place of its solve: a goto far away can end off centre, and its refine rounds set a new offset.

**Point model**:
`pointing_model` (`mount_control_pointing_model`, `off` by default, a live field). With `pifinder`, PiFinder corrects each goto with a **pointing model** (`pointing_model.py`): the two index errors, the tilt of the primary axis, the cone error, the error between the axes and a fixed declination shift, in the frame of the mount axes (azimuth/altitude or hour angle/declination). `sync_enabled` is then False. An alt-az mount gets one **zero point sync** (`_sync_zero_points`) when the zero points of the model are more than 1° off, and one more only when they change by more than 5° (a restart of the mount): the mount calculates its track rates from its position, and the learner moves by the same angle (`shift_zero_points`). `to_mount` and `to_sky` use the model when `_active_model` returns one, else the pointing offset. The `build_model` command starts the phase `MOUNT_MODEL_BUILD`: it goes to six places at three altitudes and takes one plate solve at each. The fit of the points up to then aims the next goto, so wrong zero points of the mount do no harm. The model **learns** from each solve after a goto (`learning_model.py`, `ModelLearner`): a Kalman filter with the terms and how sure it is of each one, plus small terms for the bend of the tube and the gears. A solve that does not fit moves the zero points and makes the tilt less sure. A **manual move** gives a point too, when two solves in a row agree (`_learn_from_manual_move`), but the model can refuse it (`accept_manual`): a point that does not fit waits for a second one with the same change. The telemetry events are `point` with `manual`, and `point_refused`. A solve before the first goto of a connection is a **temporary point**: the play of the gears can put it 1° off in altitude. It gives the zero points for that goto, and the next point replaces it (`_base_learner`). A build leaves it out when it has enough other points. When a point shows that the mount moved without a command (`ModelLearner.moved_deg`), `_note_mount_moved` writes the event `mount_moved` and sets `moved_at` and `moved_deg` in `MountInfo` for the status page. There is no message. The rest of the difference is a local shift that a goto more than 15° away drops. The learner is in `pointing_model.json` in the data folder, for one mount model. The tilt and the zero points are the **setup** terms: they start again after an RA rotation. After 12 hours the model is **stale**: PiFinder does not use it until the first solve, which keeps the setup terms or starts them again. See [ADR 0061](../../adr/0061-pointing-model-learns-from-gotos.md). When the learner is ready, `_track_with_model` gives the mount the track rates that keep it on the target (`change_target_rates`, not with the OnStep driver: its custom rates do not work, `_has_custom_tracking`), again each minute in `MOUNT_DRIFT_COMPENSATION`. Drift compensation sends a measured drift through the model to the axes of the mount (`_sky_to_mount_motion`). See [ADR 0062](../../adr/0062-track-with-the-pointing-model.md). With `mount`, an adapter (`mount_model.py`, `OnStepModel`) builds the model inside the mount: the mount goes home, the driver starts the alignment, and one sync at each place gives a point. `find_adapter` detects the control from the INDI properties of the driver. The adapter reads the number of points from "Align Process", because the property states of `NewAlignStar` are not correct. `sync_enabled` is False here too, so that no other sync counts as a point. A stopped or failed build leaves the alignment of the mount open (`OnStepModel.is_open`): each sync is then a point and does not correct the position. While it is open, `sync_enabled` is False with each setting, and PiFinder uses the pointing offset. The menu item opens `UIPointModel` (`ui/point_model.py`): it asks for SQUARE before the first move, and shows the point and the time left from `MountStatus.build`. See [ADR 0060](../../adr/0060-pifinder-pointing-model.md).
The state of the model has one source, `MountInfo.model_state` (`model_state()`, and the adapter for the model in the mount). Each page shows it with `report.model_state_text`. The result of a build (`BUILD_*`) tells only if the build ended well: a model can still learn after it.
A pointing model has one of three names, by its place. The **PiFinder model** is in PiFinder (`pifinder`). The **OnStep model** is in the controller of the mount (`mount`, "OnStep" in the menu). The **INDI alignment** is in the INDI driver: drivers with the INDI alignment subsystem, for example for the SkyWatcher AZ-GTi, keep each sync as a **sync point**. PiFinder deletes these points for its own model only. "Mount" is the hardware only, never the INDI driver.
_Avoid_: mount model (that is the driver entry), alignment without "INDI" (that is the camera alignment or the polar alignment).

**Nexus alignment**:
`mount_client/nexus.py`: two syncs to plate solves that align a Nexus DSC after its start. The mount entry "Nexus DSC" uses the INDI driver "LX200 Basic", which cannot tell if the Nexus is aligned. So PiFinder asks the Nexus itself (`:GW#`) on a short connection of its own while the driver is disconnected: the Nexus can accept only one client. `_nexus_ready` refuses the connect of a Nexus that is not aligned, because the automatic first sync would count as one of the two. It then asks the Nexus every 5 seconds (`_connect_aligned_nexus`), and connects when the user aligned it with its own menu. The `align_nexus` command starts the phase `MOUNT_NEXUS_ALIGN`, one of the unconnected phases. Each sync waits for two equal plate solves, and the next place is at least 60° away in azimuth. At the end PiFinder connects the driver. `MountStatus.nexus_align` has the state for the page (`ui/nexus_align.py`). The page shares its base `UIMountTask` with the page of the model build.
_Avoid_: star alignment (no star is centered), alignment without "Nexus".

**Re-centre / keep centred**:
With the `recenter` setting (`mount_control_recenter`), a goto target is **armed** at "On target". Two fresh plate solves in a row that agree within `RECENTER_AGREE_DEG` and are more than a quarter of the true field of view off the target (`tfov` of the `set_step_size` command, else 0.1°) start one refine round, with the mount message "Re-centring". While the last solve is off centre, `MountStatus.off_centre` keeps the PiFinder awake (`keeps_awake`): during a sleep the solves are 30 s apart and do not agree when the target drifts fast. At most one per 60 s, never while the mount moves or is parked, never below the altitude limit. A manual move, a held arrow, a sync, a stop, a park, a connect or a new goto disarms it.

**Tracking setting**:
`tracking` (`mount_control_tracking`, default on). On: a connect and an unpark send `TRACK_ON` and then the stored track rate (`apply_tracking`), and a sync sends `TRACK_ON`. Off: they send `TRACK_OFF`, and the main loop sends `TRACK_OFF` again at the end of each move (`check_tracking`), because some drivers start tracking at the end of a slew. While it is off, drift compensation and keep centred do not run, and the phase text of `MOUNT_TRACKING` and `MOUNT_DRIFT_COMPENSATION` is "No tracking", with the stored lunar or solar track rate after it. A change applies at once without a new connect (a live field), with the mount message "Tracking on" or "Tracking off". Tracking on uses the stored track rate (`track_rate`). A goto with tracking off stores its track rate and sends no track mode. PiFinder sends a track rate only when `TELESCOPE_TRACK_MODE` of the mount does not show it (`reported_track_rate`), and a driver without that property always gets it. A parked mount gets it at the unpark. The RA rotations of the polar alignment (`rotate_ra`) turn tracking on with the setting off (`_start_rotation_tracking`, mount message "Tracking on"). It stays on until the wizard sends `end_rotation_tracking` after its last capture, at a cancel or when it leaves its screen, or until a STOP, a park, a disconnect, a connect or a change of the setting. `check_tracking` does not stop it meanwhile. A follow controls the tracking itself: it turns tracking on for custom rates and off for a ground-fixed target, and its end sets the tracking of the setting (`_end_follow`). A follow also ends when its phase changes without a command, for example at a lost connection, a reconnect or a "Goto interrupted" (`check_follow_phase`, in the mount loop). A change during a follow waits for its end, and `check_tracking` does nothing during a follow. A driver without `TELESCOPE_TRACK_STATE` keeps its own tracking, and the setting does nothing (`tracking_off`). A long press of key 7 on Object Details with a connected mount turns the setting on or off, as the menu item does; a short press of key 7 parks.

**GoTo start**:
The start of the polar alignment in mount mode: key 5 on its first point sends a goto to a position about 8° from the pole, far from the meridian, where both RA rotations toward the meridian have room (`plan_start_position`, with the limits of `plan_ra_rotation`). A goto there puts a German equatorial mount on the side with the counterweight down. The wizard does not capture during a goto.

**Next / Prev**:
Key 1 on Object Details with a connected mount shows the next object of the list, a long press of key 1 the previous one. The mount page then asks for the square key (a **mount confirmation**), which starts the goto as key 5 does.

**Mount confirmation**:
A park, an unpark, or a goto after Next or Prev that waits for the square key (`MountPageState.ask`, `confirming`). It shows as a popup box over the keypad map of the mount page (`popup.PopupBox`), in the box style of a PiFinder message: the question, and a hint with the keys that answer it. The goto question has the object name, cut to fit, and the altitude of the object when the location and the time are known. The status band keeps the mount status. The square key confirms. Any other key, leaving the page or `PARK_CONFIRM_S` (10 s) cancels it, and 0 also stops the mount. During a goto question key 1, its long press, UP and DOWN step through the list and start the 10 s again. Other PiFinder confirmations (shutdown, SQM) are not mount confirmations.

**Connection screen**:
The mount page of Object Details without a connected mount (`mount_page.draw_connect_page`). It shows the band text, the reason, the mount and the link, and a menu with Connect and Settings. The menu works like a text menu (`UITextMenu`): UP and DOWN move the selection and stop at the first and the last item, RIGHT selects, LEFT goes back. Connect sends `init`, and Settings opens `mount_settings`. The selection is on Connect each time the page opens. The number keys do nothing there, except 0 (stop). On the other pages of Object Details, key 1 without a connected mount sends `init`.

**Long press of a number key**:
`KeyboardInterface.LONG_NUMBER_KEYS` lists the number keys with a long press (1 Prev, 7 tracking) and their codes. The keypad sends `HOLD_<n>` at the long press and `HOLD_END` at the release; the other key backends send `LNG_<n>`. The main loop calls `key_long_number(n, held)`. A long press never also sends the short press.

**Held-arrow slew rate**:
The `TELESCOPE_SLEW_RATE` element that a held arrow uses. It follows the step (`step_rate`): 1' or less selects the slowest element of `available_slew_rates`, 5° or more the fastest, on a log scale. The status names it (`slew_rate`). On an alt-az mount with a driver in `AXIS_RATE_DRIVERS`, the slower axis can have a lower element (`_axis_parts`), which moves the telescope closer to the arrow.

**Motion sign**:
The direction of a motion switch of an alt-az mount: +1 when the north switch raises the altitude, or when the east switch raises the azimuth, else -1. The drivers differ, so PiFinder learns the signs from held moves (`MotionSigns`) and stores them for each mount model.
_Avoid_: rate sign (the direction of a custom track rate, `RateSigns`).

**JNow**:
Coordinates of the epoch of date, which INDI mounts use (`EQUATORIAL_EOD_COORD`). Catalog positions and plate solves are J2000; the mount process converts them (`calc_utils.j2000_to_jnow`).
_Avoid_: current coordinates (ambiguous with the mount position).

**Mount message**:
A `["MOUNT", text]` item on `console_queue`: short progress text ("Slewing", "On target") that the main loop shows on the screen for 1.5 s. Faults are `["WARNING", text]`.

**Mount status**:
`types.mount.MountStatus` in the `mount_status` snapshot slot: the phase text, the distance from the mount position to the target, the step, the model, the goto target of date, the mount type (`mount_type`, the INDI `TELESCOPE_MOUNT_TYPE` element) and the write time. The mount process writes it when the phase or the step changes, at most once per second when only the distance changes, and at least every 2 s. A status older than 5 s shows as "No mount status". The mount page of Object Details and the web Mount page show it with `status_lines()`. It also has the mount position (`ra_deg`, `dec_deg`): a change of only the position or of only the goto target writes it at most every 0.5 s, because a follow moves the target. `track_rate` is the track rate that the mount uses (`track_rate_in_use`): sidereal during the tracking for the RA rotations, the stored rate with tracking off, else the rate of `TELESCOPE_TRACK_MODE` (`reported_track_rate`) or the stored rate. `tracking_off` is False during the tracking for the RA rotations. The INDI device (`telescope_server/indi_device.py`) shows both to its clients.

**Mount info**:
`types.mount.MountInfo` in the `mount_info` snapshot slot: the details that change seldom, for the mount status page (`ui/mount_status.py`) and the table of the web Mount page (`mount_client.report.report_sections`). The time of the last good connect, of the last sync and of the last fault, and the driver values from the INDI client cache: the link, `DRIVER_INFO`, the OnStep "Firmware Info", the mount type, `TELESCOPE_TRACK_STATE`, `TELESCOPE_TRACK_MODE` and `TELESCOPE_PIER_SIDE`. The mount process reads them at most once a second and writes the record only when it changed. A value that the driver does not have gives no line on the page. `report_sections` gives groups (`Section`: header, summary, rows): the page shows one line per group, and RIGHT opens a group. `model_state` is the state of the point model (`MODEL_*`), `mount_model` what the OnStep driver reports about the model in the mount (`OnStepModel.info`: the tilt is zero without a model), and `first_slew_deg` the distance of the first plate solve after a goto from the target. `MountStatus.build` has the end time and the reason of a failed build.

**Mount events**:
`mount_client/events.py`: the last 64 events of the mount process (connect, command, goto, sync, zero point sync, model point, build, new model, new location, fault), in the shared state as `mount_events()`. `MountStatus.event_count` tells the telemetry recorder when there is a new one. The recorder writes three records: `mnt` (the position that the mount reports, before the model and the offset, with the phase), `mnt_ev` (one event) and `mnt_info` (the changed fields of the mount info, without the port). Positions are RA and Dec of date. No record has an altitude, an azimuth or the site.

**Sky simulator**:
See the Positioning context. The `mount` source of the sky simulator follows the INDI mount, so goto, sync and refine can be tested with no sky.

**Generic USB bridge**:
A USB-serial chip that both GPS dongles and mount controllers use (CP210x, ATEN, Prolific). gpsd hotplug takes it, except the **mount port**.

**Mount port**:
The serial port of a USB mount, for example `/dev/ttyUSB0` or a `/dev/serial/by-id` link, or `auto`: the one USB serial device that is not a GPS, found at each connect. While mount control is on with USB, PiFinder writes it to `/var/lib/pifinder/mount/usb`, and a udev rule keeps gpsd off that tty (`mount_client/service.py`, `nixos/indi.nix`).

**Altitude limit**:
The minimum altitude of a goto or a manual move (`min_alt`, off at -90). PiFinder checks it itself, in addition to the mount's own limits. A held arrow stops before it (`check_altitude_ahead`). With the **limit override**, PiFinder also writes it to the driver's minimum altitude. With a connected mount, the meet altitude of a satellite follow is the higher of `MEET_ALT_DEG` (20°) and the limit plus `MEET_LIMIT_MARGIN_DEG` (1°) (`target_follow.meet_altitude`). The mount process reads it at the start of each follow.

**Maximum altitude**:
The highest altitude of the mount (`max_alt`, off at 90). It limits a goto, a manual move and a follow, and it stops a mount before it moves or tracks up above it (`check_altitude_ahead`). PiFinder never writes it to the driver.

**Park**:
The mount at its park position, not tracking (`TELESCOPE_PARK`). A parked mount refuses a goto and a move until an unpark.
