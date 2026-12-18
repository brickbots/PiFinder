"""The Dev pages of the web server: the sky simulator page and its API.

The web page starts and stops the sky simulator (PiFinder.sky_sim) at run
time. A command goes on the ui queue; the main process sends it to the
integrator, which makes the solves.
"""

import csv
import datetime
import functools
import json
import logging
import sqlite3
import time
from pathlib import Path
from typing import Callable, Optional

from flask import Flask, jsonify, request

from PiFinder import calc_utils, obslist_formats, sky_sim, utils
from PiFinder.types.mount import is_connected

logger = logging.getLogger("Server.Dev")

# The stars on the sky map: to this magnitude, and the constellation stars.
CHART_MAG_LIMIT = 5.5
# An observing list in this format is a tour too.
LIST_SUFFIX = ".pifinder"


def _hip_lines() -> list[tuple[int, int]]:
    """The constellation lines as pairs of Hipparcos numbers."""
    pairs: list[tuple[int, int]] = []
    with open(utils.astro_data_dir / "constellationship.fab") as f:
        for line in f:
            fields = line.split()
            if len(fields) < 2:
                continue
            numbers = [int(n) for n in fields[2:]]
            pairs.extend(zip(numbers[0::2], numbers[1::2]))
    return pairs


def _hip_stars(keep: set[int]) -> dict[int, tuple[float, float, float]]:
    """Hipparcos number -> (RA, Dec, Vmag) in J2000 degrees, for the stars
    to CHART_MAG_LIMIT and the stars in ``keep``."""
    stars = {}
    with open(utils.astro_data_dir / "hip_main.dat") as f:
        for line in f:
            fields = line.split("|")
            try:
                hip = int(fields[1])
                mag = float(fields[5])
                ra = float(fields[8])
                dec = float(fields[9])
            except (IndexError, ValueError):
                continue
            if mag <= CHART_MAG_LIMIT or hip in keep:
                stars[hip] = (ra, dec, mag)
    return stars


def _named_stars() -> list[list]:
    """[RA, Dec, name] of the named bright stars."""
    named = []
    with open(utils.astro_data_dir / "bright_stars.csv") as f:
        for row in csv.DictReader(f):
            try:
                ra = (float(row["RA Hr"]) + float(row["RA Min"]) / 60.0) * 15.0
                degrees = row["Dec Deg"].strip()
                dec = abs(float(degrees)) + float(row["Dec Min"]) / 60.0
            except (KeyError, ValueError):
                continue
            if degrees.startswith("-"):
                dec = -dec
            named.append([round(ra, 3), round(dec, 3), row["NamedStar"]])
    return named


def _messier() -> list[list]:
    """[RA, Dec, "M n"] of the Messier objects."""
    connection = sqlite3.connect(utils.pifinder_db)
    try:
        rows = connection.execute(
            "SELECT o.ra, o.dec, c.sequence FROM catalog_objects c "
            "JOIN objects o ON o.id = c.object_id "
            "WHERE c.catalog_code = 'M' ORDER BY c.sequence"
        ).fetchall()
    finally:
        connection.close()
    return [[round(ra, 3), round(dec, 3), f"M{seq}"] for ra, dec, seq in rows]


@functools.lru_cache(maxsize=1)
def sky_chart() -> dict:
    """The sky map data in J2000 degrees: stars [RA, Dec, mag], lines
    [RA1, Dec1, RA2, Dec2], named stars and Messier objects [RA, Dec,
    name]. It reads the files once per web server process."""
    start = time.time()
    pairs = _hip_lines()
    hip = _hip_stars({n for pair in pairs for n in pair})
    lines = [
        [round(v, 3) for v in hip[a][:2] + hip[b][:2]]
        for a, b in pairs
        if a in hip and b in hip
    ]
    stars = [
        [round(ra, 3), round(dec, 3), mag]
        for ra, dec, mag in hip.values()
        if mag <= CHART_MAG_LIMIT
    ]
    chart = {
        "stars": stars,
        "lines": lines,
        "named": _named_stars(),
        "messier": _messier(),
    }
    logger.info("Sky map data built in %.1f s", time.time() - start)
    return chart


