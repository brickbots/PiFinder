"""The Dev pages of the web server: the sky simulator page and its API.

The web page starts and stops the sky simulator (PiFinder.sky_sim) at run
time. A command goes on the ui queue; the main process sends it to the
integrator, which makes the solves.
"""

import csv
import datetime
import functools
import logging
import sqlite3
import time
from typing import Callable, Optional

from flask import Flask, jsonify, request

from PiFinder import calc_utils, sky_sim, utils
from PiFinder.types.mount import is_connected

logger = logging.getLogger("Server.Dev")

# The stars on the sky map: to this magnitude, and the constellation stars.
CHART_MAG_LIMIT = 5.5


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
    start = time.monotonic()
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
    logger.info("Sky map data built in %.1f s", time.monotonic() - start)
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
    """The mount: connected, parked, its phase text, its last fault (for
    example "Target too low") and its J2000 RA/Dec (None before the first
    position report)."""
    status = shared_state.mount_status()
    mount = {
        "connected": is_connected(status),
        "parked": False,
        "text": "",
        "error": "",
        "ra": None,
        "dec": None,
    }
    if status is None:
        return mount
    mount.update(parked=status.parked, text=status.text, error=status.error)
    if status.ra_deg is not None and status.dec_deg is not None:
        ra, dec = calc_utils.jnow_to_j2000(status.ra_deg, status.dec_deg, now)
        mount.update(ra=float(ra), dec=float(dec))
    return mount


def _named_values(name: str) -> Optional[dict]:
    """The settings of a tour or scenario by name (a tour with its own
    timing or the defaults), or None."""
    path = sky_sim.scenario_path(name)
    if path is None:
        return None
    try:
        return sky_sim.named_values(path)
    except (OSError, ValueError, sqlite3.Error):
        return None


def sky_sim_state(shared_state, last_start: Optional[dict] = None) -> dict:
    """What the sky simulator page shows: the simulator, the pointing,
    the mount, the location and the time. While the simulator runs, "run"
    has its settings. ``last_start`` is what the page started last:
    {"name", "settings"}."""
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
            run = {"settings": last_start["settings"]}
        else:
            values = _named_values(sim["name"])
            if values is not None:
                run = {"settings": values}
    return {
        "sim": sim,
        "run": run,
        "pointing": _pointing(shared_state),
        "mount": _mount(shared_state, now),
        "location": where,
        "utc": now.isoformat(),
        "now": time.monotonic(),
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
    """The "sky_sim_start" argument of a request body: {"name": scenario}
    or {"name": label, "settings": {...}}. A scenario with "tracking" in
    the body starts with its settings and that tracking. Raise ValueError
    if the integrator cannot start it."""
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
        values = _named_values(name) or {}
        values["tracking"] = bool(body["tracking"])
        sky_sim.SkySimSettings.from_dict(values)
        return {"name": name, "settings": values}
    return {"name": name}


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
        return jsonify(sky_sim.list_tours())

    @app.route("/dev/skysim/api/start", methods=["POST"])
    @auth_required
    def dev_skysim_start():
        try:
            argument = start_argument(request.get_json(silent=True))
        except (OSError, TypeError, ValueError) as e:
            return jsonify({"error": str(e)}), 400
        settings = argument.get("settings") or _named_values(argument["name"])
        last_start.clear()
        last_start.update(name=argument["name"], settings=settings)
        # The main process sends the command to the integrator.
        ui_queue.put(("sky_sim_start", argument))
        return jsonify({"ok": True})

    @app.route("/dev/skysim/api/start_tour", methods=["POST"])
    @auth_required
    def dev_skysim_start_tour():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify({"error": "the request needs a JSON object"}), 400
        path = sky_sim.tour_file(str(body.get("tour", "")))
        if path is None:
            return jsonify({"error": "no such tour"}), 400
        try:
            values = dict(body.get("settings") or {})
            # The switches of the page win over the "sky_sim" of the tour.
            switches = {
                key: values.pop(key)
                for key in ("tracking", "select_objects")
                if key in values
            }
            settings = sky_sim.tour_values(
                path,
                values,
                float(body.get("dwell_s", sky_sim.DWELL_S)),
                float(body.get("slew_deg_s", sky_sim.SLEW_DEG_S)),
                switches,
            )
            sky_sim.SkySimSettings.from_dict(settings)
        except (OSError, TypeError, ValueError, sqlite3.Error) as e:
            return jsonify({"error": str(e)}), 400
        last_start.clear()
        last_start.update(name=path.stem, settings=settings)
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
            sky_sim.save_tour(
                str(body.get("name", "")), body.get("objects"), body.get("sky_sim")
            )
        except (OSError, TypeError, ValueError) as e:
            return jsonify({"error": str(e)}), 400
        return jsonify({"ok": True})

    @app.route("/dev/skysim/api/tours/<name>", methods=["DELETE"])
    @auth_required
    def dev_skysim_delete(name):
        if not sky_sim.delete_tour(name):
            return jsonify({"error": f"no saved tour {name}"}), 404
        return jsonify({"ok": True})
