import io
import logging
import time
import uuid
import os
import argparse
import tempfile
import threading
import sys
import zipfile
import multiprocessing
import datetime
from datetime import timezone

import pydeepskylog as pds
import pytz
from PiFinder import utils, calc_utils, config
from PiFinder import data_browser
from PiFinder import diag_report, stop_request
from PiFinder.mount_client import indi_drivers
from PiFinder.mount_client import settings as mount_settings
from PiFinder.mount_client.report import report_sections
from PiFinder import telemetry_remote
from PiFinder.types.mount import is_connected, status_lines
from PiFinder import timez, wifi_scan, wifi_spec
from PiFinder.api_extensions import register_api_routes, screen_png
from PiFinder.dev_web import register_dev_routes
from PiFinder.db.observations_db import (
    ObservationsDatabase,
)
from PiFinder import web_observations
from PiFinder import web_satellites
from PiFinder import satellites as satellite_data
from PiFinder.equipment import (
    EYEPIECE_LIMITS,
    MOUNT_TYPES,
    NAME_MAX_LENGTH,
    TELESCOPE_LIMITS,
    Eyepiece,
    Telescope,
    format_measurement,
)
from PiFinder.keyboard_interface import KeyboardInterface
from PiFinder import login_code
from PiFinder.location_log import log_position
from PiFinder.login_throttle import LoginThrottle
from PiFinder.multiproclogging import MultiprocLogging
from PiFinder.sys_utils_base import is_valid_ap_name, is_valid_ap_passphrase

from flask import Flask, request, jsonify, send_file, redirect, session, make_response
from urllib.parse import quote, urlencode, urlparse
from flask_babel import Babel, gettext  # type: ignore[import-untyped]
from werkzeug.routing import IntegerConverter
from waitress import serve as waitress_serve

from PiFinder import i18n  # noqa: F401

# Type annotation for the global _ function installed by gettext.install()
import builtins

_ = builtins._  # type: ignore[attr-defined]


# Custom converter to handle negative integers in Flask routes
class SignedIntConverter(IntegerConverter):
    regex = r"-?\d+"


sys_utils = utils.get_sys_utils()

logger = logging.getLogger("Server")
logs_logger = logging.getLogger("Server.Logs")

# Generate a secret to validate the auth cookie
SESSION_SECRET = str(uuid.uuid4())


# Bounds for the location fields the GPS form writes.  The /locations
# handlers enforce the same ranges inline.
LATITUDE_LIMITS = (-90.0, 90.0)
LONGITUDE_LIMITS = (-180.0, 180.0)
ALTITUDE_LIMITS = (-1000.0, 10000.0)

# The log files the download zip takes: the live log and the backups that
# RotatingFileHandler keeps (pifinder.log.1 to pifinder.log.5).
# The live log page: the first answer has this many lines from the end of the
# log, and no answer has more bytes than this.
STREAM_TAIL_BYTES = 64 * 1024
STREAM_FIRST_LINES = 500
STREAM_MAX_BYTES = 256 * 1024


def parse_coordinate(value, field_name):
    """Parse a coordinate/measurement field, accepting comma or period decimals."""
    if value is None:
        raise ValueError(_("%s is required") % field_name)
    try:
        return float(str(value).strip().replace(",", "."))
    except ValueError:
        raise ValueError(_("%s must be a number") % field_name)


def parse_measurement(value, field_name, limits, default=None):
    """Parse a numeric field and range-check it against ``limits``.

    ``limits`` is any (minimum, maximum) pair — an equipment ``Limits``
    or one of the location tuples above.  A blank field falls back to
    ``default`` when one is given, and is an error otherwise: a value the
    user left empty must not silently become zero.
    """
    if default is not None and (value is None or str(value).strip() == ""):
        return default

    number = parse_coordinate(value, field_name)
    minimum, maximum = limits
    if not minimum <= number <= maximum:
        raise ValueError(
            _("%(field)s must be between %(minimum)s and %(maximum)s")
            % {
                "field": field_name,
                "minimum": format_measurement(minimum),
                "maximum": format_measurement(maximum),
            }
        )
    return number


def parse_name(value, field_name, required=True):
    """Parse and length-check a free-text field, returning it stripped."""
    text = (value or "").strip()
    if required and not text:
        raise ValueError(_("%s is required") % field_name)
    if len(text) > NAME_MAX_LENGTH:
        raise ValueError(
            _("%(field)s must be %(maximum)s characters or fewer")
            % {"field": field_name, "maximum": NAME_MAX_LENGTH}
        )
    return text


def check_equipment_limits(record, limits):
    """Re-check an equipment record's measurements against ``limits``.

    For records that never pass through the edit form — the DeepskyLog
    import — so an upstream value out of range is caught before it is
    written into config rather than at the next boot.
    """
    for field, limit in limits.items():
        parse_measurement(getattr(record, field), field, limit)
    if not record.name.strip():
        raise ValueError(_("%s is required") % _("Name"))


def submitted_eyepiece(form):
    """The raw submitted eyepiece values, keyed as the edit template reads
    them, so a rejected form comes back with what the user typed still in it.
    """
    return {
        "make": form.get("make", ""),
        "name": form.get("name", ""),
        "focal_length_mm": form.get("focal_length_mm", ""),
        "afov": form.get("afov", ""),
        "field_stop": form.get("field_stop", ""),
    }


def submitted_telescope(form):
    """The raw submitted instrument values, keyed as the edit template reads
    them, so a rejected form comes back with what the user typed still in it.
    """
    return {
        "make": form.get("make", ""),
        "name": form.get("name", ""),
        "aperture_mm": form.get("aperture", ""),
        "focal_length_mm": form.get("focal_length_mm", ""),
        "obstruction_perc": form.get("obstruction_perc", ""),
        "mount_type": form.get("mount_type", ""),
        "flip_image": bool(form.get("flip")),
        "flop_image": bool(form.get("flop")),
        "reverse_arrow_a": bool(form.get("reverse_arrow_a")),
        "reverse_arrow_b": bool(form.get("reverse_arrow_b")),
    }


def eyepiece_from_form(form) -> Eyepiece:
    """Build an Eyepiece from submitted form values.

    Raises ValueError — with a message meant for the user — if any field
    is missing, unparseable or out of range.
    """
    return Eyepiece(
        make=parse_name(form.get("make"), _("Make"), required=False),
        name=parse_name(form.get("name"), _("Name")),
        focal_length_mm=parse_measurement(
            form.get("focal_length_mm"),
            _("Focal length"),
            EYEPIECE_LIMITS["focal_length_mm"],
        ),
        afov=parse_measurement(
            form.get("afov"), _("Apparent field of view"), EYEPIECE_LIMITS["afov"]
        ),
        field_stop=parse_measurement(
            form.get("field_stop"),
            _("Field stop"),
            EYEPIECE_LIMITS["field_stop"],
            default=0.0,
        ),
    )


def replace_telescope(equipment, index: int, telescope: Telescope) -> None:
    """Overwrite the telescope at ``index`` with an edited record.

    The edit form has no alignment field, so the record it builds has no
    alignment point; carry the existing one over, or saving an edit would
    silently un-align the telescope.  Raises IndexError for a bad index.
    """
    telescope.target_pixel = equipment.telescopes[index].target_pixel
    equipment.telescopes[index] = telescope


def telescope_from_form(form) -> Telescope:
    """Build a Telescope from submitted form values.

    Raises ValueError — with a message meant for the user — if any field
    is missing, unparseable or out of range.
    """
    mount_type = (form.get("mount_type") or MOUNT_TYPES[0]).strip().lower()
    if mount_type not in MOUNT_TYPES:
        raise ValueError(_("%s is not a valid mount type") % mount_type)

    return Telescope(
        make=parse_name(form.get("make"), _("Make"), required=False),
        name=parse_name(form.get("name"), _("Instrument name")),
        aperture_mm=parse_measurement(
            form.get("aperture"), _("Aperture"), TELESCOPE_LIMITS["aperture_mm"]
        ),
        focal_length_mm=parse_measurement(
            form.get("focal_length_mm"),
            _("Focal length"),
            TELESCOPE_LIMITS["focal_length_mm"],
        ),
        obstruction_perc=parse_measurement(
            form.get("obstruction_perc"),
            _("Obstruction"),
            TELESCOPE_LIMITS["obstruction_perc"],
            default=0.0,
        ),
        mount_type=mount_type,
        flip_image=bool(form.get("flip")),
        flop_image=bool(form.get("flop")),
        reverse_arrow_a=bool(form.get("reverse_arrow_a")),
        reverse_arrow_b=bool(form.get("reverse_arrow_b")),
    )


def auth_required(func):
    def auth_wrapper(*args, **kwargs):
        # check for and validate session
        if "authenticated" in session and session["authenticated"]:
            return func(*args, **kwargs)

        # Pass the original URL via ?next= so Safari preserves it across redirects
        return redirect(f"/login?next={quote(request.url, safe='')}")

    auth_wrapper.__name__ = func.__name__
    return auth_wrapper


