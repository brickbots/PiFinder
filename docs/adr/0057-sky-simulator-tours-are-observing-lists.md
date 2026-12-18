# Sky simulator tours are observing lists

**Status: accepted.**

The sky simulator (ADR 0056) first took only JSON scenario files. A tour from one object to the next was a `path` of timed waypoints with raw RA/Dec values. PiFinder already has a native format for a list of objects: `.pifinder` (ADR 0016). A tour in that format can also load on the PiFinder as an observing list, so the screens show the same objects that the simulated telescope visits.

## Decision

- **A tour is a `.pifinder` observing list.** It tells which objects the telescope visits, in list order. A catalog entry gets its position from the catalog database. The simulator turns the list into a `path`: a stop on each object, then a slew to the next one.
- **The timing is not in the file.** The stop time and the slew speed come from the web page, or from defaults (20 s and 1.5 °/s) on the command line. The same list can run fast or slow.
- **A scenario stays JSON.** It holds what a list cannot hold: the `mount` source, a fixed alt/az, `events` in time such as clouds, the noise and the failure rate.
- **Three folders.** The built-in tours and scenarios are in `sky_sim/` of the repository and come with the software. The web page saves tours to `~/PiFinder_data/sky_sim/`. Each `.pifinder` list in `~/PiFinder_data/obslists/` is a tour too. The built-in tours are not in `obslists`, so they do not show in the Obs Lists menu of a user.
- **`--sky-sim NAME` takes both.** It looks for `NAME.json`, then `NAME.pifinder`.
- **The web page starts and stops the simulator at run time.** The page **Dev > Sky simulator** sends the start and stop to the integrator through the main process. It works on any PiFinder, also on a device without `--sky-sim`. While the simulator runs, the title bar shows the hollow camera icon.

## Considered options

- **Simulator fields in the `.pifinder` format (rejected).** One file could then hold a whole scenario. But `.pifinder` is a public format with a version, and simulator fields are of no use to other programs. A change needs a version bump (ADR 0016).
- **Only JSON scenarios (rejected).** A JSON path repeats the positions of catalog objects by hand, and the PiFinder cannot load it as a list.
- **Built-in tours in the observing lists of the user (rejected).** They would show in the Obs Lists menu of every PiFinder, and the user could change or delete them.

## Consequences

- A tour has no `events` and no other noise values. For those, write a scenario with a `path`.
- A saved trajectory loses its total duration: it runs with the slew speed and the stop time.
- The simulator reads the catalog database to place a catalog entry.