def _pointing(shared_state) -> Optional[dict]:
    """The J2000 RA/Dec of the current pointing, or None."""
    if shared_state.solve_state() is not True:
        return None
    solution = shared_state.solution()
    if solution is None or not solution.has_pointing():
        return None
    aligned = solution.pointing.aligned.estimate
    return {"ra": aligned.RA, "dec": aligned.Dec}


def _mount(shared_state, now: datetime.datetime) -> dict:
    """The mount: connected, parked, its phase text and its J2000 RA/Dec
    (None before the first position report)."""
    status = shared_state.mount_status()
    mount = {
        "connected": is_connected(status),
        "parked": False,
        "text": "",
        "ra": None,
        "dec": None,
    }
    if status is None:
        return mount
    mount.update(parked=status.parked, text=status.text)
    if status.ra_deg is not None and status.dec_deg is not None:
        ra, dec = calc_utils.jnow_to_j2000(status.ra_deg, status.dec_deg, now)
        mount.update(ra=float(ra), dec=float(dec))
    return mount


def _scenario_values(name: str) -> Optional[dict]:
    path = sky_sim.scenario_path(name)
    if path is None:
        return None
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def sky_sim_state(shared_state, last_start: Optional[dict] = None) -> dict:
    """What the sky simulator page shows: the simulator, the pointing,
    the mount, the location and the time. While the simulator runs, "run"
    has its settings and the object names of its path waypoints (or
    None). ``last_start`` is what the page started last: {"name",
    "settings", "labels"}."""
    location = shared_state.location()
    where = None
    if location is not None and location.lock:
        where = {"lat": location.lat, "lon": location.lon}
    now = shared_state.datetime()
    if now is None:
        now = datetime.datetime.now(datetime.timezone.utc)
    sim = shared_state.sky_sim()
    run = None
    if sim is not None:
        if last_start and last_start.get("name") == sim["name"]:
            run = {
                "settings": last_start["settings"],
                "labels": last_start.get("labels"),
            }
        else:
            values = _scenario_values(sim["name"])
            if values is not None:
                run = {"settings": values, "labels": None}
    return {
        "sim": sim,
        "run": run,
        "pointing": _pointing(shared_state),
        "mount": _mount(shared_state, now),
        "location": where,
        "utc": now.isoformat(),
        "now": time.time(),
    }