class MockSharedState:
    """Mock shared state for standalone testing"""

    def __init__(self):
        self._location = type(
            "Location", (), {"lock": False, "lat": None, "lon": None, "altitude": None}
        )()
        self._screen_img = None
        self._solve_state = False
        self._solution = None
        self._login_code = None
        self._previous_login_code = None

    def location(self):
        return self._location

    def mount_status(self):
        return None

    def mount_info(self):
        return None

    def utc_datetime(self):
        return None

    def local_datetime(self):
        return None

    def screen(self):
        return self._screen_img

    def solve_state(self):
        return self._solve_state

    def solution(self):
        return self._solution

    def sky_sim(self):
        return None

    def datetime(self):
        return None

    def login_code(self):
        return self._login_code

    def login_codes(self):
        return tuple(
            c for c in (self._login_code, self._previous_login_code) if c is not None
        )

    def set_login_code(self, v):
        if v is None:
            self._login_code = None
            self._previous_login_code = None
        elif v != self._login_code:
            self._previous_login_code = self._login_code
            self._login_code = v


def server_locale():
    # Try to get from user preferences, session, or accept languages
    # For now, default to English
    return request.accept_languages.best_match(["en", "fr", "de", "es", "zh"]) or "en"


class Server:
    def __init__(
        self,
        keyboard_queue=None,
        ui_queue=None,
        gps_queue=None,
        shared_state=None,
        is_debug=False,
        display_resolution=(128, 128),
    ):
        self._software_version = utils.get_version()
        # Size of the blank screen image before the UI shows a screen
        self.display_resolution = tuple(display_resolution)
        self.keyboard_queue = keyboard_queue or multiprocessing.Queue()
        self.ui_queue = ui_queue or multiprocessing.Queue()
        self.gps_queue = gps_queue or multiprocessing.Queue()
        self.shared_state = shared_state or MockSharedState()
        self.ki = KeyboardInterface()
        # gps info
        self.lat = None
        self.lon = None
        self.altitude = None
        self.gps_locked = False

        self.button_dict = {
            "PLUS": self.ki.PLUS,
            "MINUS": self.ki.MINUS,
            "SQUARE": self.ki.SQUARE,
            "LEFT": self.ki.LEFT,
            "UP": self.ki.UP,
            "DOWN": self.ki.DOWN,
            "RIGHT": self.ki.RIGHT,
            "ALT_PLUS": self.ki.ALT_PLUS,
            "ALT_MINUS": self.ki.ALT_MINUS,
            "ALT_LEFT": self.ki.ALT_LEFT,
            "ALT_UP": self.ki.ALT_UP,
            "ALT_DOWN": self.ki.ALT_DOWN,
            "ALT_RIGHT": self.ki.ALT_RIGHT,
            "ALT_0": self.ki.ALT_0,
            "ALT_SQUARE": self.ki.ALT_SQUARE,
            "LNG_LEFT": self.ki.LNG_LEFT,
            "LNG_UP": self.ki.LNG_UP,
            "LNG_DOWN": self.ki.LNG_DOWN,
            "LNG_RIGHT": self.ki.LNG_RIGHT,
            "LNG_SQUARE": self.ki.LNG_SQUARE,
            # The long presses of the number keys: "LNG_1", "LNG_7".
            **{
                f"LNG_{number}": long_code
                for number, (long_code, _hold_code) in (
                    self.ki.LONG_NUMBER_KEYS.items()
                )
            },
            "POWER_BTN": self.ki.POWER_BTN,
        }

        self.network = sys_utils.Network()

        # Initialize Flask app with absolute template path
        views2_path = os.path.join(os.path.dirname(__file__), "..", "views")
        views2_path = os.path.abspath(views2_path)
        logger.debug(f"Template folder path: {views2_path}")

        app = Flask(__name__, template_folder=views2_path)
        app.secret_key = SESSION_SECRET
        # Register the custom signed integer converter
        app.url_map.converters["signed_int"] = SignedIntConverter

        logger.info(f"Flask app created successfully: {app}")
        logger.info(f"Template folder: {app.template_folder}")

        # Setup Babel for i18n
        Babel(app, locale_selector=server_locale)  # Picked up by app variable

        # Configure Jinja2 environment for i18n
        app.jinja_env.add_extension("jinja2.ext.i18n")

        # Use PiFinder's global gettext function in templates
        import builtins

        app.jinja_env.globals["_"] = builtins._

        # Equipment measurements are floats; render 1000.0 as "1000" so the
        # tables and edit forms read the way the user typed them.
        app.jinja_env.filters["measurement"] = format_measurement
        app.jinja_env.globals["name_max_length"] = NAME_MAX_LENGTH

        # # Create a simple gettext function for templates that works without translation files
        # def simple_gettext(text):
        #     return text

        # def simple_ngettext(singular, plural, n):
        #     return singular if n == 1 else plural

        # app.jinja_env.install_gettext_callables(simple_gettext, simple_ngettext, newstyle=True)

        # # Create a context-safe translation function
        # def translate(text):
        #     try:
        #         from flask_babel import gettext
        #         return gettext(text)
        #     except Exception:
        #         return text

        # # Make translation function available to routes
        # app.jinja_env.globals['_'] = translate

        # Static files routes
        @app.route("/images/<path:filename>")
        def send_image(filename):
            return send_file(
                os.path.join(views2_path, "images", filename), mimetype="image/png"
            )

        @app.route("/js/<path:filename>")
        def send_js(filename):
            return send_file(os.path.join(views2_path, "js", filename))

        @app.route("/css/<path:filename>")
        def send_css(filename):
            return send_file(os.path.join(views2_path, "css", filename))

        @app.route("/")
        def home():
            # logger.debug("/ called")
            # Get version info

            software_version = self._software_version

            # Try to update GPS state
            try:
                self.update_gps()
            except Exception as e:
                logger.error(f"Failed to update GPS in home route: {str(e)}")

            # Use GPS data if available
            lat_text = str(self.lat) if self.gps_locked else ""
            lon_text = str(self.lon) if self.gps_locked else ""
            gps_icon = "gps_fixed" if self.gps_locked else "gps_off"
            gps_text = gettext("Locked") if self.gps_locked else gettext("Not Locked")

            # Default camera values
            ra_text = "0"
            dec_text = "0"
            camera_icon = "broken_image"

            # Try to get solution data
            try:
                if self.shared_state.solve_state() is True:
                    camera_icon = "camera_alt"
                    solution = self.shared_state.solution()
                    if solution and solution.has_pointing():
                        aligned = solution.pointing.aligned.estimate
                        hh, mm, _ = calc_utils.ra_to_hms(aligned.RA)
                        ra_text = f"{hh:02.0f}h{mm:02.0f}m"
                        dec_text = f"{aligned.Dec: .2f}"
            except Exception as e:
                logger.error(f"Failed to get solution data: {str(e)}")

            # Render the template with available data
            return app.jinja_env.get_template("index.html").render(
                title=gettext("Home"),
                software_version=software_version,
                wifi_mode=self.network.wifi_mode(),
                ip=self.network.local_ip(),
                network_name=self.network.get_active_label(),
                gps_icon=gps_icon,
                gps_text=gps_text,
                lat_text=lat_text,
                lon_text=lon_text,
                camera_icon=camera_icon,
                ra_text=ra_text,
                dec_text=dec_text,
            )

        login_throttle = LoginThrottle()
        code_throttle = LoginThrottle()

        def safe_origin_url(url) -> str:
            """Allow only same-origin paths for post-login redirects."""
            if not isinstance(url, str) or "\\" in url:
                return "/"
            parsed = urlparse(url)
            if not parsed.scheme and not parsed.netloc:
                if url.startswith("/") and not url.startswith("//"):
                    return url
                return "/"
            if parsed.scheme in ("http", "https") and parsed.netloc == request.host:
                path = parsed.path or "/"
                return f"{path}?{parsed.query}" if parsed.query else path
            return "/"

        def render_login(origin_url, status=200, headers=None, **values):
            page = app.jinja_env.get_template("login.html").render(
                title=gettext("Login"),
                origin_url=safe_origin_url(origin_url),
                default_password_hint=sys_utils.has_default_password_hint(),
                **values,
            )
            resp_headers = {"Cache-Control": "no-store"}
            if headers:
                resp_headers.update(headers)
            return page, status, resp_headers

        @app.route("/login", methods=["GET", "POST"])
        def login():
            if request.method == "POST":
                password = request.form.get("password")
                # Read from hidden form field (set by GET handler); fall back to session
                origin_url = safe_origin_url(
                    request.form.get("origin_url") or session.get("origin_url", "/")
                )
                address = request.remote_addr or ""
                wait = login_throttle.start_attempt(address)
                if wait:
                    return must_wait(origin_url, wait)
                if sys_utils.verify_password("pifinder", password):
                    login_throttle.success(address)
                    session["authenticated"] = True
                    session.pop("origin_url", None)
                    response = redirect(origin_url)
                    response.headers["Cache-Control"] = "no-store"
                    return response
                else:
                    return render_login(
                        origin_url, error_message=gettext("Invalid Password")
                    )
            elif "code" in request.args:
                return login_with_code(request.args["code"])
            else:
                # Prefer ?next= URL param (set by auth_required); fall back to session
                origin_url = safe_origin_url(
                    request.args.get("next", session.get("origin_url", "/"))
                )
                return render_login(origin_url)

        def must_wait(origin_url, wait):
            return render_login(
                origin_url,
                status=429,
                headers={"Retry-After": str(wait)},
                error_message=gettext(
                    "Too many incorrect passwords. Try again in {seconds} seconds."
                ).format(seconds=wait),
            )

        def login_with_code(code):
            """The link in the QR code of the Web Login screen."""
            address = request.remote_addr or ""
            wait = code_throttle.start_attempt(address)
            if wait:
                return must_wait("/", wait)
            if login_code.is_valid_any(
                self.shared_state.login_codes(), code, time.monotonic()
            ):
                code_throttle.success(address)
                session["authenticated"] = True
                session.pop("origin_url", None)
                response = redirect("/")
                response.headers["Cache-Control"] = "no-store"
                return response
            return render_login(
                "/",
                error_message=gettext(
                    "This login code is too old. Scan the QR code on the "
                    "PiFinder again."
                ),
            )

        @app.route("/remote")
        @auth_required
        def remote():
            return app.jinja_env.get_template("remote.html").render(title=_("Remote"))

        @app.route("/advanced")
        @auth_required
        def advanced():
            return app.jinja_env.get_template("advanced.html").render(
                title=_("Advanced")
            )

        def render_network_page(show_new_form=False, **values):
            scan = self.network.get_last_scan()
            wifi_networks = self.network.get_wifi_networks()
            return app.jinja_env.get_template("network.html").render(
                title=_("Network"),
                net=self.network,
                wifi_networks=wifi_networks,
                # Without a saved network, the add form is the next step.
                show_new_form=show_new_form or not wifi_networks,
                scan=scan,
                scan_minutes=wifi_scan.age_minutes(scan) if scan else 0,
                saved_ssid_hex={n["ssid_hex"] for n in wifi_networks},
                countries=sorted(pytz.country_names.items(), key=lambda item: item[1]),
                **values,
            )

        @app.route("/network")
        @auth_required
        def network_page():
            return render_network_page(
                show_new_form=request.args.get("add_new", 0),
            )

        @app.route("/gps")
        @auth_required
        def gps_page():
            self.update_gps()
            show_new_form = request.args.get("add_new", 0)

            return app.jinja_env.get_template("gps.html").render(
                title=_("GPS"),
                show_new_form=show_new_form,
                lat=self.lat,
                lon=self.lon,
                altitude=self.altitude,
            )

        @app.route("/gps/update", methods=["POST"])
        @auth_required
        def gps_update():
            lat = request.form.get("latitudeDecimal")
            lon = request.form.get("longitudeDecimal")
            altitude = request.form.get("altitude")
            date_req = request.form.get("date")
            time_req = request.form.get("time")

            try:
                latitude = parse_measurement(lat, _("Latitude"), LATITUDE_LIMITS)
                longitude = parse_measurement(lon, _("Longitude"), LONGITUDE_LIMITS)
                height = parse_measurement(altitude, _("Altitude"), ALTITUDE_LIMITS)
                datetime_utc = None
                if time_req and date_req:
                    try:
                        datetime_obj = timez.parse(
                            f"{date_req} {time_req}", "%Y-%m-%d %H:%M:%S"
                        )
                    except ValueError:
                        raise ValueError(_("Date and time must be YYYY-MM-DD h:m:s"))
                    datetime_utc = datetime_obj.replace(tzinfo=timezone.utc)
            except ValueError as e:
                # Re-render with what was typed, the way /locations does.
                return app.jinja_env.get_template("gps.html").render(
                    title=_("GPS"),
                    show_new_form=0,
                    lat=lat,
                    lon=lon,
                    altitude=altitude,
                    error_message=str(e),
                )

            gps_lock(latitude, longitude, height)
            if datetime_utc is not None:
                time_lock(datetime_utc)
            logger.debug("GPS update: %s, %s", date_req, time_req)
            time.sleep(1)  # give the gps thread a chance to update
            return redirect("/")

        @app.route("/locations")
        @auth_required
        def locations_page():
            show_new_form = request.args.get("add_new", 0)
            cfg = config.Config()
            cfg.load_config()  # Ensure config is loaded
            return app.jinja_env.get_template("locations.html").render(
                title=_("Locations"),
                locations=cfg.locations.locations,
                show_new_form=show_new_form,
            )

        @app.route("/locations/add", methods=["POST"])
        @auth_required
        def location_add():
            try:
                name = (request.form.get("name") or "").strip()
                lat = parse_coordinate(request.form.get("latitude"), _("Latitude"))
                lon = parse_coordinate(request.form.get("longitude"), _("Longitude"))
                altitude = parse_coordinate(request.form.get("altitude"), _("Altitude"))
                error_in_m = parse_coordinate(
                    request.form.get("error_in_m", "0"), _("Error")
                )
                source = request.form.get("source", "Manual Entry")

                # Server-side validation
                if not name:
                    raise ValueError(_("Location name is required"))
                if not (-90 <= lat <= 90):
                    raise ValueError(_("Latitude must be between -90 and 90"))
                if not (-180 <= lon <= 180):
                    raise ValueError(_("Longitude must be between -180 and 180"))
                if not (-1000 <= altitude <= 10000):
                    raise ValueError(
                        _("Altitude must be between -1000 and 10000 meters")
                    )
                if not (0 <= error_in_m <= 10000):
                    raise ValueError(_("Error must be between 0 and 10000 meters"))

                from PiFinder.locations import Location

                new_location = Location(
                    name=name,
                    latitude=lat,
                    longitude=lon,
                    height=altitude,
                    error_in_m=error_in_m,
                    source=source,
                )

                cfg = config.Config()
                cfg.load_config()
                cfg.locations.add_location(new_location)
                cfg.save_locations()

                self.ui_queue.put("reload_config")
                return redirect("/locations")

            except ValueError as e:
                return app.jinja_env.get_template("locations.html").render(
                    title=_("Locations"),
                    locations=config.Config().locations.locations,
                    show_new_form=1,
                    error_message=str(e),
                )

        @app.route("/locations/rename/<int:location_id>", methods=["POST"])
        @auth_required
        def location_rename(location_id):
            try:
                cfg = config.Config()
                cfg.load_config()

                if not (0 <= location_id < len(cfg.locations.locations)):
                    raise ValueError("Invalid location ID")

                name = (request.form.get("name") or "").strip()
                lat = parse_coordinate(request.form.get("latitude"), _("Latitude"))
                lon = parse_coordinate(request.form.get("longitude"), _("Longitude"))
                altitude = parse_coordinate(request.form.get("altitude"), _("Altitude"))
                error_in_m = parse_coordinate(
                    request.form.get("error_in_m", "0"), _("Error")
                )
                source = request.form.get("source", "Manual Entry")

                # Server-side validation
                if not name:
                    raise ValueError(_("Location name is required"))
                if not (-90 <= lat <= 90):
                    raise ValueError(_("Latitude must be between -90 and 90"))
                if not (-180 <= lon <= 180):
                    raise ValueError(_("Longitude must be between -180 and 180"))
                if not (-1000 <= altitude <= 10000):
                    raise ValueError(
                        _("Altitude must be between -1000 and 10000 meters")
                    )
                if not (0 <= error_in_m <= 10000):
                    raise ValueError(_("Error must be between 0 and 10000 meters"))

                location = cfg.locations.locations[location_id]
                location.name = name
                location.latitude = lat
                location.longitude = lon
                location.height = altitude
                location.error_in_m = error_in_m
                location.source = source

                cfg.save_locations()
                self.ui_queue.put("reload_config")
                return redirect("/locations")

            except ValueError as e:
                return app.jinja_env.get_template("locations.html").render(
                    title=_("Locations"),
                    locations=config.Config().locations.locations,
                    show_new_form=0,
                    error_message=str(e),
                )

        @app.route("/locations/delete/<int:location_id>")
        @auth_required
        def location_delete(location_id):
            cfg = config.Config()
            cfg.load_config()
            if 0 <= location_id < len(cfg.locations.locations):
                location = cfg.locations.locations[location_id]
                cfg.locations.remove_location(location)
                cfg.save_locations()
                # Notify main process to reload config
                self.ui_queue.put("reload_config")
            return redirect("/locations")

        @app.route("/locations/set_default/<int:location_id>")
        @auth_required
        def location_set_default(location_id):
            cfg = config.Config()
            cfg.load_config()
            if 0 <= location_id < len(cfg.locations.locations):
                location = cfg.locations.locations[location_id]
                cfg.locations.set_default(location)
                cfg.save_locations()
                # Notify main process to reload config
                self.ui_queue.put("reload_config")
            return redirect("/locations")

        @app.route("/locations/load/<int:location_id>")
        @auth_required
        def location_load(location_id):
            cfg = config.Config()
            cfg.load_config()  # Ensure config is loaded
            if 0 <= location_id < len(cfg.locations.locations):
                location = cfg.locations.locations[location_id]
                gps_lock(location.latitude, location.longitude, location.height)
            return redirect("/locations")

        @app.route("/network/add", methods=["POST"])
        @auth_required
        def network_add():
            name = request.form.get("ssid", "")
            ssid_hex = request.form.get("ssid_hex", "")
            psk = request.form.get("psk", "")
            ssid = wifi_spec.form_ssid(name, ssid_hex)
            error = None
            if not wifi_spec.is_valid_ssid(ssid):
                error = _(
                    "The WiFi network name must have 1 to 32 bytes. A letter "
                    "with an accent uses 2 bytes."
                )
            elif psk and not wifi_spec.is_valid_psk(psk):
                error = _(
                    "The WiFi password must have 8 to 63 characters: letters "
                    "without accents, digits, spaces and symbols. A key of 64 "
                    "hexadecimal digits is also correct. Leave it empty for an "
                    "open network."
                )
            if error:
                # The name stays in the form. The password does not.
                return render_network_page(
                    show_new_form=1,
                    error_message=error,
                    new_ssid=name,
                    new_ssid_hex=ssid.hex() if ssid.hex() == ssid_hex else "",
                )
            key_mgmt = "WPA-PSK" if psk else "NONE"
            self.network.add_wifi_network(ssid, key_mgmt, psk)
            return redirect("/network")

        @app.route("/network/delete/<int:network_id>")
        @auth_required
        def network_delete(network_id):
            self.network.delete_wifi_network(network_id)
            return redirect("/network")

        @app.route("/network/update", methods=["POST"])
        @auth_required
        def network_update():
            wifi_mode = request.form.get("wifi_mode")
            ap_name = request.form.get("ap_name", "")
            # An empty field keeps the password of the access point.
            ap_password = request.form.get("ap_password") or None
            wifi_country = request.form.get("wifi_country", "")
            host_name = request.form.get("host_name")

            # Check all values first, so that an error changes nothing.
            error = None
            if not is_valid_ap_name(ap_name):
                error = _("The AP network name must have 1 to 32 characters.")
            elif ap_password and not is_valid_ap_passphrase(ap_password):
                error = _(
                    "The AP password must have 8 to 63 characters: letters "
                    "without accents, digits, spaces and symbols."
                )
            elif wifi_country and wifi_country not in pytz.country_names:
                error = _("Select a WiFi country from the list.")
            if error:
                return render_network_page(error_message=error)

            # The country and the access point come before the mode, so that an
            # access point that starts now has its password.
            country_ok = not wifi_country or self.network.set_wifi_country(wifi_country)
            if not self.network.set_access_point(
                ap_name, ap_password, reactivate=(wifi_mode != "Client")
            ):
                return render_network_page(
                    error_message=_("The access point settings were not saved.")
                )
            self.network.set_wifi_mode(wifi_mode)
            self.network.set_host_name(host_name)

            applied_host = self.network.get_host_name()
            return render_network_page(
                error_message=None
                if country_ok
                else _("The WiFi country was not saved."),
                status_message=_(
                    "Network settings updated — no restart needed. This device is "
                    "now reachable at http://{host}.local. If you changed the host "
                    "name, the previous address stops working, so reconnect there."
                ).format(host=applied_host),
            )

        def render_tools(**values):
            return app.jinja_env.get_template("tools.html").render(
                title=_("Tools"),
                debug_logging=utils.debug_logging_on(),
                telemetry_server=telemetry_remote.server_address() or "",
                **values,
            )

        @app.route("/tools/pwchange", methods=["POST"])
        @auth_required
        def password_change():
            current_password = request.form.get("current_password")
            new_passworda = request.form.get("new_passworda")
            new_passwordb = request.form.get("new_passwordb")

            if new_passworda == "" or current_password == "" or new_passwordb == "":
                return render_tools(
                    error_message=_("You must fill in all password fields"),
                )

            if new_passworda == new_passwordb:
                address = request.remote_addr or ""
                wait = login_throttle.start_attempt(address)
                if wait:
                    page = render_tools(
                        error_message=gettext(
                            "Too many incorrect passwords. Try again in {seconds} seconds."
                        ).format(seconds=wait),
                    )
                    return page, 429, {"Retry-After": str(wait)}
                if sys_utils.change_password(
                    "pifinder", current_password, new_passworda
                ):
                    login_throttle.success(address)
                    return render_tools(status_message=_("Password Changed"))
                else:
                    return render_tools(error_message=_("Incorrect current password"))
            else:
                return render_tools(error_message=_("New passwords do not match"))

        @app.route("/system/restart")
        @auth_required
        def system_restart():
            """
            Restarts the RPI system
            """
            stop_request.note("restart from the web page")
            sys_utils.restart_system()
            return "restarting"

        @app.route("/system/restart_pifinder")
        @auth_required
        def pifinder_restart():
            """
            Restarts just the PiFinder software
            """
            sys_utils.restart_pifinder()
            return "restarting"

        @app.route("/equipment")
        @auth_required
        def equipment():
            return app.jinja_env.get_template("equipment.html").render(
                title=_("Equipment"), equipment=config.Config().equipment
            )

        def equipment_page_error(message):
            """Render the equipment page with an error instead of raising.

            A hand-edited or stale URL carrying an index nobody owns used
            to reach the list and raise IndexError as a 500.
            """
            return app.jinja_env.get_template("equipment.html").render(
                title=_("Equipment"),
                equipment=config.Config().equipment,
                error_message=message,
            )

        @app.route("/equipment/set_active_instrument/<int:instrument_id>")
        @auth_required
        def set_active_instrument(instrument_id: int):
            cfg = config.Config()
            if not 0 <= instrument_id < len(cfg.equipment.telescopes):
                return equipment_page_error(_("No such instrument"))
            cfg.equipment.set_active_telescope(cfg.equipment.telescopes[instrument_id])
            cfg.save_equipment()
            self.ui_queue.put("reload_config")
            return app.jinja_env.get_template("equipment.html").render(
                title=_("Equipment"),
                equipment=cfg.equipment,
                success_message=cfg.equipment.active_telescope.make
                + " "
                + cfg.equipment.active_telescope.name
                + " "
                + _("set as active instrument."),
            )

        @app.route("/equipment/set_active_eyepiece/<int:eyepiece_id>")
        @auth_required
        def set_active_eyepiece(eyepiece_id: int):
            cfg = config.Config()
            if not 0 <= eyepiece_id < len(cfg.equipment.eyepieces):
                return equipment_page_error(_("No such eyepiece"))
            cfg.equipment.set_active_eyepiece(cfg.equipment.eyepieces[eyepiece_id])
            cfg.save_equipment()
            self.ui_queue.put("reload_config")
            return app.jinja_env.get_template("equipment.html").render(
                title=_("Equipment"),
                equipment=cfg.equipment,
                success_message=cfg.equipment.active_eyepiece.make
                + " "
                + cfg.equipment.active_eyepiece.name
                + " "
                + _("set as active eyepiece."),
            )

        @app.route("/equipment/import_from_deepskylog", methods=["POST"])
        @auth_required
        def equipment_import():
            username = request.form.get("dsl_name")
            cfg = config.Config()
            skipped = 0
            if username:
                instruments = pds.dsl_instruments(username)
                for instrument in instruments:
                    if instrument["type"] == 0:
                        # Skip the naked eye
                        continue

                    try:
                        make = instrument["instrument_make"]["name"]

                        obstruction_perc = instrument["obstruction_perc"]
                        if obstruction_perc is None:
                            obstruction_perc = 0

                        # Convert the html special characters (ampersand, quote, ...) in instrument["name"]
                        # to the corresponding character
                        instrument["name"] = instrument["name"].replace("&amp;", "&")
                        instrument["name"] = instrument["name"].replace("&quot;", '"')
                        instrument["name"] = instrument["name"].replace("&apos;", "'")
                        instrument["name"] = instrument["name"].replace("&lt;", "<")
                        instrument["name"] = instrument["name"].replace("&gt;", ">")

                        new_instrument = Telescope(
                            make=make,
                            name=instrument["name"],
                            aperture_mm=float(instrument["diameter"]),
                            focal_length_mm=float(
                                instrument["diameter"] * instrument["fd"]
                            ),
                            obstruction_perc=float(obstruction_perc),
                            mount_type=instrument["mount_type"]["name"].lower(),
                            flip_image=bool(instrument["flip_image"]),
                            flop_image=bool(instrument["flop_image"]),
                            reverse_arrow_a=False,
                            reverse_arrow_b=False,
                        )
                        check_equipment_limits(new_instrument, TELESCOPE_LIMITS)
                    except (ValueError, TypeError, KeyError) as e:
                        # An upstream record we can't make sense of is
                        # skipped, not written through into config.
                        logger.warning("Skipping DeepskyLog instrument: %s", e)
                        skipped += 1
                        continue

                    try:
                        cfg.equipment.telescopes.index(new_instrument)
                    except ValueError:
                        cfg.equipment.telescopes.append(new_instrument)

                # Add the eyepieces from deepskylog
                eyepieces = pds.dsl_eyepieces(username)
                for eyepiece in eyepieces:
                    try:
                        # Convert the html special characters (ampersand, quote, ...) in eyepiece["name"]
                        # to the corresponding character
                        eyepiece["name"] = eyepiece["name"].replace("&amp;", "&")
                        eyepiece["name"] = eyepiece["name"].replace("&quot;", '"')
                        eyepiece["name"] = eyepiece["name"].replace("&apos;", "'")
                        eyepiece["name"] = eyepiece["name"].replace("&lt;", "<")
                        eyepiece["name"] = eyepiece["name"].replace("&gt;", ">")

                        make = eyepiece["eyepiece_make"]["name"]

                        new_eyepiece = Eyepiece(
                            make=make,
                            name=eyepiece["name"],
                            focal_length_mm=float(eyepiece["focalLength"]),
                            afov=float(eyepiece["apparentFOV"]),
                            field_stop=float(eyepiece["field_stop_mm"]),
                        )
                        check_equipment_limits(new_eyepiece, EYEPIECE_LIMITS)
                    except (ValueError, TypeError, KeyError) as e:
                        logger.warning("Skipping DeepskyLog eyepiece: %s", e)
                        skipped += 1
                        continue

                    try:
                        cfg.equipment.eyepieces.index(new_eyepiece)
                    except ValueError:
                        cfg.equipment.add_eyepiece(new_eyepiece)

                cfg.save_equipment()
                self.ui_queue.put("reload_config")

            success_message = _(
                "Equipment Imported, restart your PiFinder to use this new data"
            )
            if skipped:
                success_message += " " + _(
                    "%s entries were skipped because DeepskyLog had no usable values for them."
                ) % str(skipped)
            return app.jinja_env.get_template("equipment.html").render(
                title=_("Equipment"),
                equipment=config.Config().equipment,
                success_message=success_message,
            )

        @app.route("/equipment/edit_eyepiece/<signed_int:eyepiece_id>")
        @auth_required
        def edit_eyepiece(eyepiece_id: int):
            eyepieces = config.Config().equipment.eyepieces
            if eyepiece_id >= 0:
                if eyepiece_id >= len(eyepieces):
                    return equipment_page_error(_("No such eyepiece"))
                eyepiece = eyepieces[eyepiece_id]
            else:
                # A new eyepiece starts blank rather than pre-filled with
                # zeros, which are not values any eyepiece may keep.
                eyepiece = submitted_eyepiece({})

            return app.jinja_env.get_template("edit_eyepiece.html").render(
                title=_("Edit Eyepiece"),
                eyepiece=eyepiece,
                eyepiece_id=eyepiece_id,
                limits=EYEPIECE_LIMITS,
            )

        @app.route("/equipment/add_eyepiece/<signed_int:eyepiece_id>", methods=["POST"])
        @auth_required
        def equipment_add_eyepiece(eyepiece_id: int):
            cfg = config.Config()

            try:
                eyepiece = eyepiece_from_form(request.form)
            except ValueError as e:
                # Hand the form back with the message and the values the
                # user typed, rather than claiming the save worked.
                return app.jinja_env.get_template("edit_eyepiece.html").render(
                    title=_("Edit Eyepiece"),
                    eyepiece=submitted_eyepiece(request.form),
                    eyepiece_id=eyepiece_id,
                    limits=EYEPIECE_LIMITS,
                    error_message=str(e),
                )

            try:
                if eyepiece_id >= 0:
                    cfg.equipment.update_eyepiece(eyepiece_id, eyepiece)
                else:
                    try:
                        index = cfg.equipment.eyepieces.index(eyepiece)
                        cfg.equipment.update_eyepiece(index, eyepiece)
                    except ValueError:
                        cfg.equipment.add_eyepiece(eyepiece)

                cfg.save_equipment()
                self.ui_queue.put("reload_config")
            except Exception as e:
                logger.exception("Error adding eyepiece")
                return app.jinja_env.get_template("equipment.html").render(
                    title=_("Equipment"),
                    equipment=config.Config().equipment,
                    error_message=_("Could not save eyepiece: %s") % e,
                )

            return app.jinja_env.get_template("equipment.html").render(
                title=_("Equipment"),
                equipment=config.Config().equipment,
                success_message=_("Eyepiece added, restart your PiFinder to use"),
            )

        @app.route("/equipment/delete_eyepiece/<int:eyepiece_id>")
        @auth_required
        def equipment_delete_eyepiece(eyepiece_id: int):
            cfg = config.Config()
            if not 0 <= eyepiece_id < len(cfg.equipment.eyepieces):
                return equipment_page_error(_("No such eyepiece"))
            cfg.equipment.eyepieces.pop(eyepiece_id)
            cfg.save_equipment()
            self.ui_queue.put("reload_config")
            return app.jinja_env.get_template("equipment.html").render(
                title=_("Equipment"),
                equipment=config.Config().equipment,
                success_message=_(
                    "Eyepiece Deleted, restart your PiFinder to remove from menu"
                ),
            )

        @app.route("/equipment/edit_instrument/<signed_int:instrument_id>")
        @auth_required
        def edit_instrument(instrument_id: int):
            telescopes = config.Config().equipment.telescopes
            if instrument_id >= 0:
                if instrument_id >= len(telescopes):
                    return equipment_page_error(_("No such instrument"))
                telescope = telescopes[instrument_id]
            else:
                # A new instrument starts blank rather than pre-filled with
                # zeros, which are not values any instrument may keep.
                telescope = submitted_telescope({"mount_type": MOUNT_TYPES[0]})

            return app.jinja_env.get_template("edit_instrument.html").render(
                title=_("Edit Instrument"),
                telescope=telescope,
                instrument_id=instrument_id,
                limits=TELESCOPE_LIMITS,
            )

        @app.route(
            "/equipment/add_instrument/<signed_int:instrument_id>", methods=["POST"]
        )
        @auth_required
        def equipment_add_instrument(instrument_id: int):
            cfg = config.Config()

            try:
                instrument = telescope_from_form(request.form)
            except ValueError as e:
                # Hand the form back with the message and the values the
                # user typed, rather than claiming the save worked.
                return app.jinja_env.get_template("edit_instrument.html").render(
                    title=_("Edit Instrument"),
                    telescope=submitted_telescope(request.form),
                    instrument_id=instrument_id,
                    limits=TELESCOPE_LIMITS,
                    error_message=str(e),
                )

            try:
                if instrument_id >= 0:
                    replace_telescope(cfg.equipment, instrument_id, instrument)
                else:
                    try:
                        index = cfg.equipment.telescopes.index(instrument)
                        replace_telescope(cfg.equipment, index, instrument)
                    except ValueError:
                        cfg.equipment.telescopes.append(instrument)

                cfg.save_equipment()
                self.ui_queue.put("reload_config")
            except Exception as e:
                logger.exception("Error adding instrument")
                return app.jinja_env.get_template("equipment.html").render(
                    title=_("Equipment"),
                    equipment=config.Config().equipment,
                    error_message=_("Could not save instrument: %s") % e,
                )

            return app.jinja_env.get_template("equipment.html").render(
                title=_("Equipment"),
                equipment=config.Config().equipment,
                success_message=_("Instrument Added, restart your PiFinder to use"),
            )

        @app.route("/equipment/delete_instrument/<int:instrument_id>")
        @auth_required
        def equipment_delete_instrument(instrument_id: int):
            cfg = config.Config()
            if not 0 <= instrument_id < len(cfg.equipment.telescopes):
                return equipment_page_error(_("No such instrument"))
            cfg.equipment.remove_telescope(instrument_id)
            cfg.save_equipment()
            self.ui_queue.put("reload_config")
            return app.jinja_env.get_template("equipment.html").render(
                title=_("Equipment"),
                equipment=config.Config().equipment,
                success_message=_(
                    "Instrument Deleted, restart your PiFinder to remove from menu"
                ),
            )

        def _tsv_response(observations, filename):
            response = make_response(observations)
            response.headers["Content-Disposition"] = f"attachment; filename={filename}"
            response.headers["Content-Type"] = "text/tsv"
            return response

        @app.route("/observations")
        @auth_required
        def obs_nights():
            obs_db = ObservationsDatabase()
            if request.args.get("download", 0) == "1":
                return _tsv_response(obs_db.observations_as_tsv(), "observations.tsv")

            nights = obs_db.get_nights()
            for night in nights:
                logs = obs_db.get_logs_by_night(night["night_key"])
                night["ticks"] = web_observations.strip_ticks(night, logs)
                night["hour_marks"] = web_observations.hour_marks(night)

            return app.jinja_env.get_template("obs_nights.html").render(
                title=_("Observations"),
                nights=nights,
                metadata=web_observations.night_summary(nights),
            )

        @app.route("/observations/night/<night_key>")
        @auth_required
        def obs_night(night_key):
            obs_db = ObservationsDatabase()
            if request.args.get("download", 0) == "1":
                return _tsv_response(
                    obs_db.observations_as_tsv(night_key=night_key),
                    f"observations_{night_key}.tsv",
                )

            logs = obs_db.get_logs_by_night(night_key)
            night = next(
                (n for n in obs_db.get_nights() if n["night_key"] == night_key),
                None,
            )
            if night is None:
                return redirect("/observations")

            night["ticks"] = web_observations.strip_ticks(night, logs)
            night["hour_marks"] = web_observations.hour_marks(night)
            return app.jinja_env.get_template("obs_night_log.html").render(
                title=_("Observing Night"),
                night=night,
                objects=web_observations.decorate_logs(logs),
            )

        @app.route("/observations/uncertain")
        @auth_required
        def obs_uncertain():
            obs_db = ObservationsDatabase()
            return app.jinja_env.get_template("obs_uncertain.html").render(
                title=_("Uncertain times"),
                objects=web_observations.decorate_logs(obs_db.get_uncertain_logs()),
                date_format=web_observations.FORM_DATE_FORMAT,
                time_format=web_observations.FORM_TIME_FORMAT,
                error=request.args.get("error"),
            )

        @app.route("/observations/log/<int:observation_id>/time", methods=["POST"])
        @auth_required
        def obs_set_time(observation_id):
            obs_db = ObservationsDatabase()
            log = obs_db.get_log(observation_id)
            if log is None:
                return redirect("/observations/uncertain")
            epoch = web_observations.form_epoch(
                request.form.get("date", ""),
                request.form.get("time", ""),
                log["timezone"],
            )
            if epoch is None:
                return redirect(f"/observations/uncertain?error={observation_id}")
            obs_db.set_observation_time(observation_id, epoch)
            return redirect("/observations/uncertain")

        @app.route("/observations/object/<catalog>/<int:sequence>")
        @auth_required
        def obs_object(catalog, sequence):
            obs_db = ObservationsDatabase()
            lookup = web_observations.ObjectLookup()
            obj = lookup.composite(catalog, sequence)
            if obj is None:
                # A listing whose catalog is no longer installed: the log
                # entries survive, the object behind them doesn't.
                return redirect("/observations")

            return app.jinja_env.get_template("obs_object.html").render(
                title=obj.display_name,
                object=obj,
                listings=lookup.other_listings(obj),
                logs=web_observations.decorate_logs(obs_db.get_object_history(obj)),
                has_image=web_observations.poss_image_path(obj) is not None,
                has_chart=web_observations.gaia_catalog_available(),
            )

        @app.route("/observations/object/<catalog>/<int:sequence>/image.jpg")
        @auth_required
        def obs_object_image(catalog, sequence):
            obj = web_observations.ObjectLookup().composite(catalog, sequence)
            path = None if obj is None else web_observations.poss_image_path(obj)
            if path is None:
                return "", 404
            return send_file(path, mimetype="image/jpeg")

        def _now_utc_source():
            """The time, and True when it comes from the GPS."""
            now = self.shared_state.datetime()
            if now is None:
                return datetime.datetime.now(timezone.utc), False
            if now.tzinfo is None:
                return now.replace(tzinfo=timezone.utc), True
            return now, True

        def _now_utc():
            return _now_utc_source()[0]

        def _satellites_redirect(message="", error=""):
            query = urlencode(
                [
                    (key, text)
                    for key, text in (("msg", message), ("err", error))
                    if text
                ]
            )
            return redirect("/satellites" + ("?" + query if query else ""))

        def _not_found(name):
            return _satellites_redirect(
                error=_("Not found: {norad}").format(norad=name)
            )

        @app.route("/satellites")
        @auth_required
        def satellites_page():
            now, time_from_gps = _now_utc_source()
            show_all = request.args.get("all", "0") == "1"
            max_mag = request.args.get("maxmag", type=float)
            if max_mag is None and not show_all:
                max_mag = web_satellites.DEFAULT_MAX_MAG
            location = self.shared_state.location()
            passes, cache = web_satellites.upcoming_passes(
                now, location, visible_only=not show_all, max_mag=max_mag
            )
            groups = web_satellites.group_status(now)
            tracked = satellite_data.load_tracked(now)
            return app.jinja_env.get_template("satellites.html").render(
                title=_("Satellites"),
                passes=passes,
                cache=cache,
                show_all=show_all,
                max_mag=max_mag,
                groups=groups,
                catalog=web_satellites.catalog_summary(groups, tracked),
                user_satellites=web_satellites.own_rows("user", now, tracked),
                corrected_satellites=web_satellites.own_rows("corrected", now, tracked),
                sky_now=web_satellites.sky_now(now, location, tracked),
                time_from_gps=time_from_gps,
                now_utc=now.strftime("%Y-%m-%d %H:%M"),
                status_message=request.args.get("msg", ""),
                error_message=request.args.get("err", ""),
            )

        @app.route("/satellites/add", methods=["POST"])
        @auth_required
        def satellites_add():
            too_large = _("The file is too large. The limit is 1 MB.")
            limit = web_satellites.MAX_UPLOAD_BYTES
            # The request holds the file and the other form fields.
            if (request.content_length or 0) > 2 * limit:
                return _satellites_redirect(error=too_large)
            text = request.form.get("elements", "")
            upload = request.files.get("file")
            if upload is not None and upload.filename:
                content = upload.read(limit + 1)
                if len(content) > limit:
                    return _satellites_redirect(error=too_large)
                text += "\n" + content.decode("utf-8", errors="replace")
            found, errors = web_satellites.add_elements(
                text,
                name=request.form.get("name", ""),
                norad=request.form.get("norad", ""),
                std_mag=request.form.get("std_mag", ""),
            )
            message = ""
            if found:
                message = _("Saved {count}: {names}").format(
                    count=len(found), names=", ".join(e.name for e in found[:10])
                )
            if not found and not errors:
                errors = [_("Paste element sets or give a NORAD number")]
            return _satellites_redirect(message, "; ".join(errors[:10]))

        @app.route(
            "/satellites/delete/<int:norad_id>",
            methods=["POST"],
            defaults={"kind": "user"},
        )
        @app.route(
            "/satellites/corrected/delete/<int:norad_id>",
            methods=["POST"],
            defaults={"kind": "corrected"},
        )
        @auth_required
        def satellites_delete(norad_id, kind):
            if satellite_data.delete_element(kind, norad_id):
                return _satellites_redirect(_("Deleted {norad}").format(norad=norad_id))
            return _not_found(norad_id)

        @app.route("/satellites/refresh", methods=["POST"])
        @auth_required
        def satellites_refresh():
            """Update one group, or each selected group without a group."""
            group = request.form.get("group", "")
            groups = None
            if group:
                if group not in satellite_data.CELESTRAK_GROUPS:
                    return _not_found(group)
                if not satellite_data.load_selection().group_enabled(group):
                    return _satellites_redirect(
                        error=_("Select {name} first").format(name=group)
                    )
                groups = (group,)
            # The file times come from the system clock, so the check of the
            # last download uses the system clock too.
            result = satellite_data.refresh_groups(
                datetime.datetime.now(timezone.utc), force=True, groups=groups
            )
            return _satellites_redirect(*web_satellites.refresh_message(result))

        @app.route("/satellites/enable", methods=["POST"])
        @auth_required
        def satellites_enable():
            """Select a group, or enable or disable one satellite of the user.

            A selected group without a file downloads at once.
            """
            kind = request.form.get("kind", "")
            name = request.form.get("id", "")
            enabled = request.form.get("enabled", "0") == "1"
            try:
                web_satellites.set_enabled(kind, name, enabled)
            except ValueError:
                return _not_found(name)
            if not enabled:
                return _satellites_redirect(_("Disabled {name}").format(name=name))
            message = _("Enabled {name}").format(name=name)
            error = ""
            if kind == "group":
                result = web_satellites.download_if_missing(
                    name, datetime.datetime.now(timezone.utc)
                )
                if result is not None:
                    downloaded, error = web_satellites.refresh_message(result)
                    if downloaded:
                        message += ". " + downloaded
            return _satellites_redirect(message, error)

        @app.route("/satellites/show/<int:norad_id>", methods=["POST"])
        @auth_required
        def satellites_show(norad_id):
            """Open the satellite on the PiFinder, as a push from a planetarium."""
            now = _now_utc()
            detail = web_satellites.satellite_detail(
                norad_id, now, self.shared_state.location(), days=0.0
            )
            if detail is None or not detail["enabled"]:
                return _not_found(norad_id)
            ra, dec = (
                (detail["now"]["ra"], detail["now"]["dec"])
                if detail["now"]
                else (0.0, 0.0)
            )
            obj = satellite_data.make_object(norad_id, detail["name"], ra, dec)
            self.shared_state.ui_state().add_recent(obj)
            self.shared_state.ui_state().set_new_pushto(True)
            self.ui_queue.put("push_object")
            return redirect(f"/satellites/{norad_id}")

        @app.route("/satellites/<int:norad_id>")
        @auth_required
        def satellite_page(norad_id):
            now, time_from_gps = _now_utc_source()
            detail = web_satellites.satellite_detail(
                norad_id, now, self.shared_state.location()
            )
            if detail is None:
                return _not_found(norad_id)
            return app.jinja_env.get_template("satellite.html").render(
                title=detail["name"],
                sat=detail,
                time_from_gps=time_from_gps,
                now_utc=now.strftime("%Y-%m-%d %H:%M"),
            )

        @app.route("/api/satellites/passes")
        @auth_required
        def satellites_api_passes():
            passes, cache = web_satellites.upcoming_passes(
                _now_utc(),
                self.shared_state.location(),
                visible_only=request.args.get("all", "0") != "1",
            )
            return jsonify(
                {
                    "state": cache.get("state") if cache else None,
                    "computed": cache.get("computed") if cache else None,
                    "passes": passes,
                }
            )

        @app.route("/observations/object/<catalog>/<int:sequence>/chart.png")
        @auth_required
        def obs_object_chart(catalog, sequence):
            obj = web_observations.ObjectLookup().composite(catalog, sequence)
            if obj is None:
                return "", 404

            fov = request.args.get("fov", type=float) or 1.0
            chart = web_observations.render_chart(
                obj, config.Config(), self.shared_state, fov=fov
            )
            if chart is None:
                # The catalog is absent or still loading in the background;
                # a later request finds it ready.
                return "", 404
            return send_file(io.BytesIO(chart), mimetype="image/png")

        @app.route("/observations/<session_id>")
        @auth_required
        def obs_session(session_id):
            obs_db = ObservationsDatabase()
            if request.args.get("download", 0) == "1":
                return _tsv_response(
                    obs_db.observations_as_tsv(session_id),
                    f"observations_{session_id}.tsv",
                )

            # Sessions are software runs, not nights; a link to one lands on
            # the night it was part of.
            night_key = obs_db.night_key_for_session(session_id)
            if night_key is None:
                return redirect("/observations")
            return redirect(f"/observations/night/{night_key}")

        def render_mount(cfg, error_message=None, form=None, status_message=None):
            values = mount_settings.MountSettings.from_config(cfg).as_dict()
            if form is not None:
                # Show what was typed after an error.
                values.update({k: form.get(k, "") for k in values})
                values["enabled"] = form.get("enabled") == "on"
                values["limit_override"] = form.get("limit_override") == "on"
                values["recenter"] = form.get("recenter") == "on"
                values["tracking"] = form.get("tracking") == "on"
                values["sync"] = form.get("sync") == "on"
            manufacturers: dict[str, list[str]] = {}
            for model in indi_drivers.mount_models():
                manufacturers.setdefault(model.manufacturer, []).append(model.label)
            status = self.shared_state.mount_status()
            local_now = self.shared_state.local_datetime()
            report = report_sections(
                status,
                self.shared_state.mount_info(),
                mount_settings.MountSettings.from_config(cfg),
                self.shared_state.location(),
                self.shared_state.utc_datetime(),
                None if local_now is None else local_now.tzinfo,
            )
            return app.jinja_env.get_template("mount.html").render(
                title=_("Mount"),
                values=values,
                manufacturers=manufacturers,
                usb_ports=mount_settings.usb_port_choices(),
                baud_rates=mount_settings.BAUD_RATES,
                alt_range=mount_settings.ALT_RANGE,
                min_alt_off=mount_settings.MIN_ALT_OFF,
                max_alt_off=mount_settings.MAX_ALT_OFF,
                pointing_models=mount_settings.MODEL_CHOICES,
                presets=mount_settings.presets(cfg),
                clients=mount_settings.wifi_clients(),
                status_lines=status_lines(status),
                connected=is_connected(status),
                parked=status is not None and status.parked,
                report=report,
                error_message=error_message,
                status_message=status_message,
            )

        def apply_mount_settings(cfg, settings):
            for option, value in settings.options().items():
                cfg.set_option(option, value)
            # The main process reloads the config and the mount process
            # applies the settings at once.
            self.ui_queue.put("reload_config")

        @app.route("/mount")
        @auth_required
        def mount_page():
            return render_mount(config.Config())

        @app.route("/mount/update", methods=["POST"])
        @auth_required
        def mount_update():
            cfg = config.Config()
            try:
                settings = mount_settings.settings_from_form(request.form)
                if request.form.get("action") == "save_preset":
                    preset = mount_settings.save_preset(
                        cfg, request.form.get("preset_name", ""), settings
                    )
                    message = _("Preset {name} saved, settings applied").format(
                        name=preset.name
                    )
                else:
                    message = _("Settings applied")
            except ValueError as e:
                return render_mount(cfg, str(e), request.form)
            apply_mount_settings(cfg, settings)
            return render_mount(cfg, status_message=message)

        @app.route("/mount/preset/apply", methods=["POST"])
        @auth_required
        def mount_preset_apply():
            cfg = config.Config()
            preset = mount_settings.find_preset(cfg, request.form.get("name", ""))
            if preset is None:
                return render_mount(cfg, _("Unknown preset"))
            settings = preset.apply(mount_settings.MountSettings.from_config(cfg))
            apply_mount_settings(cfg, settings)
            return render_mount(
                cfg,
                status_message=_("Preset {name} applied").format(name=preset.name),
            )

        @app.route("/mount/park", methods=["POST"])
        @auth_required
        def mount_park():
            # The main process sends the command to the mount process.
            self.ui_queue.put("mount_park")
            return render_mount(config.Config(), status_message=_("Parking"))

        @app.route("/mount/unpark", methods=["POST"])
        @auth_required
        def mount_unpark():
            self.ui_queue.put("mount_unpark")
            return render_mount(config.Config(), status_message=_("Unparking"))

        @app.route("/mount/preset/delete", methods=["POST"])
        @auth_required
        def mount_preset_delete():
            cfg = config.Config()
            name = request.form.get("name", "")
            mount_settings.delete_preset(cfg, name)
            return render_mount(
                cfg, status_message=_("Preset {name} deleted").format(name=name)
            )

        @app.route("/tools")
        @auth_required
        def tools():
            return render_tools()

        @app.route("/tools/telemetry_server", methods=["POST"])
        @auth_required
        def tools_telemetry_server():
            address = request.form.get("telemetry_server", "")
            if telemetry_remote.set_server_address(address):
                return render_tools(status_message=_("Telemetry server saved"))
            return render_tools(error_message=_("Telemetry server not saved"))

        @app.route("/logs")
        @auth_required
        def logs_page():
            return app.jinja_env.get_template("logs.html").render(
                title=_("Logs"), debug_logging=utils.debug_logging_on()
            )

        @app.route("/logs/stream")
        @auth_required
        def stream_logs():
            """
            The new lines of pifinder.log after ``position``, a byte offset.
            Position 0, or a position after the end (the log rotated), gives
            the last STREAM_FIRST_LINES lines and ``reset``. One answer has
            at most STREAM_MAX_BYTES, so that a large log cannot block the
            server. Bytes are decoded with "replace": a cut UTF-8 character
            cannot stop the stream.
            """
            try:
                position = max(0, int(request.args.get("position", 0)))
            except ValueError:
                position = 0
            try:
                with open(utils.data_dir / "pifinder.log", "rb") as f:
                    size = f.seek(0, io.SEEK_END)
                    reset = position == 0 or position > size
                    start = max(0, size - STREAM_TAIL_BYTES) if reset else position
                    f.seek(start)
                    data = f.read(STREAM_MAX_BYTES)
            except FileNotFoundError:
                return jsonify({"logs": [], "position": 0, "file_not_found": True})
            except OSError as e:
                logs_logger.error("Cannot read the log: %s", e)
                return jsonify({"logs": [], "position": position})
            # Only whole lines. The rest comes with the next poll, except a
            # line that is longer than one answer.
            end = data.rfind(b"\n") + 1
            if end == 0 and len(data) == STREAM_MAX_BYTES:
                end = len(data)
            lines = data[:end].decode("utf-8", "replace").splitlines()
            if reset:
                # The tail starts in a line. Show only whole lines.
                lines = lines[1:] if start > 0 else lines
                lines = lines[-STREAM_FIRST_LINES:]
            return jsonify({"logs": lines, "position": start + end, "reset": reset})

        download_sem = threading.Semaphore(1)

        @app.route("/logs/download")
        @app.route("/diagnostics/download")
        @auth_required
        def download_diagnostics():
            if not download_sem.acquire(blocking=False):
                return (
                    render_tools(
                        error_message=_(
                            "A diagnostics file is already being created. Please wait and try again."
                        )
                    ),
                    503,
                    {"Retry-After": "10"},
                )
            bundle = None
            try:
                # A file in the data folder, because /tmp is a small RAM disk on
                # the device. The file has no name, and it is deleted when the
                # response closes it.
                bundle = tempfile.TemporaryFile(dir=utils.data_dir)
                diag_report.write_bundle(bundle, self.shared_state)
            except Exception as e:
                if bundle is not None:
                    bundle.close()
                logger.exception("Cannot make the diagnostics zip: %s", e)
                return render_tools(error_message=_("Cannot make the diagnostics file"))
            finally:
                download_sem.release()
            bundle.seek(0)
            return send_file(
                bundle,
                as_attachment=True,
                download_name=diag_report.bundle_name(),
                mimetype="application/zip",
            )

        @app.route("/diagnostics/debug", methods=["POST"])
        @auth_required
        def set_debug_logging():
            on = request.form.get("on") == "1"
            try:
                utils.set_debug_logging(on)
            except OSError as e:
                logger.warning("Could not change debug logging: %s", e)
                return (
                    jsonify(
                        {"error": str(e), "debug_logging": utils.debug_logging_on()}
                    ),
                    500,
                )
            # WARNING, so that the default log shows when debug was on.
            logger.warning("Debug logging %s", "on" if on else "off")
            return jsonify({"debug_logging": utils.debug_logging_on()})

        @app.route("/logs/configs")
        @auth_required
        def list_log_configs():
            """Return all available logconf_*.json presets with display names."""
            active = utils.active_logconf_name()
            configs = []
            for name in utils.available_logconfs():
                stem = name[len("logconf_") : -len(".json")]
                configs.append(
                    {
                        "file": name,
                        "name": stem.replace("_", " ").title(),
                        "active": name == active,
                    }
                )
            return jsonify({"configs": configs})

        @app.route("/logs/switch_config", methods=["POST"])
        @auth_required
        def switch_log_config():
            """Saves the chosen preset. Each process applies it within seconds."""
            logconf_file = request.form.get("logconf_file", "").strip()
            try:
                utils.set_active_logconf(logconf_file)
                logger.info("Switched log config to %s", logconf_file)
            except (ValueError, FileNotFoundError):
                return jsonify(
                    {"status": "error", "message": "Invalid log config file name"}
                )
            except Exception as e:
                logger.error("Failed to switch log config: %s", e)
                return jsonify({"status": "error", "message": str(e)})
            return jsonify({"status": "ok"})

        @app.route("/logs/upload_config", methods=["POST"])
        @auth_required
        def upload_log_config():
            """Upload a new logconf_*.json file."""
            upload = request.files.get("config_file")
            if not upload:
                logger.warning("No file provided for log config upload")
                return jsonify({"status": "error", "message": "No file provided"})
            filename = os.path.basename(upload.filename or "")
            if not utils.is_logconf_name(filename):
                logger.warning("Invalid log config file name: %s", filename)
                return jsonify(
                    {
                        "status": "error",
                        "message": "File must be named logconf_<name>.json",
                    }
                )
            if utils.find_logconf(filename) is not None:
                logger.warning("Log config file already exists: %s", filename)
                return jsonify(
                    {
                        "status": "error",
                        "message": f"File already exists: {filename}",
                    }
                )
            try:
                utils.user_logconf_dir.mkdir(parents=True, exist_ok=True)
                upload.save(str(utils.user_logconf_dir / filename))
                logger.info("Uploaded log config: %s", filename)
                return jsonify({"status": "ok", "file": filename})
            except Exception as e:
                logger.error("Failed to save uploaded log config: %s", e)
                return jsonify({"status": "error", "message": str(e)})

        @app.route("/data")
        @auth_required
        def data_page():
            return app.jinja_env.get_template("data.html").render(
                title=_("Data"),
                start_path=request.args.get("path", ""),
                start_pattern=request.args.get("pattern", ""),
            )

        def data_error(exc, status=400):
            return jsonify({"status": "error", "message": str(exc)}), status

        @app.route("/data/api/list")
        @auth_required
        def data_list():
            try:
                root = data_browser.data_root()
                listing = data_browser.list_dir(
                    root,
                    request.args.get("path", ""),
                    request.args.get("pattern", ""),
                )
                listing["shortcuts"] = data_browser.shortcuts(root)
                listing["status"] = "ok"
                return jsonify(listing)
            except data_browser.DataPathError as e:
                return data_error(e, 404)

        @app.route("/data/api/mkdir", methods=["POST"])
        @auth_required
        def data_mkdir():
            body = request.get_json(silent=True) or {}
            try:
                new_path = data_browser.make_dir(
                    data_browser.data_root(),
                    body.get("path", ""),
                    body.get("name", ""),
                )
                return jsonify({"status": "ok", "path": new_path})
            except (data_browser.DataPathError, OSError) as e:
                return data_error(e)

        @app.route("/data/api/upload", methods=["POST"])
        @auth_required
        def data_upload():
            rel_path = request.form.get("path", "")
            files = request.files.getlist("files")
            if not files:
                return data_error(_("No file provided"))
            saved = []
            try:
                for upload in files:
                    saved.append(
                        data_browser.save_upload(
                            data_browser.data_root(),
                            rel_path,
                            upload.filename or "",
                            upload.stream,
                        )
                    )
            except (data_browser.DataPathError, OSError) as e:
                logger.warning("Data upload failed: %s", e)
                return data_error(e)
            logger.info("Data upload: %s", ", ".join(saved))
            return jsonify({"status": "ok", "saved": saved})

        @app.route("/data/api/delete", methods=["POST"])
        @auth_required
        def data_delete():
            body = request.get_json(silent=True) or {}
            paths = body.get("paths")
            if paths is None:
                paths = [body.get("path", "")]
            deleted = []
            try:
                for rel_path in paths:
                    data_browser.delete(data_browser.data_root(), rel_path)
                    deleted.append(rel_path)
            except (data_browser.DataPathError, OSError) as e:
                logger.warning("Data delete failed: %s", e)
                return data_error(e)
            logger.info("Data delete: %s", ", ".join(deleted))
            return jsonify({"status": "ok", "deleted": deleted})

        @app.route("/data/api/view")
        @auth_required
        def data_view():
            try:
                result = data_browser.read_text(
                    data_browser.data_root(), request.args.get("path", "")
                )
                result["status"] = "ok"
                return jsonify(result)
            except data_browser.DataPathError as e:
                return data_error(e, 404)

        @app.route("/data/download")
        @auth_required
        def data_download():
            rel_path = request.args.get("path", "")
            root = data_browser.data_root()
            try:
                target = data_browser.resolve(root, rel_path)
                if target.is_dir():
                    zip_file, name = data_browser.zip_dir(root, rel_path)
                    return send_file(
                        zip_file,
                        as_attachment=True,
                        download_name=name,
                        mimetype="application/zip",
                    )
                file_path = data_browser.file_for_download(root, rel_path)
                return send_file(
                    file_path, as_attachment=True, download_name=file_path.name
                )
            except data_browser.DataPathError as e:
                return data_error(e, 404)

        @app.route("/tools/backup")
        @auth_required
        def tools_backup():
            # In memory, so that the zip is not in the guest share. Only this
            # backup has the WiFi secrets: the user logged in for it.
            backup = io.BytesIO()
            sys_utils.write_backup(backup, self.network)
            backup.seek(0)
            return send_file(
                backup,
                as_attachment=True,
                download_name="PiFinder_backup.zip",
                mimetype="application/zip",
            )

        @app.route("/tools/restore", methods=["POST"])
        @auth_required
        def tools_restore():
            backup_file = request.files.get("backup_file")
            if backup_file:
                try:
                    settings = sys_utils.restore_userdata(backup_file.stream)
                except zipfile.BadZipFile:
                    return render_tools(
                        error_message=_("The file is not a PiFinder backup.")
                    )
                sys_utils.apply_settings(self.network, settings)

            return app.jinja_env.get_template("restart_pifinder.html").render(
                title=_("Restart PiFinder")
            )

        register_dev_routes(app, self.shared_state, self.ui_queue, auth_required)

        @app.route("/key_callback", methods=["POST"])
        @auth_required
        def key_callback():
            button = request.json.get("button")
            if button in self.button_dict:
                self.key_callback(self.button_dict[button])
            else:
                self.key_callback(int(button))
            return jsonify({"message": "success"})

        @app.route("/api/current-selection")
        @auth_required
        def current_selection():
            """
            Returns information about the currently active UI item for testing purposes
            """
            try:
                ui_state_data = self.shared_state.current_ui_state()
                if ui_state_data is None:
                    return jsonify({"error": "UI state not available"})

                return jsonify(ui_state_data)

            except Exception as e:
                logger.error(f"Error getting current UI state: {e}")
                return jsonify({"error": str(e)})

        @app.route("/image")
        def serve_pil_image():
            # The same PNG as /api/screen
            png = screen_png(self.shared_state, self.display_resolution)
            return send_file(io.BytesIO(png), mimetype="image/png")

        # # If you want to see a log of all requests for debugging, you can uncomment this:
        # @app.after_request
        # def log_request(response):
        #     logger.debug(
        #         "%s %s %s", request.method, request.path, response.status_code
        #     )
        #     return response

        try:
            register_api_routes(app, self, require_auth=False)
        except Exception:
            logger.exception("Failed to register API extension routes")

        @auth_required
        def gps_lock(lat: float = 50, lon: float = 3, altitude: float = 10):
            msg = (
                "fix",
                {
                    "lat": lat,
                    "lon": lon,
                    "altitude": altitude,
                    "error_in_m": 0,
                    "source": "WEB",
                    "lock": True,
                },
            )
            self.gps_queue.put(msg)
            log_position(logger, logging.DEBUG, "Location from the web", msg[1])

        def time_lock(time=timez.local_now()):
            msg = ("time", time)
            self.gps_queue.put(msg)
            logger.debug("Time from the web: %s", time)

        # Store the app reference for running
        self.app = app

    def run(self):
        # If the PiFinder software is running as a service
        # it can grab port 80.  If not, it needs to use 8080
        try:
            waitress_serve(self.app, host="0.0.0.0", port=80)
            logger.info("Webserver started on port 80")
        except (PermissionError, OSError) as e:
            logger.debug(f"Permission denied on port 80, trying 8080. {e}")
            try:
                waitress_serve(self.app, host="0.0.0.0", port=8080)
                logger.info("Webserver started on port 8080")
            except Exception as e2:
                logger.exception(f"Failed to start server on port 8080. {e2}")
                raise
        logger.debug("Webserver is running")

    def key_callback(self, key):
        self.keyboard_queue.put(key)

    def update_gps(self):
        """Update GPS information"""
        location = self.shared_state.location()

        if location.lock is True:
            self.gps_locked = True
            self.lat = location.lat
            self.lon = location.lon
            self.altitude = location.altitude
        else:
            self.gps_locked = False
            self.lat = None
            self.lon = None
            self.altitude = None


