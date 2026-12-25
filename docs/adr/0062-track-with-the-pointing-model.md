# The PiFinder pointing model also corrects the tracking

Drift compensation measures the drift with plate solves and changes the track rates of the mount. It needs 10 to 60 seconds for its first correction, and it needs solves. The pointing model ([ADR 0061](0061-pointing-model-learns-from-gotos.md)) knows the tilt, so it knows the drift before it occurs. With a tilt of 1.5°, the drift is up to 24' in one hour. An alt-az mount with a wrong azimuth drifts much faster, because it calculates its own rates for another place in the sky. The zero point sync of [ADR 0060](0060-pifinder-pointing-model.md) removes most of that drift.

## Decision

- **On the target, PiFinder calculates where the mount must point now and one minute later.** The difference gives the RA and Dec rates of the mount, as custom track rates through INDI. PiFinder calculates them again each minute.
- **Only a model that is "Ready" sets rates.** A stale model, or a model after a bump, first needs more points.
- **Drift compensation stays on and corrects the rest.** A new rate of the model changes the present rates and keeps the measured part.
- **A measured drift goes through the model to the axes of the mount.** With an azimuth that is far off, a drift in RA on the sky is a drift in RA and Dec for the mount.
- **The first model rates tell the drift that the mount has without them.** If the drift is larger after them, an axis of the driver has the opposite direction, and drift compensation turns it.

## Consequences

- A mount whose driver has no custom track rates gets no correction, as with drift compensation.
- OnStep and OnStepX get no correction. Their INDI driver has the custom track mode, but the commands that it sends set the guide rate and do not change the tracking. PiFinder does not use this mode with them.
- The Moon and the Sun: the model gets the motion of the target. This motion is zero for a star. The code is the same for all targets. Drift compensation does not work at these rates, so the motion that the mount reports tells the direction of each axis. PiFinder compares them when the RA axis should have moved 45 arcseconds and the Dec axis 20. An axis with a wrong direction is then off by about two times that distance, one time for each mount: PiFinder stores the direction. When the mount refuses the rates, or the model is not sure, the mount tracks at its own lunar or solar rate.
- The correction does not work while PiFinder follows an object.
- It works after a goto. After a move with the arrows it stops until the next goto, as drift compensation does.
- The rates do not contain the play and the periodic error of the gears.