def goto_argument(body) -> dict:
    """The J2000 {"ra", "dec"} of a GoTo request body. Raise ValueError for
    a missing or bad position."""
    if not isinstance(body, dict):
        raise ValueError("the request needs a JSON object")
    try:
        ra, dec = float(body["ra"]), float(body["dec"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("a GoTo needs ra and dec in degrees")
    if not (0.0 <= ra < 360.0 and -90.0 <= dec <= 90.0):
        raise ValueError("ra must be 0 to 360 and dec -90 to 90")
    return {"ra": ra, "dec": dec}


def start_argument(body) -> dict:
    """The "sky_sim_start" argument of a request body: {"name": tour} or
    {"name": label, "settings": {...}}. A tour with "tracking" in the body
    starts with the tour settings and that tracking. Raise ValueError if
    the integrator cannot start it."""
    if not isinstance(body, dict):
        raise ValueError("the request needs a JSON object")
    name = str(body.get("name") or "custom")
    if "settings" in body:
        sky_sim.SkySimSettings.from_dict(body["settings"])
        return {"name": name, "settings": body["settings"]}
    if sky_sim.scenario_path(name) is None:
        raise ValueError(f"no tour {name}")
    sky_sim.SkySimSettings.load(name)
    if "tracking" in body:
        values = _scenario_values(name) or {}
        values["tracking"] = bool(body["tracking"])
        sky_sim.SkySimSettings.from_dict(values)
        return {"name": name, "settings": values}
    return {"name": name}


# Tours from observing lists


def _list_folders() -> list[tuple[str, Path]]:
    """(origin, folder) of the .pifinder tours: the repository scenarios,
    then the observing lists of the user."""
    return [
        ("repo", sky_sim.SCENARIO_DIR),
        ("obslists", Path(utils.data_dir) / "obslists"),
    ]


def list_file(list_id: str) -> Optional[Path]:
    """The file of a list tour id "origin:relative/path.pifinder", or None
    for an unknown id or a path outside its folder."""
    origin, _sep, relative = list_id.partition(":")
    for name, folder in _list_folders():
        if name != origin or not relative.endswith(LIST_SUFFIX):
            continue
        path = (folder / relative).resolve()
        if path.is_file() and path.is_relative_to(folder.resolve()):
            return path
    return None


def _catalog_position(
    connection: sqlite3.Connection, code: str, sequence: int
) -> Optional[tuple[float, float]]:
    row = connection.execute(
        "SELECT o.ra, o.dec FROM catalog_objects c "
        "JOIN objects o ON o.id = c.object_id "
        "WHERE c.catalog_code = ? AND c.sequence = ?",
        (code, sequence),
    ).fetchone()
    return None if row is None else (float(row[0]), float(row[1]))


def list_objects(path: Path) -> list[dict]:
    """The objects of an observing list with a position: [{"name", "ra",
    "dec"}] in J2000 degrees, in list order. A catalog entry gets its
    position from the catalog database. An entry without one is left out."""
    obs_list = obslist_formats.read_file(str(path))
    objects = []
    connection = sqlite3.connect(utils.pifinder_db)
    try:
        for entry in obs_list.entries:
            if entry.catalog_code:
                position = _catalog_position(
                    connection, entry.catalog_code, entry.sequence
                )
                name = f"{entry.catalog_code} {entry.sequence}"
            else:
                position = (entry.ra, entry.dec)
                name = entry.name
            if position is not None:
                objects.append(
                    {
                        "name": name,
                        "ra": round(position[0], 4),
                        "dec": round(position[1], 4),
                    }
                )
    finally:
        connection.close()
    return objects


def list_tours() -> list[dict]:
    """The .pifinder lists as tours, with their objects."""
    tours = []
    for origin, folder in _list_folders():
        if not folder.is_dir():
            continue
        for path in sorted(folder.rglob(f"*{LIST_SUFFIX}")):
            relative = path.relative_to(folder).as_posix()
            tour: dict = {
                "id": f"{origin}:{relative}",
                "name": path.stem,
                "kind": "list",
                "saved": origin != "repo",
            }
            try:
                tour["objects"] = list_objects(path)
                tour["description"] = json.loads(path.read_text()).get(
                    "description", ""
                )
            except (OSError, ValueError, sqlite3.Error) as e:
                tour["error"] = str(e)
            tours.append(tour)
    return tours


def list_path(objects: list[dict], dwell_s: float, slew_deg_s: float) -> list:
    """The path waypoints that visit the objects in order: dwell_s on each
    object, and a move at slew_deg_s between two objects. Each waypoint has
    the "name" of its object."""
    if not objects:
        raise ValueError("the list has no object with a position")
    if dwell_s < 0 or slew_deg_s <= 0:
        raise ValueError("the stop time must be 0 or more and the speed above 0")
    path = []
    t = 0.0
    previous = None
    for obj in objects:
        position = (obj["ra"], obj["dec"])
        if previous is not None:
            t += sky_sim.angular_distance(previous, position) / slew_deg_s
        waypoint = {"ra": obj["ra"], "dec": obj["dec"], "name": obj["name"]}
        path.append({"t": round(t, 2), **waypoint})
        t += dwell_s
        path.append({"t": round(t, 2), **waypoint})
        previous = position
    return path


def register_dev_routes(
    app: Flask, shared_state, ui_queue, auth_required: Callable
) -> None:
    """Add the Dev pages and their API to the web server."""
    # What the page started last, for the path on the map.
    last_start: dict = {}

    @app.route("/dev/skysim")
    @auth_required
    def dev_skysim():
        return app.jinja_env.get_template("dev_skysim.html").render(
            title=_("Sky simulator")
        )

    @app.route("/dev/api/sky")
    @auth_required
    def dev_api_sky():
        return jsonify(sky_chart())

    @app.route("/dev/skysim/api/state")
    @auth_required
    def dev_skysim_state():
        return jsonify(sky_sim_state(shared_state, last_start))

    @app.route("/dev/skysim/api/tours")
    @auth_required
    def dev_skysim_tours():
        return jsonify(sky_sim.list_tours() + list_tours())

    @app.route("/dev/skysim/api/start", methods=["POST"])
    @auth_required
    def dev_skysim_start():
        try:
            argument = start_argument(request.get_json(silent=True))
        except (OSError, TypeError, ValueError) as e:
            return jsonify({"error": str(e)}), 400
        settings = argument.get("settings") or _scenario_values(argument["name"])
        last_start.clear()
        last_start.update(name=argument["name"], settings=settings, labels=None)
        # The main process sends the command to the integrator.
        ui_queue.put(("sky_sim_start", argument))
        return jsonify({"ok": True})

    @app.route("/dev/skysim/api/start_list", methods=["POST"])
    @auth_required
    def dev_skysim_start_list():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify({"error": "the request needs a JSON object"}), 400
        path = list_file(str(body.get("list", "")))
        if path is None:
            return jsonify({"error": "no such observing list"}), 400
        try:
            objects = list_objects(path)
            settings = dict(body.get("settings") or {})
            settings.update(
                source="path",
                description=f"{path.stem}: {len(objects)} objects",
                path=list_path(
                    objects,
                    float(body.get("dwell_s", 20)),
                    float(body.get("slew_deg_s", 1.5)),
                ),
            )
            sky_sim.SkySimSettings.from_dict(settings)
        except (OSError, TypeError, ValueError, sqlite3.Error) as e:
            return jsonify({"error": str(e)}), 400
        labels = [obj["name"] for obj in objects for _twice in range(2)]
        last_start.clear()
        last_start.update(name=path.stem, settings=settings, labels=labels)
        # The PiFinder shows the list, and the simulator visits its objects.
        ui_queue.put(("load_obslist", str(path)))
        ui_queue.put(("sky_sim_start", {"name": path.stem, "settings": settings}))
        return jsonify({"ok": True})

    @app.route("/dev/skysim/api/stop", methods=["POST"])
    @auth_required
    def dev_skysim_stop():
        ui_queue.put(("sky_sim_stop", None))
        return jsonify({"ok": True})

    @app.route("/dev/skysim/api/goto", methods=["POST"])
    @auth_required
    def dev_skysim_goto():
        try:
            target = goto_argument(request.get_json(silent=True))
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
        if not is_connected(shared_state.mount_status()):
            return jsonify({"error": _("No mount connected")}), 409
        # The main process sends the GoTo to the mount process.
        ui_queue.put(("mount_goto", target))
        return jsonify({"ok": True})

    @app.route("/dev/skysim/api/mount_stop", methods=["POST"])
    @auth_required
    def dev_skysim_mount_stop():
        ui_queue.put(("mount_stop", None))
        return jsonify({"ok": True})

    @app.route("/dev/skysim/api/tours", methods=["POST"])
    @auth_required
    def dev_skysim_save():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify({"error": "the request needs a JSON object"}), 400
        try:
            sky_sim.save_tour(str(body.get("name", "")), body.get("settings"))
        except (OSError, TypeError, ValueError) as e:
            return jsonify({"error": str(e)}), 400
        return jsonify({"ok": True})

    @app.route("/dev/skysim/api/tours/<name>", methods=["DELETE"])
    @auth_required
    def dev_skysim_delete(name):
        if not sky_sim.delete_tour(name):
            return jsonify({"error": f"no saved tour {name}"}), 404
        return jsonify({"ok": True})
