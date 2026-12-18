# Sky simulator tours are observing lists

**Status: accepted.**

The sky simulator (ADR 0056) first took only JSON scenario files. A tour from one object to the next was a `path` of timed waypoints with raw RA/Dec values. PiFinder already has a native format for a list of objects: `.pifinder` (ADR 0016). A tour in that format can also load on the PiFinder as an observing list, so the screens show the same objects that the simulated telescope visits.

## Decision

- **Tours and scenarios are `.pifinder` files, version 1.** The simulator settings are in an optional top-level `sky_sim` object. The format already says that readers ignore unknown properties, so the file stays a valid observing list for the PiFinder and for other programs. The version does not change.
- **A list with objects is a tour.** The simulator visits the objects in list order: a stop on each object, then a slew to the next one. A catalog entry gets its position from the catalog database. Its `sky_sim` can set the timing (`dwell_s`, `slew_deg_s`) and any other setting, but not `source` or `path`: the tour makes the path.
- **A list with no objects is a scenario.** Its `sky_sim` has all the settings, for what has no objects: the `mount` source, a fixed alt/az, `events` in time such as clouds.
- **Precedence.** The `sky_sim` settings win over the values of the web page. The page switches (no tracking, select each object) win over the `sky_sim` settings. A tour without timing runs with the page values, or with defaults (20 s and 1.5 °/s) on the command line.
- **Three folders.** The built-in tours and scenarios are in `sky_sim/` of the repository and come with the software. The web page saves tours to `~/PiFinder_data/sky_sim/`. Each `.pifinder` list with objects in `~/PiFinder_data/obslists/` is a tour too. The built-in tours are not in `obslists`, so they do not show in the Obs Lists menu of a user.
- **`--sky-sim NAME` loads `NAME.pifinder`.** A path to a JSON file with only the settings still works.
- **The web page starts and stops the simulator at run time.** The page **Dev > Sky simulator** sends the start and stop to the integrator through the main process. It works on any PiFinder, also on a device without `--sky-sim`. While the simulator runs, the title bar shows the hollow camera icon.

## Considered options

- **A new version, for example 2, with the simulator settings (rejected).** Every reader rejects a version other than 1, also the reader on the PiFinders in the field. A tour that gets into `obslists` would not load there, nor in other programs.
- **A `.sim` file next to the `.pifinder` file (rejected).** It keeps the list clean, but a tour is then two files to copy, rename and delete together, and a scenario is a third kind of file.
- **Only JSON scenarios (rejected).** A JSON path repeats the positions of catalog objects by hand, and the PiFinder cannot load it as a list.
- **Built-in tours in the observing lists of the user (rejected).** They would show in the Obs Lists menu of every PiFinder, and the user could change or delete them.

## Consequences

- The `sky_sim` object is a PiFinder extension of the public format. The format README and the schema describe it as optional, for the sky simulator only.
- A scenario is a `.pifinder` file with no objects. The simulator does not list such a file from `obslists`.
- If PiFinder writes a `.pifinder` list again, its writer drops `sky_sim`. The device saves lists as `.skylist` today.
- A saved trajectory keeps its timing: the web page writes the stop time and the one slew speed that gives the total duration.
- The simulator reads the catalog database to place a catalog entry.