def run_server(
    keyboard_queue,
    ui_queue,
    gps_queue,
    shared_state,
    log_queue,
    verbose=False,
    display_resolution=(128, 128),
):
    MultiprocLogging.configurer(log_queue)
    server = Server(
        keyboard_queue,
        ui_queue,
        gps_queue,
        shared_state,
        verbose,
        display_resolution=display_resolution,
    )
    server.run()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="PiFinder Flask Web Server with i18n support"
    )
    parser.add_argument("--debug", action="store_true", help="Enable debug logging")
    parser.add_argument(
        "--port", type=int, default=8080, help="Port to run server on (default: 8080)"
    )
    parser.add_argument(
        "--host", default="0.0.0.0", help="Host to bind to (default: 0.0.0.0)"
    )

    args = parser.parse_args()

    # Setup basic logging for standalone mode
    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s %(name)s:%(levelname)s:%(message)s",
    )

    logger.info("Starting PiFinder Server in standalone mode")

    # Create a single queue for command line testing
    test_queue: multiprocessing.Queue = multiprocessing.Queue()

    # Create server with mock components
    server = Server(
        keyboard_queue=test_queue,
        ui_queue=test_queue,
        gps_queue=test_queue,
        shared_state=MockSharedState(),
        is_debug=args.debug,
    )

    # Override the default port behavior for command line usage
    try:
        logger.info("Starting web server.")
        server.run()
    except KeyboardInterrupt:
        logger.info("Server stopped by user")
    except Exception as e:
        logger.error(f"Server failed to start: {e}")
        sys.exit(1)
