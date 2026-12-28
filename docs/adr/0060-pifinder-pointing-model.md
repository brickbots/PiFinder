# PiFinder has its own pointing model for a mount

A sync or a pointing offset is correct near one place in the sky. The tilt of the mount and the cone error of the telescope give another error in each part of the sky. The first slew then ends off target, and the refine rounds must correct it. A tester with an OnStep mount asked for a routine that builds a model from plate solves.

Some mounts have a model of their own, but each INDI driver controls it in another way, and many drivers have no control for it. See [ADR 0053](0053-mount-control-over-indi.md): PiFinder does not change a pointing model inside the mount.

## Decision

- **PiFinder calculates the model, and the setting "Point model" selects it.** The values are `off` (default), `pifinder` and `mount`. The menu shows `mount` as **OnStep**, because "Mount" did not tell testers where the model is, and only OnStep has an adapter. The PiFinder model needs only a goto and the position that the mount reports, so it works with each driver.
- **With the PiFinder model, PiFinder does not sync the mount to each solve.** A sync changes the zero points that the model measured.
- **An alt-az mount gets one sync for its zero points.** Such a mount calculates its track rates from the position that it has. A tester had zero points that were 22° off, and the targets drifted by 3 to 5 arcseconds each second. When the model shows zero points that are more than 1° off, PiFinder syncs the mount one time and moves the zero points of the model and its points by the same angle. The model stays correct. A connect, a new setup, a build or a restart of the mount (more than 5° off again) permits one more sync. When the mount does not take the sync, the model stays as it is. An equatorial mount gets no sync, because its track rate does not depend on the zero points.
- **PiFinder deletes the old sync points of the INDI driver, only for its own model.** Drivers with the INDI alignment subsystem, for example the driver of the SkyWatcher AZ-GTi, keep each sync as a point and calculate each position and each goto with the points. The points stay until the driver stops. The error that they add is different in each part of the sky, so the model cannot describe it. A tester had a build that failed: the telescope stopped up to 14° from the planned places. With **Point model** at **PiFinder**, PiFinder deletes the points before a build and before it learns from a solve. It stops the tracking for this time, because the driver tracks a position that it calculated with the points. With **Off** or **OnStep**, the points stay.
- **The sync for the zero points uses the built-in calculation of the INDI alignment subsystem.** INDI selects the calculation **Nearest** at the start of a driver. It moves RA and Dec by the error of the nearest point. That is correct near the point only. In a test with the real driver, one sync of 30° in azimuth gave gotos that were 16° wrong in another part of the sky, and the mount moved away at 0.28° each second. The built-in calculation makes one point into a turn of the full sky: the gotos were correct within 0.2°. The point changes the azimuth only, because a change in altitude also bends the sky. PiFinder selects the earlier calculation again when the setting changes.
- **A sync of the parked mount corrects the altitude of the SkyWatcher alt-az driver.** This driver takes the place of the telescope at power on as altitude 0. A tester started with the telescope at an altitude of about 40°. The driver calculated its track rates for the wrong altitude, and Jupiter drifted by 4 to 9 arcseconds each second. A sync of a parked mount makes no point. It gives the motors new zero points, and the mount does not move. PiFinder parks the mount at its present place, syncs it and unparks it. The park position of the user stays. The driver uses an azimuth of 0° to 360° in this sync, and with some zero points it then turns the long way around in the next goto. So the azimuth still comes from the point.
- **The tracking stops for the full sequence of these steps.** The driver tracks the sky position that it reported at the start of the tracking.
- **The model has the terms of the mount geometry**: two index errors, two tilt angles, the cone error, the error between the axes, and a fixed declination shift. Some drivers keep a sync as a fixed shift, which does not change its sign at a pier flip.
- **Each term has a usual size in the fit.** With few points, a term that the points do not show stays near zero. The fit does not become unstable.
- **The points are at three altitudes.** At one altitude, a cone error and an azimuth index error look the same.
- **Trees do not stop the build.** The plan goes around the sky. After three places in a row without a solve, or with fewer than six points at the end, the build looks for places near the ones that had a solve. Three failed places in a row end the search. In a simulation with 120° of open sky, the plan alone always failed, and with the search each build succeeded.
- **The fit drops at most one wrong point.** A model with fewer than four points or an RMS above 0.5° is not used.
- **The model learns from each later goto.** See [ADR 0061](0061-pointing-model-learns-from-gotos.md), also for how long a model is valid.
- **`mount` builds the model inside the mount, only when the user asks for it.** An adapter for each driver type does this. OnStep is the first one. PiFinder finds the control from the INDI properties of the driver, not from a list of mounts.
- **A failed build gives the mount no model.** The start clears the old model of the mount, and the driver has no command that puts it back. With fewer than three solved places, PiFinder does not complete the alignment, because repeated points give a wrong model. The alignment stays open, and PiFinder uses its offset in place of syncs until a new build or a mount restart.
- **The telescope does not move before the user presses SQUARE.** The page tells how many places there are and how long it takes. During the build it shows the place and the time left.

## Considered options

- **Hide the value `mount` for other drivers (rejected).** The menu is fixed, and the driver is not known without a connection. The build says that the mount has no model.
- **Only the model of the mount controller (rejected).** It works with a few drivers only.
- **The INDI alignment subsystem (rejected).** Few drivers use it, and it has no control over which syncs become points.

## Consequences

- The model does not correct the tracking of the mount. Drift compensation does that.
