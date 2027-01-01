"""
Crash-only smoke harness for the PiFinder UI modules.

Goal: instantiate every on-device screen and exercise every ``key_*`` method
(plus ``update`` / display-mode cycling). A case passes if nothing raises --
there is *no* assertion about rendered pixels. This is a broad safety net for
import / construction / key-handler regressions across all UI modules, built
with as little mocking as possible.

How it works (see ``docs/ax/ui.md`` section 9 for the construction recipe):

* Discovery walks the real ``menu_structure.pifinder_menu`` tree and yields a
  case for *every node that carries a "class" key* -- so each distinct
  ``item_definition`` (all the ``UITextMenu`` menus, every ``UIObjectList``
  source, ...) is exercised with its real config. An explicit list of fixtures
  covers the modules that are only pushed dynamically at runtime
  (``UIObjectDetails``, ``UILog``, ``UIDateEntry``, the SQM tools).
* Construction goes through a real ``MenuManager`` with real dependencies: a
  headless display, a directly-instantiated ``SharedStateObj`` (+ ``UIState``),
  a real ``Config`` and a real ``Catalogs`` built from the bundled DB.
* Each module is exercised twice -- ``cold`` (fresh shared state) and ``warm``
  (a representative ``PointingEstimate`` from a camera solve, published via
  ``set_solution``) -- to cover the "no solve yet" and "solved"
  branches modules guard on.
* Because the real ``add_to_stack`` callback is wired in, modules a handler
  pushes onto the stack as a side effect get swept too (bounded).

Mocking is confined to narrow off-device / hardware boundaries, each in its own
autouse session fixture:
  * ``sys_utils`` -> inert mock. It is the OS/hardware action layer (shutdown,
    restart_system, switch_cam_*, wifi switches); the key sweep selects menu
    items that fire these, which on a Pi would reboot/reconfigure the device.
  * ``UISoftware``'s live GitHub version fetch (``requests.get``).
  * ``/boot/config.txt`` read in ``callbacks.get_camera_type`` (Pi-only file).
  * the comet catalog's background network download during catalog build.
  * ``time.sleep`` -> no-op (the SQM wizards are per-update capture state
    machines that sleep on every frame; otherwise the sweep takes minutes).
All UI logic itself stays real. (``UIStatus``'s ``/sys`` read is already
``try/except``-guarded.) ``UIChart`` / ``UIAlign`` need ``hip_main.dat``,
which ships in the repo under ``astro_data/``; those cases skip
if it is ever missing.

Run from ``python/`` (paths in ``PiFinder.utils`` are relative to CWD):
    pytest -m integration tests/test_ui_modules.py
    nox -s ui_tests
"""

import builtins
import copy
import datetime
import importlib
import io
import math
import pkgutil
import queue
import shutil
import threading
import time
from typing import Iterator
from unittest import mock
from unittest.mock import Mock


import pytest
from PIL import Image

# Installs the ``_()`` gettext builtin that the UI modules and menu_structure
# rely on. MUST precede any ``PiFinder.ui`` import.
import PiFinder.i18n  # noqa: F401

import PiFinder.ui as ui_pkg
from PiFinder import data_packs, object_images, utils
from PiFinder.catalogs import CatalogBuilder, CatalogFilter, Catalogs
from PiFinder.config import Config
from PiFinder.displays import get_display
from PiFinder.state import Location, SharedStateObj, UIState
from PiFinder.types.positioning import (
    Pointing,
    PointingAxis,
    PointingEstimate,
    PointingMatrix,
    SolveDiagnostics,
    SolveSource,
)
from PiFinder.keyboard_interface import KeyboardInterface
from PiFinder.object_images import poss_provider
from PiFinder.object_images.image_base import ImageType
from PiFinder.ui import callbacks, menu_structure, mount_page, object_details
from PiFinder.ui.base import UIModule
from PiFinder.ui.menu_manager import MenuManager, find_menu_by_label
from PiFinder.ui.mount_status import UIMountStatus
from PiFinder.ui.nexus_align import UINexusAlign
from PiFinder.ui.point_model import UIPointModel

# Dynamic-only module classes (pushed at runtime, never as static tree nodes).
from PiFinder.ui.object_details import UIObjectDetails
from PiFinder.ui.object_list import SortOrder, UIObjectList
from PiFinder.nearby import NEAREST_LIST_CAP
from PiFinder.object_sequence import ObjectSequence
from PiFinder.state_snapshot import StateSnapshot
from PiFinder.mount_client.control import local_sidereal_deg
from PiFinder.types.mount import (
    BUILD_DONE,
    BUILD_FAILED,
    BUILD_RUNNING,
    BUILD_STOPPED,
    MODEL_LEARNING,
    MODEL_READY,
    ModelBuild,
    MountInfo,
    MountStatus,
    NexusAlign,
    PIER_EAST,
    PIER_WEST,
    PointingModelInfo,
    ROTATION_DONE,
    ROTATION_REFUSED,
    ROTATION_STALE,
    ROTATION_STOPPED,
    ROTATION_TURNING,
    WAIT_LOWER,
    WAIT_PUSH,
    WAIT_SOLVE,
    WAIT_STILL,
)
from PiFinder.ui import polar_align
from PiFinder.ui.log import UILog
from PiFinder.ui.polar_align import PAState, UIPolarAlign, wrap180
from PiFinder.ui.dateentry import UIDateEntry
from PiFinder.ui.sqm_calibration import UISQMCalibration
from PiFinder.ui.sqm_sweep import UISQMSweep


# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #

# command_queues keys main.py wires up; modules .put() onto these (no consumer)
_COMMAND_QUEUE_KEYS = (
    "camera",
    "console",
    "ui_queue",
    "align_command",
    "align_response",
    "gps",
    "mountcontrol",
)

# Modules that need the Hipparcos catalogue to construct (build plot.Starfield)
_HIP_REQUIRED = {"UIChart", "UIAlign"}

# Modules the generic sweep can't fairly exercise, with the reason. These are
# still constructed and covered by the completeness guard -- only the key sweep
# is skipped. UIAlign is a stateful alignment wizard: its update()/key handlers
# assume a live solve has populated self.solution and self.visible_stars via a
# prior successful starfield plot, which a generic isolated sweep
# can't provide. It warrants dedicated alignment-flow tests instead.
_SWEEP_SKIP: dict[str, str] = {
    "UIAlign": "needs a live solve + alignment-star sequence; "
    "cover via dedicated tests",
}

# UIModule subclasses that are intentionally *not* exercised, with the reason.
# Keeps the completeness guard (test_all_ui_modules_covered) honest.
_COVERAGE_SKIP: dict[str, str] = {
    "UIMountTask": "base of UIPointModel and UINexusAlign",
    "UIReleaseNotes": (
        "Pushed onto the stack by UISoftware's Notes action with a "
        "notes-payload item_definition; not reachable from the menu tree "
        "and needs live update-channel state to construct."
    ),
    "UIValueScreen": (
        "Base class without an update(). Its subclass UIWiFiConnect is "
        "in the menu tree."
    ),
    "UIWebLogin": (
        "Opened with RIGHT on UIWiFiConnect; not a menu entry. See test_web_login.py."
    ),
    "ListWrap": "The base class of the menus and the object page, not a screen.",
}

# Bound on the auto-sweep so a handler that keeps pushing modules
# can't run away.
_MAX_SWEEP_MODULES = 80


# --------------------------------------------------------------------------- #
# Discovery
# --------------------------------------------------------------------------- #


def _iter_menu_nodes(node):
    """Yield every dict in the menu tree that carries a "class" key."""
    if isinstance(node, dict):
        if "class" in node:
            yield node
        for value in node.values():
            yield from _iter_menu_nodes(value)
    elif isinstance(node, list):
        for item in node:
            yield from _iter_menu_nodes(item)


def _resolve_class_name(cls) -> str:
    """Real UIModule subclass name behind a menu node's "class".

    Some nodes reference a class wrapped by the ``@singleton`` decorator
    (``console.singleton``), whose ``__name__`` is ``getinstance``; the real
    class is captured in the closure. Unwrap it so ids and the coverage guard
    see the true subclass name.
    """
    if getattr(cls, "__name__", "") == "getinstance" and getattr(
        cls, "__closure__", None
    ):
        for cell in cls.__closure__:
            value = cell.cell_contents
            if isinstance(value, type) and issubclass(value, UIModule):
                return value.__name__
    return getattr(cls, "__name__", str(cls))


def _node_id(node) -> str:
    """A readable, hopefully-unique pytest id for a menu node."""
    cls = _resolve_class_name(node["class"])
    tag = node.get("label") or node.get("name") or "node"
    return f"{cls}-{tag}".replace(" ", "_").replace("/", "-")


_MENU_NODES = list(_iter_menu_nodes(menu_structure.pifinder_menu))
_MENU_IDS = [_node_id(n) for n in _MENU_NODES]

# Dynamic-only modules, parametrized by id; item_definition built at run time
# (some need a real catalog object).
_DYNAMIC_IDS = [
    "UIObjectDetails",
    "UILog",
    "UIDateEntry",
    "UISQMCalibration",
    "UISQMSweep",
]


def _build_dynamic_item_definition(spec_id: str, sample_object) -> dict:
    """Return an item_definition modeled on each module's real launch site."""
    if spec_id == "UIObjectDetails":
        # object_list.py:748
        return {
            "name": getattr(sample_object, "display_name", "Object"),
            "class": UIObjectDetails,
            "object": sample_object,
            "object_list": [sample_object],
            "label": "object_details",
        }
    if spec_id == "UILog":
        # object_details.py:690
        return {"name": "LOG", "class": UILog, "object": sample_object}
    if spec_id == "UIDateEntry":
        # timeentry.py:194
        return {
            "name": "Set Date",
            "class": UIDateEntry,
            "time_str": "12:00:00",
            "custom_callback": callbacks.set_datetime,
        }
    if spec_id == "UISQMCalibration":
        # sqm.py:290
        return {
            "name": "SQM Calibration",
            "class": UISQMCalibration,
            "label": "sqm_calibration",
        }
    if spec_id == "UISQMSweep":
        # sqm.py:302
        return {"name": "SQM Sweep", "class": UISQMSweep, "label": "sqm_sweep"}
    raise KeyError(spec_id)  # pragma: no cover


def _all_uimodule_subclasses() -> set[str]:
    """Names of every UIModule subclass defined under PiFinder.ui."""
    for mod in pkgutil.iter_modules(ui_pkg.__path__):
        importlib.import_module(f"PiFinder.ui.{mod.name}")

    found: set[str] = set()

    def _recurse(cls):
        for sub in cls.__subclasses__():
            # Only classes that live in the UI package count — test helpers
            # subclassing UIModule elsewhere (e.g. test_battery_titlebar_icon's
            # _BareModule) must not trip the coverage guard.
            if sub.__module__.startswith("PiFinder.ui"):
                found.add(sub.__name__)
            _recurse(sub)

    _recurse(UIModule)
    return found


# --------------------------------------------------------------------------- #
# Session-scoped fixtures (heavy / read-only resources)
# --------------------------------------------------------------------------- #


@pytest.fixture(scope="session", autouse=True)
def _require_data_files():
    """Skip the whole module if not run from python/
    (paths are CWD-relative)."""
    if not utils.pifinder_db.exists():
        pytest.skip(
            f"{utils.pifinder_db} not found -- run the UI harness from python/"
            " (astro_data paths are relative to CWD)."
        )


@pytest.fixture(scope="session", autouse=True)
def _sandbox_data_dir(tmp_path_factory):
    """Redirect user data dir to a temp dir so no test writes real settings.

    Copies the developer's config.json in (reads stay realistic) but points all
    writes -- config, observations DB, debug dumps -- at the sandbox.
    """
    sandbox = tmp_path_factory.mktemp("pifinder_data")
    (sandbox / "cache").mkdir(exist_ok=True)
    (sandbox / "screenshots").mkdir(exist_ok=True)
    (sandbox / "solver_debug_dumps").mkdir(exist_ok=True)

    real_config = utils.data_dir / "config.json"
    if real_config.exists():
        shutil.copy(real_config, sandbox / "config.json")

    with (
        mock.patch.object(utils, "data_dir", sandbox),
        mock.patch.object(utils, "observations_db", sandbox / "observations.db"),
        mock.patch.object(utils, "debug_dump_dir", sandbox / "solver_debug_dumps"),
        mock.patch.object(utils, "satellite_data_dir", sandbox / "satellites"),
    ):
        yield sandbox


@pytest.fixture(autouse=True)
def _keep_ui_language():
    """Put back the ``_()`` builtin after each test.

    The Language menu installs a translation. Without this, the tests that
    come after it see translated text.
    """
    saved = builtins.__dict__.get("_")
    yield
    if saved is None:
        builtins.__dict__.pop("_", None)
    else:
        builtins.__dict__["_"] = saved


class _StubTimezoneFinder:
    """Instant stand-in for timezonefinder.TimezoneFinder."""

    def timezone_at(self, **kwargs):
        return "UTC"


@pytest.fixture(scope="session", autouse=True)
def _fast_timezonefinder():
    """Stub TimezoneFinder so SharedStateObj construction is instant.

    SharedStateObj.__init__ builds a fresh TimezoneFinder (loads a multi-MB
    timezone binary), and the harness constructs a SharedStateObj per test
    (cold/warm). The real init is cheap-ish on a dev box but brutally slow
    on a CI runner -- hundreds of inits take ~10 min and look like a hang.
    Timezone resolution is irrelevant to UI crash-smoke,
    so a constant-"UTC" stub is fine.
    """
    with mock.patch("timezonefinder.TimezoneFinder", _StubTimezoneFinder):
        yield


@pytest.fixture(scope="session", autouse=True)
def _fast_sleep():
    """No-op time.sleep for the key sweep in the main thread.

    Several wizards (SQM calibration/sweep/correction) are per-update state
    machines that sleep 0.2-0.5s on every frame while driving the real camera.
    Driven by the key sweep with no camera process, those sleeps add up to
    minutes of pure wall-clock waiting. None of these modules busy-loop on a
    condition (no ``while``+sleep), so removing the waits is safe and changes
    no logic -- we only care that nothing raises.

    Background threads keep the real sleep. Some of them loop with a sleep,
    for example the comet download retry, which waits 60 s while comets.txt
    is missing. A no-op sleep would turn that loop into a busy loop that
    logs without a pause.
    """
    real_sleep = time.sleep
    main_thread = threading.main_thread()

    def main_thread_only_sleep(seconds):
        if threading.current_thread() is not main_thread:
            real_sleep(seconds)

    with mock.patch("time.sleep", main_thread_only_sleep):
        yield


@pytest.fixture(scope="session", autouse=True)
def _no_network():
    """Stub UISoftware's live GitHub version check
    the one hard network call)."""
    fake = mock.Mock()
    fake.text = "1.0.0"
    fake.status_code = 200
    with mock.patch("PiFinder.ui.software.requests.get", return_value=fake):
        yield


@pytest.fixture(scope="session", autouse=True)
def _no_comet_download():
    """Stop the comet catalog from downloading over the network.

    CometCatalog.__init__ spawns a daemon thread that fetches the comet TSV
    via requests.get during CatalogBuilder.build().
    Stub the network function to report "no download" (success=False);
    the real catalog/threading logic stays intact
    and just loads no comets, keeping the suite hermetic.

    A failed download starts CometCatalog's background retry, which loops
    "sleep 60 s, download" until the comet file exists. Under `_fast_sleep`
    that loop never sleeps and the stubbed download never makes the file, so
    it spun for the whole session, calling (and recording) the mock and
    logging on every pass, until CI's tests crawled past the job's time
    limit. With no network there is nothing to retry, so the retry is off.
    """
    import PiFinder.comets as comets
    from PiFinder.comet_catalog import CometCatalog

    with (
        mock.patch.object(
            comets,
            "check_if_comet_download_needed",
            return_value=(False, "test environment"),
        ),
        mock.patch.object(
            comets, "comet_data_download", return_value=(False, None, None)
        ),
        mock.patch.object(CometCatalog, "_start_background_retry", lambda self: None),
    ):
        yield


@pytest.fixture(scope="session", autouse=True)
def _no_asteroid_download():
    """Keep the UI harness hermetic while building AsteroidCatalog."""
    import PiFinder.asteroids as asteroids

    with (
        mock.patch.object(
            asteroids,
            "check_asteroid_download_needed",
            return_value=(False, "test environment"),
        ),
        mock.patch.object(asteroids, "download_asteroid_year"),
    ):
        yield


@pytest.fixture(scope="session", autouse=True)
def _no_satellite_download():
    """Stop the "Sat groups" menu from downloading a CelesTrak group.

    The key sweep selects a group, and a selected group without a file
    starts a download thread.
    """
    import PiFinder.satellites as satellites

    with mock.patch.object(
        satellites, "refresh_groups", return_value=satellites.GroupRefresh("failed")
    ):
        yield


@pytest.fixture(scope="session", autouse=True)
def _inert_sys_utils():
    """Neutralize the system-action boundary.

    sys_utils is the OS/hardware action layer: shutdown(), restart_system(),
    switch_cam_*(), go_wifi_*(), update_software(). The key sweep selects menu
    items, which fire these as real actions -- on a Pi this harness would
    reboot or reconfigure the device, and off-Pi sys_utils_fake is missing
    some of them (e.g. switch_cam_imx462).
    Replace it with an inert mock everywhere the UI imported it,
    so actions are safe no-ops while all UI logic stays real.
    """
    inert = mock.MagicMock(name="sys_utils")
    with (
        mock.patch.object(callbacks, "sys_utils", inert),
        mock.patch("PiFinder.ui.software.sys_utils", inert),
        mock.patch("PiFinder.ui.status.sys_utils", inert),
        mock.patch.object(utils, "get_sys_utils", lambda: inert),
    ):
        yield


@pytest.fixture(scope="session", autouse=True)
def _stub_pi_files():
    """Make the hardcoded /boot/config.txt read succeed off a Pi.

    callbacks.get_camera_type opens /boot/config.txt directly (not via the
    sys_utils_fake shim), and the menu dict captured the original function
    reference at import, so the read itself must be satisfied rather than the
    function patched. Delegate every other path to the real open.
    """
    real_open = builtins.open

    def fake_open(path, *args, **kwargs):
        if str(path) == "/boot/config.txt":
            return io.StringIO("dtoverlay=imx296\n")
        return real_open(path, *args, **kwargs)

    with mock.patch("builtins.open", side_effect=fake_open):
        yield


@pytest.fixture(scope="session", autouse=True)
def _no_preload():
    """Disable MenuManager's chart/align preload.

    Preloading constructs plot.Starfield (needs hip_main.dat) at *every*
    MenuManager construction, which would couple all cases to Hipparcos.
    With it off, chart/align are constructed on demand only when
    their own node is the case under test, and gated behind hip_main_available.
    """
    with mock.patch.object(MenuManager, "preload_modules", lambda self: None):
        yield


@pytest.fixture(scope="session")
def display():
    return get_display("headless")


@pytest.fixture(scope="session")
def camera_image():
    # UISQM / UIPreview call .copy() on this, so it must be a real image.
    return Image.new("RGB", (512, 512))


@pytest.fixture(scope="session")
def catalogs(_sandbox_data_dir, _no_comet_download) -> Iterator[Catalogs]:
    """Build the real catalogs once from the bundled DB.

    Teardown stops the perpetual catalog timers. The planet and comet catalogs
    run a self-rescheduling threading.Timer (via TimerMixin). The timers are
    daemon threads, so they do not keep the interpreter alive, but they would
    run their tasks for the rest of the test session.
    """
    boot_state = SharedStateObj()
    boot_state.set_ui_state(UIState())
    built = CatalogBuilder().build(boot_state)
    yield built

    for catalog in built.get_catalogs(only_selected=False):
        timer = getattr(catalog, "_timer", None)
        if timer is not None:
            timer.stop()


@pytest.fixture(scope="session")
def sample_object(catalogs):
    """A real CompositeObject for the object_details / log fixtures."""
    objs = catalogs.get_objects(only_selected=False, filtered=False)
    if not objs:
        pytest.skip("no catalog objects available to build object fixtures")
    return objs[0]


@pytest.fixture(scope="session")
def hip_main_available() -> bool:
    """Whether the Hipparcos catalog is present (it ships in the repo).

    Kept as a defensive guard: if astro_data/hip_main.dat is ever missing,
    the chart/align cases skip instead of erroring.
    """
    return (utils.astro_data_dir / "hip_main.dat").exists()


# --------------------------------------------------------------------------- #
# Per-test construction + exercise helpers
# --------------------------------------------------------------------------- #


def _make_shared_state(state: str) -> SharedStateObj:
    shared_state = SharedStateObj()
    shared_state.set_ui_state(UIState())
    if state == "warm":
        location = Location()
        location.lat = 34.05
        location.lon = -118.24
        location.altitude = 100.0
        location.lock = True
        location.lock_type = 2
        location.source = "TEST"
        shared_state.set_location(location)
        shared_state.set_datetime(
            datetime.datetime(2024, 1, 1, 12, 0, 0, tzinfo=datetime.timezone.utc),
            force=True,
        )
        now = shared_state.datetime().timestamp() if shared_state.datetime() else 0
        # A fresh camera plate-solve: both axes' solve and estimate cells are
        # populated together (no IMU progression yet, so estimate == solve),
        # and the eyepiece-aligned axis equals the camera axis
        # (no alignment offset).
        # Mirrors what the integrator produces from a SuccessfulSolve.
        direction = Pointing(RA=83.82, Dec=-5.39, Roll=0.0)
        solved = PointingEstimate(
            pointing=PointingMatrix(
                camera=PointingAxis(solve=direction, estimate=direction),
                aligned=PointingAxis(solve=direction, estimate=direction),
            ),
            # imu_anchor stays None: a CAM solve on a frame with no IMU sample.
            Alt=45.0,
            Az=120.0,
            solve_source=SolveSource.CAMERA,
            estimate_time=now,
            last_solve_success=now,
            constellation="Ori",
            # Solver diagnostics several screens read off a CAM solve.
            diagnostics=SolveDiagnostics(Matches=12, RMSE=0.5, FOV=10.2),
        )
        # set_solution derives solve_state from has_pointing() (True here).
        shared_state.set_solution(solved)
    # Screens read the frame's snapshot, which the main loop reads once per
    # frame; here it is taken from the shared state directly.
    UIModule.snapshot = StateSnapshot.from_state(shared_state)
    return shared_state


def _make_command_queues() -> dict:
    return {key: queue.Queue() for key in _COMMAND_QUEUE_KEYS}


def _exercise_one(module: UIModule) -> None:
    """Run the full key sweep against a single module instance.

    Exceptions propagate -- that is the test's pass/fail signal.
    """
    module.active()
    module.update()

    for name in sorted(dir(module)):
        if not name.startswith("key_"):
            continue
        method = getattr(module, name)
        if not callable(method):
            continue
        if name in ("key_number", "key_long_number"):
            for digit in range(10):
                method(digit)
                module.update()
        else:
            method()
            module.update()

    # Cycle through every display mode (key_square advances the cycle).
    for _mode in getattr(module, "_display_mode_list", [None]):
        module.key_square()
        module.update()

    module.inactive()


def _sweep_stack(menu_manager: MenuManager, seen: set) -> None:
    """Exercise every not-yet-seen module on the stack, repeatedly, bounded.

    Picks up modules pushed as a side effect of a key handler (the auto-sweep).
    """
    count = 0
    while count < _MAX_SWEEP_MODULES:
        pending = [m for m in menu_manager.stack if id(m) not in seen]
        if not pending:
            break
        for module in pending:
            seen.add(id(module))
            if type(module).__name__ in _SWEEP_SKIP:
                # Constructed via another module's navigation, but the generic
                # sweep can't fairly drive it (see _SWEEP_SKIP).
                continue
            _exercise_one(module)
            count += 1
            if count >= _MAX_SWEEP_MODULES:
                break


def _build_and_exercise(item_definition, state, display, camera_image, catalogs):
    """Construct a module through a real MenuManager and exercise it."""
    cfg = Config()
    shared_state = _make_shared_state(state)
    command_queues = _make_command_queues()

    # Reset the (session-shared) catalog filter onto this test's shared_state.
    catalog_filter = CatalogFilter(shared_state=shared_state)
    catalog_filter.load_from_config(cfg)
    catalogs.set_catalog_filter(catalog_filter)

    menu_manager = MenuManager(
        display, camera_image, shared_state, command_queues, cfg, catalogs
    )

    # Ignore whatever MenuManager pushed at construction (the root menu);
    # only exercise the module under test and anything it pushes.
    seen = {id(m) for m in menu_manager.stack}
    menu_manager.add_to_stack(copy.deepcopy(item_definition))
    _sweep_stack(menu_manager, seen)


# --------------------------------------------------------------------------- #
# Tests
# --------------------------------------------------------------------------- #


@pytest.mark.integration
@pytest.mark.parametrize("state", ["cold", "warm"])
@pytest.mark.parametrize("node", _MENU_NODES, ids=_MENU_IDS)
def test_menu_node_module(
    node, state, display, camera_image, catalogs, hip_main_available
):
    """Every menu-tree node with a class constructs
    and survives a key sweep."""
    class_name = _resolve_class_name(node["class"])
    if class_name in _SWEEP_SKIP:
        pytest.skip(_SWEEP_SKIP[class_name])
    if class_name in _HIP_REQUIRED and not hip_main_available:
        pytest.skip("hip_main.dat unavailable (needed by chart/align)")
    _build_and_exercise(node, state, display, camera_image, catalogs)


@pytest.mark.integration
@pytest.mark.parametrize("state", ["cold", "warm"])
@pytest.mark.parametrize("spec_id", _DYNAMIC_IDS)
def test_dynamic_ui_module(
    spec_id, state, display, camera_image, catalogs, sample_object, hip_main_available
):
    """Dynamically-pushed modules construct and survive a key sweep."""
    item_definition = _build_dynamic_item_definition(spec_id, sample_object)
    if item_definition["class"].__name__ in _HIP_REQUIRED and not hip_main_available:
        pytest.skip("hip_main.dat unavailable (needed by chart/align)")
    _build_and_exercise(item_definition, state, display, camera_image, catalogs)


@pytest.mark.integration
def test_object_details_tracks_target(display, camera_image, catalogs):
    """UIObjectDetails mirrors the viewed object into ui_state.target().

    The chart's target cross reads ui_state.target(); UIObjectDetails is the
    single writer, setting it in update_object_info() so it tracks the
    last-viewed object on both open and scroll (see the "Target" term in
    docs/ax/ui/CONTEXT.md).
    """
    cfg = Config()
    shared_state = _make_shared_state("warm")
    command_queues = _make_command_queues()
    catalog_filter = CatalogFilter(shared_state=shared_state)
    catalog_filter.load_from_config(cfg)
    catalogs.set_catalog_filter(catalog_filter)

    # Two catalog objects with distinct object_ids, so the scroll is a change
    # of sky object as well as of listing.
    objs = catalogs.get_objects(only_selected=False, filtered=False)
    obj_a = objs[0]
    obj_b = next((o for o in objs if o.object_id != obj_a.object_id), None)
    if obj_b is None:
        pytest.skip("need two distinct catalog objects for the scroll assertion")

    item_definition = {
        "name": getattr(obj_a, "display_name", "Object"),
        "class": UIObjectDetails,
        "object": obj_a,
        "object_list": [obj_a, obj_b],
        "label": "object_details",
    }
    module = UIObjectDetails(
        display,
        camera_image,
        shared_state,
        command_queues,
        cfg,
        catalogs,
        item_definition=item_definition,
    )

    # Set on open (update_object_info runs in __init__)...
    assert shared_state.ui_state().target() is obj_a
    # ...and updated on scroll.
    module.scroll_object(1)
    assert shared_state.ui_state().target() is obj_b


@pytest.mark.integration
def test_object_details_scrolls_past_a_sibling_listing(display, camera_image, catalogs):
    """UP/DOWN in object details steps by catalog listing, not by sky object.

    M 31 and NGC 224 are two catalog listings of one sky object, so they share
    an object_id and compare equal. Opened on NGC 224 with no "object_index"
    (as the chart and recents open it), DOWN has to reach the listing after it
    rather than finding M 31's slot and stepping onto NGC 224 again.
    """
    m31 = catalogs.get_object("M", 31)
    ngc224 = catalogs.get_object("NGC", 224)
    m32 = catalogs.get_object("M", 32)
    if m31 is None or ngc224 is None or m32 is None:
        pytest.skip("M 31, NGC 224 or M 32 missing from the catalog DB")
    assert m31.object_id == ngc224.object_id  # the premise: sibling listings

    cfg = Config()
    shared_state = _make_shared_state("warm")
    catalog_filter = CatalogFilter(shared_state=shared_state)
    catalog_filter.load_from_config(cfg)
    catalogs.set_catalog_filter(catalog_filter)

    module = UIObjectDetails(
        display,
        camera_image,
        shared_state,
        _make_command_queues(),
        cfg,
        catalogs,
        item_definition={
            "name": ngc224.display_name,
            "class": UIObjectDetails,
            "object": ngc224,
            "object_list": [m31, ngc224, m32],
            "label": "object_details",
        },
    )

    module.scroll_object(1)
    assert module.object is m32
    module.scroll_object(-1)
    assert module.object is ngc224
    module.scroll_object(-1)
    assert module.object is m31


@pytest.mark.integration
def test_object_details_no_image_screen(
    display, camera_image, catalogs, sample_object, monkeypatch, tmp_path
):
    """An object with no POSS image and no Gaia chart: the image view shows
    the way to the Data packs screen, then the download progress of the
    catalog-images pack, then the image when the pack has it."""
    monkeypatch.setattr(object_images, "gaia_catalog_dir", lambda: None)
    monkeypatch.setattr(poss_provider, "resolve_image_name", lambda obj, source: "")
    status: dict = {"entry": None}
    monkeypatch.setattr(
        object_details, "catalog_images_status", lambda: status["entry"]
    )

    module = UIObjectDetails(
        display,
        camera_image,
        _make_shared_state("warm"),
        _make_command_queues(),
        Config(),
        catalogs,
        item_definition=_build_dynamic_item_definition(
            "UIObjectDetails", sample_object
        ),
    )
    module.object_display_mode = object_details.DM_IMAGE
    module.update_object_info()
    module.update()
    assert module._image_missing
    assert module._no_image_lines == [
        "No image",
        f"Hold {module._SQUARE_} then {module._RIGHT_ARROW}:",
        "Data packs",
    ]
    no_image = module.object_image.copy()
    assert no_image.getbbox() is not None

    # A download of the pack starts: the screen shows its progress.
    status["entry"] = {"state": data_packs.DOWNLOADING, "done": 37, "total": 100}
    module._image_checked -= 2
    module.update()
    assert module._no_image_lines == ["Downloading 37%"]
    assert module.object_image.tobytes() != no_image.tobytes()

    # The pack has the image now: the image view shows it.
    image_path = tmp_path / "NGC1_POSS.jpg"
    Image.new("RGB", (1024, 1024), (90, 90, 90)).save(image_path)
    monkeypatch.setattr(
        poss_provider, "resolve_image_name", lambda obj, source: str(image_path)
    )
    module._image_checked -= 2
    module.update()
    assert not module._image_missing
    assert module._no_image_lines == []
    assert module.object_image.image_type == ImageType.POSS


@pytest.mark.integration
def test_object_details_mount_keys(
    display, camera_image, catalogs, sample_object, monkeypatch
):
    """With mount control on, the number keys send mount commands, and the
    square key reaches the mount key page."""
    # The test sets the class snapshot: restore it after the test.
    monkeypatch.setattr(UIModule, "snapshot", UIModule.snapshot)
    # English labels, whatever language an earlier test installed.
    monkeypatch.setattr(builtins, "_", lambda text: text)

    cfg = Config()
    shared_state = _make_shared_state("warm")
    command_queues = _make_command_queues()
    item_definition = _build_dynamic_item_definition("UIObjectDetails", sample_object)
    module = UIObjectDetails(
        display,
        camera_image,
        shared_state,
        command_queues,
        cfg,
        catalogs,
        item_definition=item_definition,
    )
    mount_queue = command_queues["mountcontrol"]
    # The menu sweep of other tests can turn mount control on in the
    # sandbox config; the module then sends the step size at construction.
    while not mount_queue.empty():
        mount_queue.get_nowait()

    # Off: no commands.
    cfg.set_option("mount_control", False)
    module.key_number(5)
    assert mount_queue.empty()

    cfg.set_option("mount_control", True)
    # The menu sweep of other tests can change the track rate setting too.
    cfg.set_option("mount_control_track_rate", "auto")
    # 5 (GOTO) last: it opens the mount page.
    for number in (0, 1, 2, 3, 4, 6, 7, 8, 9, 5):
        module.key_number(number)
    commands = []
    while not mount_queue.empty():
        commands.append(mount_queue.get_nowait())
    by_type = {c["type"]: c for c in commands}
    assert by_type["goto_target"] == {
        "type": "goto_target",
        "ra": sample_object.ra,
        "dec": sample_object.dec,
        "epoch": "J2000",
        "track_rate": "sidereal",
    }
    # No connected mount: 1 connects, and 7 (park) sends nothing.
    assert "sync" not in by_type and "park" not in by_type
    assert {"init", "stop_movement", "reduce_step_size", "increase_step_size"} <= set(
        by_type
    )
    moves = [c["label"] for c in commands if c["type"] == "manual_movement"]
    assert sorted(moves) == ["E", "N", "S", "W"]

    # GOTO (5) opens the mount page to watch the slew.
    module.object_display_mode = object_details.DM_LOCATE
    module.key_number(5)
    assert module.object_display_mode == object_details.DM_MOUNT
    module.cycle_display_mode()
    assert module.object_display_mode == object_details.DM_LOCATE
    assert module.marking_menu is module._default_marking_menu

    # The square key reaches the mount key page, and it renders.
    for _step in range(6):
        module.cycle_display_mode()
        if module.object_display_mode == object_details.DM_MOUNT:
            break
    assert module.object_display_mode == object_details.DM_MOUNT
    module.update()
    assert module.serialize_ui_state()["display_mode"] == "mount"

    # The key page draws with a live status and with none.
    UIModule.snapshot = StateSnapshot(
        {
            "mount_status": MountStatus(
                "MOUNT_TARGET_ACQUISITION_MOVE",
                "Slewing",
                3.2,
                0.25,
                "SAL-33",
                time.monotonic(),
            )
        }
    )
    module.update()
    UIModule.snapshot = StateSnapshot()
    module.update()

    # Without a connected mount the page is the connection screen, a menu
    # with Connect and Settings. The number keys do nothing, except 0: it
    # still stops (a goto can run while the status is not "connected").
    module.jump_to_label = Mock()
    mount_queue.queue.clear()
    for number in (1, 2, 5):
        module.key_number(number)
    assert mount_queue.empty()
    module.jump_to_label.assert_not_called()
    module.key_number(0)
    assert mount_queue.get_nowait() == {"type": "stop_movement"}
    # Connect is selected: RIGHT connects, and the screen stays.
    assert module._mount_page_state.connect_item == mount_page.CONNECT_ITEM
    module.key_right()
    assert mount_queue.get_nowait() == {"type": "init"}
    assert module.object_display_mode == object_details.DM_MOUNT
    # Without the setup of the mount, Connect opens the question.
    options = module.config_object._config_dict
    monkeypatch.setitem(options, "mount_control", True)
    monkeypatch.setitem(options, "mount_control_model", "SAL-33")
    monkeypatch.setitem(options, "mount_control_setup", "")
    module.key_right()
    module.jump_to_label.assert_called_once_with("mount_setup")
    assert mount_queue.empty()
    module.jump_to_label.reset_mock()
    monkeypatch.setitem(options, "mount_control_setup", "altaz")
    # UP and DOWN move the selection and stop at the ends, as in a text
    # menu. They do not move the mount or step through the objects.
    shown = module.object
    module.key_up()
    assert module._mount_page_state.connect_item == mount_page.CONNECT_ITEM
    module.key_down()
    module.key_down()
    assert module._mount_page_state.connect_item == mount_page.SETTINGS_ITEM
    assert module.object is shown
    assert mount_queue.empty()
    module.update()
    # RIGHT on Settings opens the mount settings.
    module.key_right()
    module.jump_to_label.assert_called_once_with("mount_settings")
    assert mount_queue.empty()
    # The selection is back on Connect when the page opens again.
    module._open_mount_page()
    assert module._mount_page_state.connect_item == mount_page.CONNECT_ITEM
    # LEFT goes back, as in a text menu.
    assert module.key_left() is True
    # After a connect the screen shows that it connects.
    UIModule.snapshot = StateSnapshot(
        {
            "mount_status": MountStatus(
                "MOUNT_INIT_TELESCOPE",
                "Connecting",
                None,
                0.25,
                "SAL-33",
                time.monotonic(),
            )
        }
    )
    module.update()
    UIModule.snapshot = StateSnapshot()

    # On the mount page a key flashes in the key map, with no message box.
    UIModule.snapshot = StateSnapshot(
        {
            "mount_status": MountStatus(
                "MOUNT_TRACKING", "Tracking", None, 0.25, "SAL-33", time.monotonic()
            )
        }
    )
    module.message = Mock()
    module.key_number(8)
    assert module._mount_page_state.pressed_key == 8
    module.message.assert_not_called()
    assert module.shows_mount_status

    # With a connected mount, 1 is Next: it sends no command before the
    # square key confirms (test_object_details_next_and_prev).
    mount_queue.queue.clear()
    module.key_number(1)
    assert mount_queue.empty()
    module._mount_page_state.cancel()

    # 7 asks for the square key, which then parks the mount.
    module.key_number(7)
    assert mount_queue.empty()
    assert module._mount_page_state.confirming() == "park"
    module.update()
    module.cycle_display_mode()
    assert mount_queue.get_nowait() == {"type": "park"}
    assert module.object_display_mode == object_details.DM_MOUNT
    assert module._mount_page_state.confirming() is None
    # Any other key cancels: no park, and the key does nothing else.
    module.key_number(7)
    module.key_number(5)
    assert module._mount_page_state.confirming() is None
    assert mount_queue.empty()
    # An arrow cancels too.
    module.key_number(7)
    module.key_up()
    assert module._mount_page_state.confirming() is None
    assert mount_queue.empty()
    # STOP cancels and still stops.
    module.key_number(7)
    module.key_number(0)
    assert mount_queue.get_nowait() == {"type": "stop_movement"}
    assert module._mount_page_state.confirming() is None
    # Leaving the screen cancels.
    module.key_number(7)
    module.inactive()
    assert module._mount_page_state.confirming() is None
    # From another page, 7 opens the mount page for the confirmation.
    module.object_display_mode = object_details.DM_LOCATE
    module.key_number(7)
    assert module.object_display_mode == object_details.DM_MOUNT
    assert module._mount_page_state.confirming() == "park"
    module._mount_page_state.cancel()
    # A parked mount: 7 asks to unpark.
    UIModule.snapshot = StateSnapshot(
        {
            "mount_status": MountStatus(
                "MOUNT_STOPPED",
                "Parked",
                None,
                0.25,
                "SAL-33",
                time.monotonic(),
                parked=True,
            )
        }
    )
    module.key_number(7)
    assert module._mount_page_state.confirming() == "unpark"
    module.update()
    module.cycle_display_mode()
    assert mount_queue.get_nowait() == {"type": "unpark"}
    UIModule.snapshot = StateSnapshot(
        {
            "mount_status": MountStatus(
                "MOUNT_TRACKING", "Tracking", None, 0.25, "SAL-33", time.monotonic()
            )
        }
    )

    # On the mount page the arrows move the mount; LEFT does not go back.
    mount_queue.queue.clear()
    module.key_up()
    module.key_right()
    assert module.key_left() is False
    module.key_down()
    sent = [c for c in mount_queue.queue if c["type"] == "manual_movement"]
    assert len(sent) == 4
    # A held arrow starts a continuous move; repeats and the release key
    # during the hold are not steps; the release stops it.
    mount_queue.queue.clear()
    assert module.holds_arrows
    module.arrow_hold("up")
    module.key_up()
    module.key_up()
    assert module.key_left() is False
    module.arrow_hold_end()
    sent = [c["type"] for c in mount_queue.queue]
    assert sent == ["motion_start", "motion_stop"]
    # The menu manager leaves long LEFT/RIGHT to the mount page.
    fake_manager = Mock(stack=[module], help_images=None, marking_menu_stack=[])
    MenuManager.key_long_left(fake_manager)
    MenuManager.key_long_right(fake_manager)
    fake_manager.remove_from_stack.assert_not_called()

    # The mount page has its own marking menu. Up syncs the mount to the
    # last solve, right opens the mount settings, down the mount status and
    # left the help of the mount page.
    menu = module.marking_menu
    assert [o.label for o in (menu.up, menu.right, menu.down, menu.left)] == [
        "SYNC",
        "SETUP",
        "STATUS",
        "HELP",
    ]
    assert menu.right.menu_jump == "mount_settings"
    assert menu.down.menu_jump == "mount_status"
    assert menu.left.is_help
    up = menu.up
    mount_queue.queue.clear()
    up.callback(menu, up)
    assert mount_queue.get_nowait() == {"type": "sync"}
    module.message.assert_called_with("Sync mount", 0.5)
    # The help of the mount page.
    assert module.help_name() == "mount"
    assert module.help()

    # Mount control turned off while the page is open: back to LOCATE.
    cfg.set_option("mount_control", False)
    module.update()
    assert module.object_display_mode == object_details.DM_LOCATE


def _next_prev_module(display, camera_image, catalogs, monkeypatch):
    """Object details on M 31 of [M 31, M 32, M 33], mount control on, a
    connected mount, and the mount page open."""
    monkeypatch.setattr(UIModule, "snapshot", UIModule.snapshot)
    monkeypatch.setattr(builtins, "_", lambda text: text)
    objects = [catalogs.get_object("M", n) for n in (31, 32, 33)]
    if any(o is None for o in objects):
        pytest.skip("M 31, M 32 or M 33 missing from the catalog DB")
    cfg = Config()
    cfg.set_option("mount_control", True)
    command_queues = _make_command_queues()
    module = UIObjectDetails(
        display,
        camera_image,
        _make_shared_state("warm"),
        command_queues,
        cfg,
        catalogs,
        item_definition={
            "name": objects[0].display_name,
            "class": UIObjectDetails,
            "object": objects[0],
            "object_list": objects,
            "label": "object_details",
        },
    )
    UIModule.snapshot = StateSnapshot(
        {
            "mount_status": MountStatus(
                "MOUNT_TRACKING", "Tracking", None, 0.25, "SAL-33", time.monotonic()
            )
        }
    )
    module.message = Mock()
    mount_queue = command_queues["mountcontrol"]
    mount_queue.queue.clear()
    assert module.object_display_mode != object_details.DM_MOUNT
    return module, objects, mount_queue


def _gotos(mount_queue) -> list:
    return [
        (c["ra"], c["dec"])
        for c in list(mount_queue.queue)
        if c["type"] == "goto_target"
    ]


@pytest.mark.integration
def test_object_details_next_and_prev(display, camera_image, catalogs, monkeypatch):
    """Key 1 shows the next object and asks for the square key, which runs
    one GOTO to the object on the screen, as key 5 does."""

    module, objects, mount_queue = _next_prev_module(
        display, camera_image, catalogs, monkeypatch
    )
    state = module._mount_page_state
    module.key_number(1)
    assert module.object is objects[1]
    # The mount page asks; nothing moves yet.
    assert module.object_display_mode == object_details.DM_MOUNT
    assert state.confirming() == "goto"
    assert state.confirm_name == objects[1].display_name
    assert _gotos(mount_queue) == []
    module.update()
    # Square: one GOTO to the object on the screen.
    module.cycle_display_mode()
    assert _gotos(mount_queue) == [(objects[1].ra, objects[1].dec)]
    assert state.confirming() is None
    assert module.object_display_mode == object_details.DM_MOUNT

    # Skip two objects with key 1 and the long press, then confirm.
    mount_queue.queue.clear()
    module.key_long_number(1)
    assert module.object is objects[0]
    assert state.confirm_back
    module.key_number(1)
    module.key_number(1)
    assert module.object is objects[2]
    assert state.confirming() == "goto"
    module.cycle_display_mode()
    assert _gotos(mount_queue) == [(objects[2].ra, objects[2].dec)]

    # The end of the list: a message and no confirmation.
    module.key_number(1)
    assert module.object is objects[2]
    assert state.confirming() is None
    module.message.assert_called_with("End of list", 1)
    module.key_long_number(1)
    module.key_long_number(1)
    module.key_long_number(1)
    assert module.object is objects[0]
    module.message.assert_called_with("Start of list", 1)
    assert state.confirming() is None


@pytest.mark.integration
def test_object_details_next_follows_a_moving_object(
    display, camera_image, catalogs, monkeypatch
):
    """Confirmed Next on a moving object (a satellite) starts the follow,
    as key 5 does."""
    module, objects, mount_queue = _next_prev_module(
        display, camera_image, catalogs, monkeypatch
    )
    follow = {"type": "follow_target", "kind": "satellite", "name": "ISS"}
    monkeypatch.setattr(
        object_details,
        "follow_command",
        lambda obj, _dt: follow if obj is objects[1] else None,
    )
    module.key_number(1)
    assert list(mount_queue.queue) == []
    # The popup says Follow and shows no altitude: the object moves.
    state = module._mount_page_state
    assert state.confirm_follow is True
    assert state.confirm_altitude is None
    module.cycle_display_mode()
    assert list(mount_queue.queue) == [follow]
    # Key 5 on the same object does the same.
    mount_queue.queue.clear()
    module.key_number(5)
    assert list(mount_queue.queue) == [follow]


@pytest.mark.integration
def test_object_details_next_confirmation_cancels(
    display, camera_image, catalogs, monkeypatch
):
    module, _objects, mount_queue = _next_prev_module(
        display, camera_image, catalogs, monkeypatch
    )
    state = module._mount_page_state
    # Another number key cancels, and does nothing else.
    module.key_number(1)
    module.key_number(5)
    assert state.confirming() is None
    assert _gotos(mount_queue) == []
    # STOP cancels and still stops.
    module.key_number(1)
    mount_queue.queue.clear()
    module.key_number(0)
    assert list(mount_queue.queue) == [{"type": "stop_movement"}]
    assert state.confirming() is None
    # The plus and minus keys cancel.
    module.key_number(1)
    module.key_plus()
    assert state.confirming() is None
    # Leaving the screen cancels.
    module.key_long_number(1)
    module.inactive()
    assert state.confirming() is None
    # The timeout cancels.
    module.key_number(1)
    later = time.monotonic() + mount_page.PARK_CONFIRM_S + 1
    assert state.confirming(later) is None
    assert _gotos(mount_queue) == []
    # Without a connected mount a long press does nothing. On the
    # connection screen 1 does nothing (the screen is a menu), on the
    # other pages 1 connects.
    UIModule.snapshot = StateSnapshot()
    mount_queue.queue.clear()
    at = module.object
    module.key_long_number(1)
    assert module.object is at
    assert module.object_display_mode == object_details.DM_MOUNT
    module.key_number(1)
    assert mount_queue.empty()
    module.object_display_mode = object_details.DM_LOCATE
    module.key_number(1)
    assert list(mount_queue.queue) == [{"type": "init"}]
    assert module.object is at


@pytest.mark.integration
def test_object_details_arrows_step_during_the_goto_confirmation(
    display, camera_image, catalogs, monkeypatch
):
    module, objects, mount_queue = _next_prev_module(
        display, camera_image, catalogs, monkeypatch
    )
    state = module._mount_page_state
    module.key_number(1)
    assert module.object is objects[1]
    # Down is the next object, up the previous one; each restarts the time.
    state.confirm_until = 0.0 + time.monotonic() + 1.0
    module.key_down()
    assert module.object is objects[2]
    assert state.confirm_until > time.monotonic() + 5
    module.key_up()
    module.key_up()
    assert module.object is objects[0]
    assert state.confirming() == "goto"
    assert state.confirm_back
    # Left and right do nothing: no move, no cancel, LEFT stays here.
    assert module.key_left() is False
    module.key_right()
    assert state.confirming() == "goto"
    assert module.object is objects[0]
    # A held arrow makes one step and no continuous move; its repeats and
    # its release key make none.
    module.arrow_hold("down")
    module.key_down()
    module.key_down()
    module.arrow_hold_end()
    assert module.object is objects[1]
    module.arrow_hold("left")
    module.arrow_hold_end()
    assert [c["type"] for c in mount_queue.queue] == []
    # Square: the GOTO goes to the object on the screen.
    module.cycle_display_mode()
    assert _gotos(mount_queue) == [(objects[1].ra, objects[1].dec)]
    # Without a confirmation the arrows move the mount again.
    mount_queue.queue.clear()
    module.key_up()
    assert [c["type"] for c in mount_queue.queue] == ["manual_movement"]


@pytest.mark.integration
def test_object_details_long_press_one_runs_only_prev(
    display, camera_image, catalogs, monkeypatch
):
    """The keypad sends HOLD_1 at the long press and HOLD_END at the
    release, and no key 1: only Prev runs. The cell shows "Prev" until the
    release."""
    module, objects, mount_queue = _next_prev_module(
        display, camera_image, catalogs, monkeypatch
    )
    module.key_number(1)
    module.key_number(1)
    assert module.object is objects[2]
    manager = MenuManager.__new__(MenuManager)
    manager.stack = [module]
    manager.help_images = None
    manager.marking_menu_stack = []
    # The main loop: HOLD_1 -> key_long_number(1, held=True).
    assert KeyboardInterface.HOLD_1 != KeyboardInterface.LNG_1
    manager.key_long_number(1, held=True)
    assert module.object is objects[1]
    state = module._mount_page_state
    assert state.showing_long(1, time.monotonic() + 30)
    manager.arrow_hold_end()
    assert not state.showing_long(1, time.monotonic() + 30)
    assert module.object is objects[1]
    assert state.confirming() == "goto"
    assert _gotos(mount_queue) == []


@pytest.mark.integration
def test_object_details_held_arrow_in_the_park_question_makes_no_steps(
    display, camera_image, catalogs, monkeypatch
):
    """A held arrow during the park question cancels the question. The
    repeats of the arrow and its release key move nothing."""
    module, _objects, mount_queue = _next_prev_module(
        display, camera_image, catalogs, monkeypatch
    )
    state = module._mount_page_state
    module.key_number(7)
    assert state.confirming() == "park"
    module.arrow_hold("up")
    assert state.confirming() is None
    module.key_up()
    module.key_up()
    module.key_up()
    module.arrow_hold_end()
    assert list(mount_queue.queue) == []
    # After the release an arrow makes a step again.
    module.key_up()
    assert [c["type"] for c in mount_queue.queue] == ["manual_movement"]


def _image_view(module, monkeypatch, poss=True, chart=True) -> None:
    """Open the image view of the module with a fake POSS image (``poss``)
    and a fake Gaia chart (``chart``) of the object."""

    def display_image(*_args, force_chart=False, **_kwargs):
        image = Image.new("RGB", module.display_class.resolution)
        image.image_type = (  # type: ignore[attr-defined]
            ImageType.GAIA_CHART if force_chart or not poss else ImageType.POSS
        )
        return image

    monkeypatch.setattr(object_details, "get_display_image", display_image)
    monkeypatch.setattr(
        object_details,
        "has_display_image",
        lambda _obj, force_chart=False: chart or (poss and not force_chart),
    )
    module._get_gaia_chart_generator = Mock(return_value=None)
    module._draw_object_mark = Mock()
    module.object_display_mode = object_details.DM_IMAGE
    module.update_object_info()
    module.update()


def _labels(menu) -> list:
    return [o.label for o in (menu.up, menu.right, menu.down, menu.left)]


def _select_left(module) -> None:
    """Select the left option of the marking menu, as the menu manager
    does."""
    manager = Mock(stack=[module], marking_menu_stack=[module.marking_menu])
    MenuManager.mm_select(manager, module.marking_menu.left)


@pytest.mark.integration
def test_object_details_stop_key_on_the_image_view(
    display, camera_image, catalogs, monkeypatch
):
    """With mount control on, key 0 is STOP on the image view. It does not
    change between the POSS image and the Gaia chart."""
    module, _objects, mount_queue = _next_prev_module(
        display, camera_image, catalogs, monkeypatch
    )
    _image_view(module, monkeypatch)
    module.key_number(0)
    assert list(mount_queue.queue) == [{"type": "stop_movement"}]
    assert not module._force_gaia_chart
    assert module.object_image.image_type == ImageType.POSS

    # In an eyepiece entry key 0 is the second digit, and sends no stop.
    mount_queue.queue.clear()
    module.key_number(2)
    assert module.eyepiece_input_display
    module.key_number(0)
    assert not module.eyepiece_input_display
    assert module.config_object.equipment.active_eyepiece.focal_length_mm == 20
    assert "stop_movement" not in [c["type"] for c in mount_queue.queue]

    # After the entry key 0 is STOP again.
    mount_queue.queue.clear()
    module.key_number(0)
    assert {"type": "stop_movement"} in list(mount_queue.queue)


@pytest.mark.integration
def test_object_details_zero_key_without_mount_control_changes_the_image(
    display, camera_image, catalogs, monkeypatch
):
    module, _objects, mount_queue = _next_prev_module(
        display, camera_image, catalogs, monkeypatch
    )
    module.config_object.set_option("mount_control", False)
    _image_view(module, monkeypatch)
    module.key_number(0)
    assert module.object_image.image_type == ImageType.GAIA_CHART
    module.key_number(0)
    assert module.object_image.image_type == ImageType.POSS
    assert list(mount_queue.queue) == []


@pytest.mark.integration
def test_object_details_marking_menu_changes_between_image_and_chart(
    display, camera_image, catalogs, monkeypatch
):
    """The left option of the marking menu of the image view: CHART on the
    POSS image, IMAGE on the chart that it selected."""
    module, _objects, _mount_queue = _next_prev_module(
        display, camera_image, catalogs, monkeypatch
    )
    _image_view(module, monkeypatch)
    assert _labels(module.marking_menu) == ["HELP", "Packs", "ALIGN", "CHART"]

    _select_left(module)
    assert module.object_image.image_type == ImageType.GAIA_CHART
    assert _labels(module.marking_menu) == ["SETTINGS", "ANIM", "MARK", "IMAGE"]

    _select_left(module)
    assert module.object_image.image_type == ImageType.POSS
    assert _labels(module.marking_menu) == ["HELP", "Packs", "ALIGN", "CHART"]

    # The other views keep the default menu, also after a chart.
    _select_left(module)
    module.cycle_display_mode()
    assert module.object_display_mode == object_details.DM_DESC
    assert module.marking_menu is module._default_marking_menu


@pytest.mark.integration
def test_object_details_marking_menu_without_the_two_images(
    display, camera_image, catalogs, monkeypatch
):
    module, _objects, _mount_queue = _next_prev_module(
        display, camera_image, catalogs, monkeypatch
    )
    # No Gaia chart: the POSS image has no CHART option.
    _image_view(module, monkeypatch, chart=False)
    assert module.marking_menu is module._default_marking_menu

    # No POSS image: the chart shows, and its menu has no IMAGE option.
    _image_view(module, monkeypatch, poss=False)
    assert _labels(module.marking_menu) == ["SETTINGS", "ANIM", "MARK", "LM"]

    # The chart is selected and there is no chart: IMAGE goes back.
    module._force_gaia_chart = True
    _image_view(module, monkeypatch, chart=False)
    assert module._image_missing
    assert _labels(module.marking_menu) == ["HELP", "Packs", "ALIGN", "IMAGE"]
    _select_left(module)
    assert module.object_image.image_type == ImageType.POSS


def _tracking(module) -> bool:
    return module.config_object.get_option("mount_control_tracking", True)


@pytest.mark.integration
def test_object_details_long_press_seven_switches_tracking(
    display, camera_image, catalogs, monkeypatch
):
    """A long press of 7 turns the tracking setting on or off at once, as
    the menu item does, and never parks. A short press still asks to
    park."""
    module, _objects, mount_queue = _next_prev_module(
        display, camera_image, catalogs, monkeypatch
    )
    module.config_object.set_option("mount_control_tracking", True)
    state = module._mount_page_state
    # From another page of the object.
    module.key_long_number(7)
    assert _tracking(module) is False
    assert list(mount_queue.queue) == [{"type": "reload_config"}]
    module.message.assert_called_with("Tracking off", 1.5)
    assert state.confirming() is None
    # The keypad hold: the cell shows "Track" until the release.
    module._open_mount_page()
    mount_queue.queue.clear()
    manager = MenuManager.__new__(MenuManager)
    manager.stack = [module]
    manager.help_images = None
    manager.marking_menu_stack = []
    manager.key_long_number(7, held=True)
    assert _tracking(module) is True
    module.message.assert_called_with("Tracking on", 1.5)
    assert state.showing_long(7, time.monotonic() + 30)
    manager.arrow_hold_end()
    assert not state.showing_long(7, time.monotonic() + 30)
    assert [c["type"] for c in mount_queue.queue] == ["reload_config"]
    # A short press still asks for the square key before a park.
    mount_queue.queue.clear()
    module.key_number(7)
    assert state.confirming() == "park"
    assert mount_queue.empty()
    # During the park question a long press only cancels it.
    module.key_long_number(7)
    assert state.confirming() is None
    assert _tracking(module) is True
    assert mount_queue.empty()
    # During a GOTO question too.
    module.key_number(1)
    assert state.confirming() == "goto"
    module.key_long_number(7)
    assert state.confirming() is None
    assert _tracking(module) is True
    assert mount_queue.empty()


@pytest.mark.integration
def test_object_details_long_press_seven_on_a_parked_mount(
    display, camera_image, catalogs, monkeypatch
):
    module, _objects, mount_queue = _next_prev_module(
        display, camera_image, catalogs, monkeypatch
    )
    module.config_object.set_option("mount_control_tracking", True)
    UIModule.snapshot = StateSnapshot(
        {
            "mount_status": MountStatus(
                "MOUNT_STOPPED",
                "Parked",
                None,
                0.25,
                "SAL-33",
                time.monotonic(),
                parked=True,
            )
        }
    )
    module.key_long_number(7)
    assert _tracking(module) is False
    assert list(mount_queue.queue) == [{"type": "reload_config"}]
    module.message.assert_called_with("Tracking off\nAfter unpark", 1.5)


@pytest.mark.integration
def test_object_details_long_press_seven_without_a_mount(
    display, camera_image, catalogs, monkeypatch
):
    """Without a connected mount the long press changes nothing, as a
    short press of 7 does."""
    module, _objects, mount_queue = _next_prev_module(
        display, camera_image, catalogs, monkeypatch
    )
    module.config_object.set_option("mount_control_tracking", True)
    UIModule.snapshot = StateSnapshot()
    module.key_long_number(7)
    assert _tracking(module) is True
    assert mount_queue.empty()
    module.message.assert_called_with("Mount not connected", 0.5)
    # Mount control off: the setting stays, and the key says why.
    module.message.reset_mock()
    module.config_object.set_option("mount_control", False)
    module.key_long_number(7)
    assert _tracking(module) is True
    assert mount_queue.empty()
    module.message.assert_called_once_with("Mount control off", 1)


@pytest.mark.integration
def test_reset_step_in_the_mount_settings(monkeypatch):
    monkeypatch.setattr(builtins, "_", lambda text: text)
    items = menu_structure._mount_control_menu["items"]
    names = [item["name"] for item in items]
    assert names[0] == "Mount status"
    assert "Arrows" in names
    reset = items[names.index("Reset step")]
    assert reset["callback"] is callbacks.mount_reset_step
    mount_queue: queue.Queue = queue.Queue()
    module = Mock(command_queues={"mountcontrol": mount_queue})
    module.config_object.equipment.calc_tfov.return_value = 1.0
    callbacks.mount_reset_step(module)
    assert mount_queue.get_nowait() == {
        "type": "set_step_size",
        "step_size": 0.2,
        "tfov": 1.0,
    }
    module.message.assert_called_once_with("Step reset\n20% of field", 1.5)


@pytest.fixture
def altitude_entry(display, camera_image, catalogs, monkeypatch):
    """Opens the entry screen of an altitude limit."""
    monkeypatch.setattr(UIModule, "snapshot", UIModule.snapshot)
    monkeypatch.setattr(builtins, "_", lambda text: text)
    cfg = Config()
    monkeypatch.setattr(cfg, "set_option", cfg._config_dict.__setitem__)
    queues = _make_command_queues()
    queues["mountcontrol"] = queue.Queue()

    def open_entry(name, **options):
        cfg._config_dict.update(options)
        node = next(
            item
            for item in menu_structure._mount_control_menu["items"]
            if item["name"] == name
        )
        module = node["class"](
            display,
            camera_image,
            _make_shared_state("cold"),
            queues,
            cfg,
            catalogs,
            item_definition=node,
            remove_from_stack=Mock(),
        )
        module.message = Mock()
        module.active()
        return module

    return open_entry


@pytest.mark.integration
def test_the_maximum_altitude_is_typed_in_whole_degrees(altitude_entry):
    module = altitude_entry("Max altitude", mount_control_max_alt=70)
    module.key_number(6)
    module.key_number(7)
    module.key_number(1)  # 671 is not possible.
    assert module.number == 67
    module.key_up()
    module.update()
    module.key_right()
    assert module.config_object.get_option("mount_control_max_alt") == 68
    assert module.command_queues["mountcontrol"].get_nowait()["type"] == "reload_config"
    module.remove_from_stack.assert_called_once()


@pytest.mark.integration
def test_an_empty_altitude_limit_is_off(altitude_entry):
    module = altitude_entry("Max altitude", mount_control_max_alt=89)
    module.key_up()
    assert module.number is None
    module.key_down()
    assert module.number == 89
    module.key_minus()
    module.key_minus()
    module.key_square()
    assert module.config_object.get_option("mount_control_max_alt") == 90
    module = altitude_entry("Min altitude", mount_control_min_alt=5)
    module.key_number(0)
    assert module.number == 0
    module.key_down()
    module.key_right()
    assert module.config_object.get_option("mount_control_min_alt") == -90


@pytest.mark.integration
def test_the_minimum_altitude_stays_below_the_maximum(altitude_entry):
    module = altitude_entry(
        "Min altitude", mount_control_min_alt=0, mount_control_max_alt=30
    )
    module.key_number(3)
    module.key_number(0)
    module.key_right()
    module.message.assert_called_once()
    module.remove_from_stack.assert_not_called()
    assert module.config_object.get_option("mount_control_min_alt") == 0


@pytest.mark.integration
def test_the_build_model_page(display, camera_image, catalogs, monkeypatch):
    """The page asks before the telescope moves, shows the place and the
    time left, stops with 0, and shows the end."""
    monkeypatch.setattr(UIModule, "snapshot", UIModule.snapshot)
    monkeypatch.setattr(builtins, "_", lambda text: text)
    queues = _make_command_queues()
    queues["mountcontrol"] = queue.Queue()
    closed = Mock()
    cfg = Config()
    cfg.set_option("mount_control_pointing_model", "pifinder")
    module = UIPointModel(
        display,
        camera_image,
        _make_shared_state("warm"),
        queues,
        cfg,
        catalogs,
        item_definition={},
        remove_from_stack=closed,
    )
    texts: list[str] = []
    draw_lines, draw_hint = module._lines, module._hint
    module._lines = lambda title, lines: (
        texts.extend([title, *lines]) or draw_lines(title, lines)
    )
    module._hint = lambda text: texts.append(text) or draw_hint(text)

    def show(build, distance=0.0, faults=0, error="", state=MODEL_READY):
        status = MountStatus(
            "MOUNT_TRACKING",
            "",
            distance,
            0.25,
            "",
            time.monotonic(),
            error=error,
            error_count=faults,
            build=build,
        )
        info = MountInfo(
            pointing_model=PointingModelInfo(7, 0.05, 1.0, 0.5), model_state=state
        )
        UIModule.snapshot = StateSnapshot({"mount_status": status, "mount_info": info})
        texts.clear()
        module.update()

    def commands():
        out = []
        while not queues["mountcontrol"].empty():
            out.append(queues["mountcontrol"].get_nowait()["type"])
        return out

    # An old result does not show: the page asks, and sends nothing.
    show(ModelBuild(BUILD_DONE))
    assert texts[:2] == ["SCOPE WILL MOVE", "To 6 places"]
    assert "About 4 min" in texts
    assert commands() == []
    module.key_square()
    assert commands() == ["build_model"]
    # A second press before the answer does not start it again.
    module.key_square()
    assert commands() == []
    # The mount process refused: the page keeps the reason.
    for _i in range(2):
        show(None, faults=1, error="No location")
        assert texts[:2] == ["Not started", "No location"]

    module.key_square()
    assert commands() == ["build_model"]
    running = ModelBuild(BUILD_RUNNING, 3, 6, time.monotonic() + 130, 2)
    show(running, distance=45.0, faults=1)
    assert texts == [
        "Point 3/6",
        "Moving 45.0°",
        "3 min left",
        "Solved: 2",
        "0 STOP",
    ]
    show(running, distance=0.1, faults=1)
    assert texts[1] == "Plate solve"
    module.key_square()
    assert commands() == []
    module.key_number(0)
    assert commands() == ["stop_movement"]

    show(ModelBuild(BUILD_STOPPED), faults=1)
    assert texts[0] == "Stopped"
    show(ModelBuild(BUILD_FAILED, solved=2), faults=1)
    assert texts[:4] == [
        "PiFinder model",
        "Failed",
        "Solved: 2",
        "Try an open place",
    ]
    show(ModelBuild(BUILD_FAILED, solved=6), faults=1)
    assert "Try an open place" not in texts
    done = ModelBuild(BUILD_DONE, solved=6)
    show(done, faults=1)
    assert texts[:4] == ["PiFinder model", "Ready", "Solved: 6", "Error 0.05°"]
    assert "Do more gotos" not in texts
    # A good build can give a model that still learns: the page shows the same
    # state as the mount status page.
    show(done, faults=1, state=MODEL_LEARNING)
    assert texts[:5] == [
        "PiFinder model",
        "Learning",
        "Solved: 6",
        "Error 0.05°",
        "Do more gotos",
    ]
    closed.assert_not_called()
    module.key_square()
    closed.assert_called_once()


@pytest.mark.integration
def test_the_align_nexus_page(display, camera_image, catalogs, monkeypatch):
    """The page works without a connected mount. It tells what the user does
    at each place, and the end."""
    monkeypatch.setattr(UIModule, "snapshot", UIModule.snapshot)
    monkeypatch.setattr(builtins, "_", lambda text: text)
    item = find_menu_by_label("nexus_align")
    queues = _make_command_queues()
    queues["mountcontrol"] = queue.Queue()
    module = item["class"](
        display,
        camera_image,
        _make_shared_state("warm"),
        queues,
        Config(),
        catalogs,
        item_definition=item,
        remove_from_stack=Mock(),
    )
    assert isinstance(module, UINexusAlign)
    texts: list[str] = []
    draw_lines = module._lines

    def record(title, lines):
        # Each line fits on the screen.
        width = display.resX - 10
        assert module.draw.textlength(title, font=module.fonts.bold.font) <= width
        for line in lines:
            assert module.draw.textlength(line, font=module.fonts.base.font) <= width
        texts.extend([title, *lines])
        return draw_lines(title, lines)

    module._lines = record

    def show(align, phase="MOUNT_NEXUS_ALIGN", faults=0, error=""):
        status = MountStatus(
            phase,
            "",
            None,
            0.25,
            "",
            time.monotonic(),
            error=error,
            error_count=faults,
            nexus_align=align,
        )
        UIModule.snapshot = StateSnapshot({"mount_status": status})
        texts.clear()
        module.update()
        return list(texts)

    def commands():
        out = []
        while not queues["mountcontrol"].empty():
            out.append(queues["mountcontrol"].get_nowait()["type"])
        return out

    assert show(None, "MOUNT_UNKNOWN")[:2] == ["PUSH BY HAND", "To 2 places"]
    module.key_square()
    assert commands() == ["align_nexus"]
    refused = show(None, "MOUNT_UNKNOWN", 1, "Only for a Nexus")
    assert refused == ["Not started", "Only for a Nexus"]
    module.key_square()
    assert commands() == ["align_nexus"]

    def running(place, wait, azimuth=0):
        return show(NexusAlign(BUILD_RUNNING, place, wait, azimuth), faults=1)

    assert running(1, WAIT_SOLVE) == ["Place 1/2", "Plate solve", "Please wait"]
    assert running(1, WAIT_LOWER) == ["Place 1/2", "Too high", "Point lower"]
    assert running(2, WAIT_PUSH, 35) == [
        "Place 2/2",
        "Push sideways",
        "60° or more",
        "Now: 35°",
    ]
    assert running(2, WAIT_STILL, 70) == ["Place 2/2", "Hold still", "Now: 70°"]
    assert running(3, WAIT_PUSH)[0] == "Place 3/3"
    module.key_number(0)
    assert commands() == ["stop_movement"]

    def end(*args, **kwargs):
        return show(NexusAlign(*args, **kwargs), "MOUNT_UNKNOWN", 1)

    assert end(BUILD_DONE, 2) == ["Nexus aligned", "Gotos can start"]
    assert end(BUILD_DONE, 2, confirmed=False)[0] == "2 syncs sent"
    assert end(BUILD_DONE, 0)[0] == "Already aligned"
    assert end(BUILD_FAILED, 3, reason="Check Align Method") == [
        "Failed",
        "Check Align Method",
    ]
    assert end(BUILD_STOPPED, 1) == ["Stopped", "Not aligned"]
    module.key_square()
    module.remove_from_stack.assert_called_once()


@pytest.mark.integration
def test_the_mount_status_page(display, camera_image, catalogs, monkeypatch):
    """The quick menu STATUS and the Mount status item open the page. It
    draws a full report, scrolls, and says when mount control is off."""
    monkeypatch.setattr(UIModule, "snapshot", UIModule.snapshot)
    monkeypatch.setattr(builtins, "_", lambda text: text)
    item = find_menu_by_label("mount_status")
    assert item["class"] is UIMountStatus
    cfg = Config()
    cfg.set_option("mount_control", True)
    module = UIMountStatus(
        display,
        camera_image,
        _make_shared_state("warm"),
        _make_command_queues(),
        cfg,
        catalogs,
        item_definition=item,
    )
    now = time.monotonic()
    UIModule.snapshot = StateSnapshot(
        {
            "mount_status": MountStatus(
                "MOUNT_TRACKING",
                "Tracking",
                0.5,
                0.25,
                "LX200 OnStep",
                now,
                ra_deg=83.8,
                dec_deg=-5.4,
            ),
            "mount_info": MountInfo(
                connected_at=now - 60,
                connection="serial",
                port="/dev/ttyACM0",
                baud="9600",
                driver="indi_lx200_OnStep",
                driver_version="1.24",
                tracking=True,
                track_mode="TRACK_SIDEREAL",
                synced_at=now - 30,
            ),
        }
    )
    module.update()
    # The overview: one line per group, and no values of a group.
    headers = [item.header for item in module.items()]
    assert headers[:2] == ["Connection", "Driver"]
    assert len(set(headers)) == len(headers)
    assert "Connected" in module.items()[0].lines[0]
    # LEFT leaves the page while all groups are closed.
    assert module.key_left()
    module.key_down()
    module.key_right()
    module.update()
    rows = [item for item in module.items() if item.number]
    assert {item.header for item in rows} == {"Driver"}
    # The cursor goes through the rows. LEFT closes the group and goes back
    # to its header.
    module.key_down()
    assert module._selected == ("Driver", 1)
    assert not module.key_left()
    assert module._selected == ("Driver", 0)
    assert [item.header for item in module.items()] == headers
    # The end of a long list scrolls into view.
    for _press in range(3):
        module.key_down()
    module.key_right()
    for _press in range(40):
        module.key_down()
    module.update()
    assert module._selected[0] == headers[-1]
    lines = sum(len(item.lines) for item in module.items())
    assert module._top == max(0, lines - module._rows.max_visible)
    # Mount control off: one line.
    cfg.set_option("mount_control", False)
    module.update()
    assert [item.lines for item in module.items()] == [["Mount control off"]]
    module.key_right()
    assert module.key_left()


@pytest.mark.integration
def test_nearby_sort_navigation_bounded_by_ranked_window(
    display, camera_image, catalogs
):
    """Navigation stays inside the Nearby window, which is shorter than the catalog.

    The Nearby sort ranks at most ``NEAREST_LIST_CAP`` objects, so the list the
    carousel draws is far shorter than the filtered catalog behind it. Long-DOWN
    scrolls to the last row and RIGHT opens it, so both must be bounded by the
    ranked window rather than by the source list -- otherwise the cursor lands
    on rows that do not exist and opening one raises IndexError.
    """
    cfg = Config()
    shared_state = _make_shared_state("warm")
    command_queues = _make_command_queues()
    catalog_filter = CatalogFilter(shared_state=shared_state)
    catalog_filter.load_from_config(cfg)
    catalogs.set_catalog_filter(catalog_filter)

    module = UIObjectList(
        display,
        camera_image,
        shared_state,
        command_queues,
        cfg,
        catalogs,
        item_definition={
            "name": "All Filtered",
            "class": UIObjectList,
            "objects": "catalogs.filtered",
        },
        add_to_stack=lambda item_definition: None,
    )

    module.current_sort = SortOrder.NEAREST
    module.sort()
    assert module.current_sort == SortOrder.NEAREST, "warm state should have a solve"

    ranked = len(module._menu_items_sorted)
    assert ranked <= NEAREST_LIST_CAP
    # The point of the test: the source list is longer than the ranked window.
    assert len(module._menu_items) > ranked

    # The header still advertises the catalog behind the screen, not the window.
    assert module.catalog_info_1 == str(len(module._menu_items))

    module.key_long_down()
    assert module._current_item_index == ranked - 1

    # Opening the last row must not index past the ranked window.
    module.key_right()
    module.update()

    state = module.serialize_ui_state()
    assert "error" not in state
    assert state["total_items"] == ranked
    assert (
        state["current_item"]
        == module._menu_items_sorted[module._current_item_index].display_name
    )


@pytest.mark.integration
def test_object_details_serialises_from_a_nearby_sorted_list(
    display, camera_image, catalogs
):
    """Object details opened from a Nearby list serialise as state, not an error.

    The Nearby sort hands ``show_object_details`` the ObjectSequence
    ``get_closest_objects`` returns, not a Python list. Anything in
    ``serialize_ui_state`` that needs a real list must still work on it; an
    error there is swallowed by the method's own except clause -- so the whole
    remote state degrades to {"error": ...} for every object reached this way.
    """
    cfg = Config()
    shared_state = _make_shared_state("warm")
    command_queues = _make_command_queues()
    catalog_filter = CatalogFilter(shared_state=shared_state)
    catalog_filter.load_from_config(cfg)
    catalogs.set_catalog_filter(catalog_filter)

    object_list = UIObjectList(
        display,
        camera_image,
        shared_state,
        command_queues,
        cfg,
        catalogs,
        item_definition={
            "name": "All Filtered",
            "class": UIObjectList,
            "objects": "catalogs.filtered",
        },
        add_to_stack=lambda item_definition: None,
    )
    object_list.current_sort = SortOrder.NEAREST
    object_list.sort()

    ranked = object_list._menu_items_sorted
    # The precondition: a multi-element ObjectSequence, not a list.
    assert isinstance(ranked, ObjectSequence)
    assert len(ranked) > 1

    details = UIObjectDetails(
        display,
        camera_image,
        shared_state,
        command_queues,
        cfg,
        catalogs,
        item_definition={
            "name": ranked[0].display_name,
            "class": UIObjectDetails,
            "object": ranked[0],
            "object_list": ranked,
            "label": "object_details",
        },
    )

    state = details.serialize_ui_state()
    assert "error" not in state, state.get("error")
    assert state["object_list_length"] == len(ranked)


@pytest.mark.integration
def test_all_ui_modules_covered():
    """Fail if a UIModule subclass is reached by neither discovery path.

    Guards against a newly-added screen silently escaping smoke coverage.
    Known, deliberate exceptions live in _COVERAGE_SKIP
    with a documented reason.
    """
    covered = {_resolve_class_name(node["class"]) for node in _MENU_NODES}
    covered |= set(_DYNAMIC_IDS)

    defined = _all_uimodule_subclasses()
    uncovered = defined - covered - set(_COVERAGE_SKIP)

    assert not uncovered, (
        "UIModule subclasses with no smoke coverage: "
        f"{sorted(uncovered)}. Wire them into the menu tree, add a fixture"
        " to _DYNAMIC_IDS, or document an exception in _COVERAGE_SKIP."
    )


class _CameraSolve:
    """The part of a solution that the polar alignment wizard reads."""

    def __init__(self, ra: float, dec: float, roll: float, solve_time: float):
        pointing = Mock()
        pointing.RA, pointing.Dec, pointing.Roll = ra, dec, roll
        self.pointing = Mock()
        self.pointing.camera.solve = pointing
        self.last_solve_success = solve_time

    def has_pointing(self) -> bool:
        return True


POLAR_DT = datetime.datetime(2026, 11, 12, 22, 0, tzinfo=datetime.timezone.utc)
# Sidereal rate in degrees per second.
SIDEREAL_DEG_S = 360.0 / 86164.0905


class _PolarRig:
    """The wizard with a mount status and a camera solve that the test
    sets. The clock of the wizard is POLAR_DT plus `later` seconds."""

    def __init__(self, display, camera_image, catalogs, mount_control=True):
        self.cfg = Config()
        self.cfg.set_option("mount_control", mount_control)
        shared_state = _make_shared_state("warm")
        self.location = shared_state.location()
        command_queues = _make_command_queues()
        self.mount_queue = command_queues["mountcontrol"]
        while not self.mount_queue.empty():
            self.mount_queue.get_nowait()
        self.module = UIPolarAlign(
            display,
            camera_image,
            shared_state,
            command_queues,
            self.cfg,
            catalogs,
            item_definition={"name": "Polar Align", "class": UIPolarAlign},
        )
        self.lst_deg = local_sidereal_deg(POLAR_DT, self.location.lon)

    def show(
        self,
        ra,
        dec=30.0,
        rotation="",
        rotation_id=0,
        mount_ra=None,
        fresh=True,
        later=0.0,
        altaz=False,
        phase="MOUNT_TRACKING",
        parked=False,
        pier_side="",
    ) -> None:
        """Give the wizard a frame: the camera solve at (ra, dec), and the
        mount at mount_ra (the default is the camera RA)."""
        now = time.monotonic()
        status = MountStatus(
            phase,
            "",
            None,
            1.0,
            "Simulator",
            now,
            ra_deg=ra if mount_ra is None else mount_ra,
            dec_deg=dec,
            rotation_id=rotation_id,
            rotation=rotation,
            altaz=altaz,
            parked=parked,
            pier_side=pier_side,
        )
        solve_time = now if fresh else now - 10
        UIModule.snapshot = StateSnapshot(
            {
                "mount_status": status,
                "solution": _CameraSolve(ra, dec, 10.0, solve_time),
                "location": self.location,
                "datetime": (
                    POLAR_DT + datetime.timedelta(seconds=later),
                    time.monotonic(),
                ),
            }
        )
        self.module.update()

    def sent(self) -> dict:
        return self.mount_queue.get_nowait()

    def close(self) -> None:
        UIModule.snapshot = StateSnapshot()
        self.cfg.set_option("mount_control", False)


@pytest.fixture
def polar_rig(display, camera_image, catalogs):
    rig = _PolarRig(display, camera_image, catalogs)
    yield rig
    rig.close()


def _capture_three_points(rig: _PolarRig, monkeypatch) -> float:
    """Run the mount mode from hour angle 30° west to the result. Return
    the RA of the last point."""
    module = rig.module
    monkeypatch.setattr(polar_align, "MOUNT_SETTLE_SECS", 0.0)
    ra = (rig.lst_deg - 30.0) % 360.0
    rig.show(ra, fresh=False)
    assert module._mount_available()
    module.key_square()  # intro -> aim
    assert module._mount_mode()
    module.key_square()  # capture point 1
    assert module.state == PAState.WAIT_SOLVE
    rig.show(ra)
    assert len(module.solves) == 1
    assert module.state == PAState.ROTATE
    first = rig.sent()
    # Hour angle 30° has no room toward the meridian: the mount turns west
    # (RA falls), by less than the 30° that it prefers.
    assert first["type"] == "rotate_ra"
    # The plan uses the hour angle at the time of the plan. The sky turns
    # about 0.004° per second while the test runs, so the angles get a
    # tolerance.
    assert first["angle_deg"] == pytest.approx(-21.5, abs=0.01)

    # The wizard waits for the result of its own command.
    rig.show(ra, rotation=ROTATION_DONE, rotation_id=first["id"] - 1, fresh=False)
    assert module.state == PAState.ROTATE
    rig.show(ra, rotation=ROTATION_TURNING, rotation_id=first["id"], fresh=False)
    assert module.state == PAState.ROTATE
    ra += first["angle_deg"]
    rig.show(ra, rotation=ROTATION_DONE, rotation_id=first["id"], fresh=False)
    assert module.state == PAState.WAIT_SOLVE
    assert len(module.solves) == 1

    rig.show(ra, rotation=ROTATION_DONE, rotation_id=first["id"])
    assert len(module.solves) == 2
    second = rig.sent()
    # The second rotation has the direction and the angle of the first.
    assert second["angle_deg"] == pytest.approx(first["angle_deg"], abs=0.01)
    assert second["id"] != first["id"]
    ra += second["angle_deg"]
    rig.show(ra, rotation=ROTATION_DONE, rotation_id=second["id"], fresh=False)
    assert module.state == PAState.WAIT_SOLVE
    rig.show(ra, rotation=ROTATION_DONE, rotation_id=second["id"])
    # The last capture ends the tracking for the rotations.
    assert rig.sent() == {"type": "end_rotation_tracking"}
    assert rig.mount_queue.empty()
    return ra


@pytest.mark.integration
def test_polar_align_mount_mode_computes_from_three_solves(polar_rig, monkeypatch):
    """With a connected mount, the wizard captures point 1 on SQUARE, turns
    the RA axis two times in one direction, and computes the result from
    three different solves."""
    module = polar_rig.module
    _capture_three_points(polar_rig, monkeypatch)
    assert module.state == PAState.ADJUST
    assert len({solve[0] for solve in module.solves}) == 3
    assert module.result["n_points"] == 3
    assert module.result["sweep"] == pytest.approx(43.0, abs=0.5)
    # The camera turned about the pole of the sky: the error is small.
    assert abs(module.result["dAlt"]) < 0.5
    assert abs(module.result["dAz"]) < 0.5


@pytest.mark.integration
def test_polar_align_waits_for_the_settle_time(polar_rig):
    module = polar_rig.module
    ra = (polar_rig.lst_deg - 30.0) % 360.0
    polar_rig.show(ra, fresh=False)
    module.key_square()
    module.key_square()
    polar_rig.show(ra)
    command = polar_rig.sent()
    polar_rig.show(ra, rotation=ROTATION_DONE, rotation_id=command["id"])
    # A solve from before the end of the settle time is not a capture.
    assert module.state == PAState.WAIT_SOLVE
    assert module.capture_request_time > time.monotonic() + 1.0
    assert len(module.solves) == 1


@pytest.mark.integration
def test_polar_align_does_not_capture_after_a_failed_rotation(polar_rig):
    """A rotation that the mount refused or stopped gives no capture.
    SQUARE sends the same rotation again."""
    module = polar_rig.module
    ra = (polar_rig.lst_deg - 30.0) % 360.0
    polar_rig.show(ra, fresh=False)
    module.key_square()
    module.key_square()
    polar_rig.show(ra)
    first = polar_rig.sent()

    polar_rig.show(ra, rotation=ROTATION_REFUSED, rotation_id=first["id"])
    assert module.state == PAState.AIM
    assert len(module.solves) == 1

    module.key_square()
    assert module.state == PAState.ROTATE
    again = polar_rig.sent()
    assert again["angle_deg"] == pytest.approx(first["angle_deg"], abs=0.01)
    assert len(module.solves) == 1

    # MINUS while the mount turns stops the mount. The rotation stays open.
    module.key_minus()
    assert polar_rig.sent() == {"type": "stop_movement"}
    assert module.state == PAState.AIM
    module.key_square()
    assert polar_rig.sent()["type"] == "rotate_ra"

    # A mount that goes away ends the wait, with a stop.
    polar_rig.show(ra, phase="MOUNT_UNKNOWN", fresh=False)
    assert module.state == PAState.AIM
    assert polar_rig.sent() == {"type": "stop_movement"}


def _drawn_texts(module) -> list:
    """The texts of the next frames, in a list that the test reads."""
    texts: list = []
    draw_text = module.draw.text

    def record(xy, text, *args, **kwargs):
        texts.append(text)
        return draw_text(xy, text, *args, **kwargs)

    module.draw.text = record
    return texts


@pytest.mark.integration
def test_polar_align_keeps_the_platform_mode_after_a_late_connect(polar_rig):
    """The mode is set when the wizard leaves the intro. A mount that
    connects later does not turn, and its RA does not move the target."""
    module = polar_rig.module
    ra = (polar_rig.lst_deg - 30.0) % 360.0
    polar_rig.show(ra, phase="MOUNT_UNKNOWN", fresh=False)
    module.key_square()
    assert module.state == PAState.AIM
    assert not module._mount_mode()
    texts = _drawn_texts(module)
    polar_rig.show(ra, fresh=False)
    assert module._mount_available()
    assert "PLATFORM" in texts and "Rotate platform" not in texts
    module.key_square()
    polar_rig.show(ra)
    assert len(module.solves) == 1
    assert module.state == PAState.AIM
    assert polar_rig.mount_queue.empty()
    assert module._mount_ra() is None
    assert module._mount_ras == [None]
    texts.clear()
    polar_rig.show(ra, fresh=False)
    assert "Rotate platform" in texts


@pytest.mark.integration
def test_polar_align_shows_a_lost_mount(polar_rig):
    """A mount that goes away during the mount mode: the wizard says so,
    keeps the mount mode, and offers a new turn or a cancel."""
    module = polar_rig.module
    module.message = Mock()
    ra = (polar_rig.lst_deg - 30.0) % 360.0
    polar_rig.show(ra, fresh=False)
    module.key_square()
    module.key_square()
    polar_rig.show(ra)
    first = polar_rig.sent()
    assert module.state == PAState.ROTATE

    texts = _drawn_texts(module)
    polar_rig.show(ra, phase="MOUNT_UNKNOWN", fresh=False)
    module.message.assert_called_with("Mount lost", 2)
    assert module.state == PAState.AIM
    # The stop drops the rotation if it still waits for the mount process.
    assert polar_rig.sent() == {"type": "stop_movement"}
    assert module._mount_mode() and module._mount_lost()
    assert "Mount lost." in texts and "MOUNT" in texts
    assert not any("platform" in text for text in texts)
    # The hint offers only the cancel: SQUARE needs the mount.
    assert any("CANCEL" in text for text in texts)
    assert not any("TURN" in text or "CAPTURE" in text for text in texts)

    # SQUARE does not capture without the mount.
    module.key_square()
    module.message.assert_called_with("Connect the mount", 2)
    assert module.state == PAState.AIM
    assert polar_rig.mount_queue.empty()
    assert len(module.solves) == 1

    # The mount is back: SQUARE turns again with the same plan.
    polar_rig.show(ra, fresh=False)
    module.key_square()
    again = polar_rig.sent()
    assert again["angle_deg"] == pytest.approx(first["angle_deg"], abs=0.01)
    assert module.state == PAState.ROTATE

    # The mount goes away again, and MINUS cancels the measurement.
    polar_rig.show(ra, phase="MOUNT_UNKNOWN", fresh=False)
    assert polar_rig.sent() == {"type": "stop_movement"}
    module.key_minus()
    assert module.state == PAState.INTRO
    assert polar_rig.sent() == {"type": "end_rotation_tracking"}
    assert module._use_mount is None


@pytest.mark.integration
def test_polar_align_lost_mount_after_a_capture(polar_rig, monkeypatch):
    """The mount goes away during the capture after a turn: the wizard does
    not send the next turn, and waits in AIM."""
    module = polar_rig.module
    module.message = Mock()
    monkeypatch.setattr(polar_align, "MOUNT_SETTLE_SECS", 0.0)
    ra = (polar_rig.lst_deg - 30.0) % 360.0
    polar_rig.show(ra, fresh=False)
    module.key_square()
    module.key_square()
    polar_rig.show(ra)
    first = polar_rig.sent()
    ra += first["angle_deg"]
    polar_rig.show(ra, rotation=ROTATION_DONE, rotation_id=first["id"], fresh=False)
    assert module.state == PAState.WAIT_SOLVE
    polar_rig.show(ra, phase="MOUNT_UNKNOWN")
    assert len(module.solves) == 2
    module.message.assert_called_with("Mount lost", 2)
    assert module.state == PAState.AIM
    assert polar_rig.mount_queue.empty()
    assert module._rotation_pending


@pytest.mark.integration
def test_polar_align_stops_an_unanswered_turn(polar_rig):
    """Without a status for its rotate_ra command the wizard stops the
    mount after MOUNT_ANSWER_SECS and waits in AIM. SQUARE turns again."""
    module = polar_rig.module
    module.message = Mock()
    ra = (polar_rig.lst_deg - 30.0) % 360.0
    polar_rig.show(ra, fresh=False)
    module.key_square()
    module.key_square()
    polar_rig.show(ra)
    first = polar_rig.sent()
    assert module.state == PAState.ROTATE

    # The status of an older command is no answer.
    module._rotation_sent = time.monotonic() - polar_align.MOUNT_ANSWER_SECS + 1.0
    polar_rig.show(ra, rotation=ROTATION_DONE, rotation_id=first["id"] - 1)
    assert module.state == PAState.ROTATE
    assert polar_rig.mount_queue.empty()

    module._rotation_sent = time.monotonic() - polar_align.MOUNT_ANSWER_SECS - 0.1
    polar_rig.show(ra, rotation=ROTATION_DONE, rotation_id=first["id"] - 1)
    assert module.state == PAState.AIM
    assert polar_rig.sent() == {"type": "stop_movement"}
    module.message.assert_called_with("Mount did not answer", 2)
    assert len(module.solves) == 1

    module.key_square()
    again = polar_rig.sent()
    assert again["type"] == "rotate_ra" and again["id"] != first["id"]
    assert module.state == PAState.ROTATE
    # An answer in time: no stop.
    polar_rig.show(ra, rotation=ROTATION_TURNING, rotation_id=again["id"])
    module._rotation_sent -= 60.0
    polar_rig.show(ra, rotation=ROTATION_TURNING, rotation_id=again["id"])
    assert module.state == PAState.ROTATE
    assert polar_rig.mount_queue.empty()


@pytest.mark.integration
def test_polar_align_keeps_the_points_during_a_turn_and_a_capture(
    polar_rig, monkeypatch
):
    """REDO PT does not drop a point while the mount turns or the wizard
    waits for the capture after a turn, also from STATS. The roll toggle
    there changes the fit setting only."""
    module = polar_rig.module
    module.message = Mock()
    monkeypatch.setattr(polar_align, "MOUNT_SETTLE_SECS", 0.0)
    ra = (polar_rig.lst_deg - 30.0) % 360.0
    polar_rig.show(ra, fresh=False)
    module.key_square()
    module.key_square()
    polar_rig.show(ra)
    first = polar_rig.sent()
    assert module.state == PAState.ROTATE
    module.mm_redo_point(None, None)
    module.message.assert_called_with("Wait for the turn", 2)
    assert module.state == PAState.ROTATE and len(module.solves) == 1

    ra += first["angle_deg"]
    polar_rig.show(ra, rotation=ROTATION_DONE, rotation_id=first["id"], fresh=False)
    assert module.state == PAState.WAIT_SOLVE
    module.mm_redo_point(None, None)
    module.message.assert_called_with("Wait for the capture", 2)
    assert module.state == PAState.WAIT_SOLVE and len(module.solves) == 1

    polar_rig.show(ra, rotation=ROTATION_DONE, rotation_id=first["id"])
    second = polar_rig.sent()
    assert module.state == PAState.ROTATE and len(module.solves) == 2
    # STATS during the second turn computes a result from two points.
    module.mm_stats(None, None)
    assert module.state == PAState.STATS and module.result is not None
    module.mm_redo_point(None, None)
    module.message.assert_called_with("Wait for the turn", 2)
    assert len(module.solves) == 2
    module.mm_toggle_roll(None, None)
    assert module.ignore_roll
    assert module.state == PAState.STATS
    assert polar_rig.mount_queue.empty()
    module.key_square()
    assert module.state == PAState.ROTATE

    ra += second["angle_deg"]
    polar_rig.show(ra, rotation=ROTATION_DONE, rotation_id=second["id"], fresh=False)
    polar_rig.show(ra, rotation=ROTATION_DONE, rotation_id=second["id"])
    assert module.state == PAState.ADJUST
    assert module.result["n_points"] == 3 and module.result["ignore_roll"]
    # After the captures the toggle computes again, and REDO PT drops.
    module.mm_toggle_roll(None, None)
    assert not module.result["ignore_roll"]
    module.mm_redo_point(None, None)
    assert module.state == PAState.AIM and len(module.solves) == 2


@pytest.mark.integration
def test_polar_align_ends_the_rotation_tracking_at_a_cancel_and_an_exit(polar_rig):
    """The tracking for the rotations stays on between the rotations and
    ends when the wizard is cancelled or left."""
    module = polar_rig.module
    ra = (polar_rig.lst_deg - 30.0) % 360.0
    polar_rig.show(ra, fresh=False)
    module.key_square()
    module.key_square()
    polar_rig.show(ra)
    first = polar_rig.sent()
    polar_rig.show(ra, rotation=ROTATION_REFUSED, rotation_id=first["id"])
    assert module.state == PAState.AIM
    assert polar_rig.mount_queue.empty()
    module.key_minus()
    assert module.state == PAState.INTRO
    assert polar_rig.sent() == {"type": "end_rotation_tracking"}
    # Once.
    module.inactive()
    assert polar_rig.mount_queue.empty()

    module.key_square()
    module.key_square()
    polar_rig.show(ra)
    assert polar_rig.sent()["type"] == "rotate_ra"
    module.inactive()
    assert polar_rig.sent() == {"type": "end_rotation_tracking"}
    assert polar_rig.mount_queue.empty()


@pytest.mark.integration
@pytest.mark.parametrize("hour_angle", [100.0, -100.0, 150.0])
def test_polar_align_refuses_a_start_far_from_the_meridian(polar_rig, hour_angle):
    module = polar_rig.module
    module.message = Mock()
    polar_rig.show((polar_rig.lst_deg - hour_angle) % 360.0)
    module.key_square()
    module.key_square()
    assert module.state == PAState.AIM
    module.message.assert_called_once_with("No room to turn: press 5", 3)
    assert module.solves == []
    assert polar_rig.mount_queue.empty()


@pytest.mark.integration
@pytest.mark.parametrize(
    "hour_angle, dec",
    [
        (-1.0, -40.0),  # on the meridian, 16° high: the sky sim test
        (60.0, -20.0),  # 11° high
    ],
)
def test_polar_align_refuses_a_start_that_is_too_low(polar_rig, hour_angle, dec):
    """The altitude limit is the only cause: the screen says to aim
    higher, not to move nearer the meridian."""
    module = polar_rig.module
    module.message = Mock()
    polar_rig.show((polar_rig.lst_deg - hour_angle) % 360.0, dec=dec)
    module.key_square()
    module.key_square()
    assert module.state == PAState.AIM
    module.message.assert_called_once_with("Too low: aim higher", 3)
    assert module.solves == []


@pytest.mark.integration
@pytest.mark.parametrize(
    "hour_angle, pier_side", [(10.0, PIER_WEST), (-10.0, PIER_EAST)]
)
def test_polar_align_refuses_a_start_with_the_counterweight_up(
    polar_rig, hour_angle, pier_side
):
    """Past the meridian without a flip only a turn toward the meridian is
    safe. 10° from the meridian has no room for it."""
    module = polar_rig.module
    module.message = Mock()
    polar_rig.show((polar_rig.lst_deg - hour_angle) % 360.0, pier_side=pier_side)
    module.key_square()
    module.key_square()
    assert module.state == PAState.AIM
    module.message.assert_called_once_with("Flip sides: press 5", 3)
    assert module.solves == []
    assert polar_rig.mount_queue.empty()


@pytest.mark.integration
@pytest.mark.parametrize(
    "hour_angle, pier_side, angle_deg",
    [
        (40.0, PIER_WEST, 12.5),  # counterweight up: toward the meridian
        (-40.0, PIER_EAST, -12.5),
        (30.0, PIER_EAST, -21.5),  # counterweight down: as without a side
        (30.0, "", -21.5),
    ],
)
def test_polar_align_plans_with_the_pier_side(
    polar_rig, hour_angle, pier_side, angle_deg
):
    module = polar_rig.module
    ra = (polar_rig.lst_deg - hour_angle) % 360.0
    polar_rig.show(ra, fresh=False, pier_side=pier_side)
    module.key_square()
    module.key_square()
    polar_rig.show(ra, pier_side=pier_side)
    # The plan uses the hour angle at the time of the plan. The sky turns
    # about 0.004° per second while the test runs, so an exact compare
    # fails on a slow computer.
    assert polar_rig.sent()["angle_deg"] == pytest.approx(angle_deg, abs=0.01)


@pytest.mark.integration
def test_polar_align_does_not_turn_an_altaz_mount(polar_rig):
    """An alt-az mount gets a message and the capture by hand."""
    module = polar_rig.module
    module.message = Mock()
    ra = (polar_rig.lst_deg - 30.0) % 360.0
    polar_rig.show(ra, altaz=True, fresh=False)
    assert not module._mount_mode()
    module.key_square()
    module.message.assert_called_once_with("Alt-az mount: turn by hand", 3)
    module.key_square()
    polar_rig.show(ra, altaz=True)
    assert len(module.solves) == 1
    assert module.state == PAState.AIM
    assert polar_rig.mount_queue.empty()


@pytest.mark.integration
def test_polar_align_does_not_turn_a_parked_mount(polar_rig):
    """A parked mount gets a message and no capture."""
    module = polar_rig.module
    module.message = Mock()
    ra = (polar_rig.lst_deg - 30.0) % 360.0
    polar_rig.show(ra, parked=True, fresh=False)
    module.key_square()
    module.key_square()
    module.message.assert_called_once_with("Unpark the mount", 2)
    assert module.state == PAState.AIM
    assert module.solves == []
    assert polar_rig.mount_queue.empty()


@pytest.mark.integration
def test_polar_align_plans_inside_the_altitude_limit(polar_rig, monkeypatch):
    """With a 30° altitude limit the two turns to the west end at hour
    angle 72.1°, where the altitude is 30°: each turn is 15.1°."""
    module = polar_rig.module
    # Only in memory: set_option writes the config file.
    monkeypatch.setitem(polar_rig.cfg._config_dict, "mount_control_min_alt", 30)
    ra = (polar_rig.lst_deg - 30.0) % 360.0
    polar_rig.show(ra, fresh=False)
    module.key_square()
    module.key_square()
    polar_rig.show(ra)
    assert polar_rig.sent()["angle_deg"] == pytest.approx(-15.07, abs=0.01)


@pytest.mark.integration
def test_polar_align_target_follows_a_mount_that_tracks(polar_rig, monkeypatch):
    """During the adjustment the mount tracks: the camera stays on the same
    sky position, and the offset to the target must stay the same."""
    module = polar_rig.module
    ra = _capture_three_points(polar_rig, monkeypatch)
    start = module._current_offset()
    polar_rig.show(ra, later=600.0)
    tracked = module._current_offset()
    assert tracked[0] == pytest.approx(start[0], abs=0.03)
    assert tracked[1] == pytest.approx(start[1], abs=0.03)

    # A mount that does not track: the camera stays on the same ground
    # position, and the mount reports the same change of the RA.
    drift = 600.0 * SIDEREAL_DEG_S
    polar_rig.show(ra + drift, later=600.0)
    stopped = module._current_offset()
    assert stopped[0] == pytest.approx(start[0], abs=0.03)
    assert stopped[1] == pytest.approx(start[1], abs=0.03)

    # The user moves the mount 1° in RA: the target moves with it.
    polar_rig.show(ra + 1.0, later=600.0)
    moved = module._current_offset()
    assert moved[0] == pytest.approx(start[0], abs=0.03)
    assert moved[1] == pytest.approx(start[1], abs=0.03)

    # The adjusters move the camera and not the RA axis: the offset shows.
    polar_rig.show(ra + 1.0, mount_ra=ra, later=600.0)
    adjusted = module._current_offset()
    assert math.hypot(adjusted[0] - start[0], adjusted[1] - start[1]) > 0.5


@pytest.mark.integration
def test_polar_align_target_is_fixed_to_the_ground_without_a_mount(
    polar_rig, monkeypatch
):
    """Without mount control the target stays a fixed ground direction, as
    for a platform that the user turns by hand."""
    module = polar_rig.module
    ra = _capture_three_points(polar_rig, monkeypatch)
    start = module._current_offset()
    polar_rig.cfg.set_option("mount_control", False)
    drift = 600.0 * SIDEREAL_DEG_S
    polar_rig.show(ra + drift, later=600.0)
    fixed = module._current_offset()
    assert fixed[0] == pytest.approx(start[0], abs=0.03)
    assert fixed[1] == pytest.approx(start[1], abs=0.03)


@pytest.fixture
def platform_rig(display, camera_image, catalogs):
    rig = _PolarRig(display, camera_image, catalogs, mount_control=False)
    yield rig
    rig.close()


def _capture_by_hand(rig: "_PolarRig", ra: float) -> None:
    """Platform mode: turn to ra, press SQUARE and give a fresh solve."""
    rig.show(ra, fresh=False)
    rig.module.key_square()
    rig.show(ra)


@pytest.mark.integration
def test_polar_align_drops_a_point_too_near_the_point_before(platform_rig):
    """Platform mode: each point must be MIN_STEP_PLATFORM_DEG from the
    point before it. A nearer capture is dropped with "Rotate more". Three
    points fit in the 15° travel of a platform."""
    module = platform_rig.module
    module.message = Mock()
    ra = (platform_rig.lst_deg - 30.0) % 360.0
    platform_rig.show(ra, fresh=False)
    module.key_square()  # intro -> aim
    assert not module._mount_mode()
    _capture_by_hand(platform_rig, ra)
    assert len(module.solves) == 1

    _capture_by_hand(platform_rig, ra + 3.0)
    assert len(module.solves) == 1
    assert module.state == PAState.AIM
    module.message.assert_called_with("Rotate more", 2)

    _capture_by_hand(platform_rig, ra + 7.5)
    assert len(module.solves) == 2
    texts = _drawn_texts(module)
    platform_rig.show(ra + 7.5, fresh=False)
    assert "Rotate 5° more" in texts

    # Point 3 at 2.5° from point 2: dropped, although it is 10° from point 1.
    module.message.reset_mock()
    _capture_by_hand(platform_rig, ra + 10.0)
    assert len(module.solves) == 2
    module.message.assert_called_with("Rotate more", 2)

    _capture_by_hand(platform_rig, ra + 15.0)
    assert len(module.solves) == 3
    assert module.state == PAState.ADJUST
    assert abs(module.result["sweep"]) == pytest.approx(15.0, abs=0.1)


@pytest.mark.integration
@pytest.mark.parametrize(
    "fit, sweep, verdict",
    [
        (0.3, 60.0, "ok"),
        (5.0, 60.0, "mid"),  # 20'
        (9.2, 60.0, "bad"),  # 37': the Dec bump of the sky sim test
        (2.0, 60.0, "ok"),  # 8'
        (2.0, 20.0, "mid"),  # 23': the same fit with a smaller sweep
        (float("nan"), 60.0, ""),
    ],
)
def test_polar_align_fit_rating_uses_the_sweep(polar_rig, fit, sweep, verdict):
    assert polar_rig.module._fit_verdict(fit, sweep) == verdict


def _start_mount_mode(rig: "_PolarRig", hour_angle: float = -75.0) -> float:
    """Leave the intro in mount mode and capture point 1 at the hour angle.
    Return the RA of point 1."""
    ra = (rig.lst_deg - hour_angle) % 360.0
    rig.show(ra, fresh=False)
    rig.module.key_square()  # intro -> aim
    rig.module.key_square()
    rig.show(ra)
    assert len(rig.module.solves) == 1
    return ra


@pytest.mark.integration
def test_polar_align_turns_only_the_rest_after_a_stop(polar_rig, monkeypatch):
    """A stop during a turn, then TURN: the mount turns only the rest of the
    planned turn. The next turn ends at the end of the plan."""
    module = polar_rig.module
    monkeypatch.setattr(polar_align, "MOUNT_SETTLE_SECS", 0.0)
    ra = _start_mount_mode(polar_rig)
    first = polar_rig.sent()
    # Hour angle -75° has room for two full steps toward the meridian, to
    # the west (the RA falls).
    assert first["angle_deg"] == pytest.approx(-30.0, abs=0.01)

    polar_rig.show(ra, rotation=ROTATION_TURNING, rotation_id=first["id"], fresh=False)
    ra -= 25.6
    polar_rig.show(ra, rotation=ROTATION_TURNING, rotation_id=first["id"], fresh=False)
    module.key_minus()
    assert polar_rig.sent() == {"type": "stop_movement"}
    assert module.state == PAState.AIM and module._rotation_pending

    polar_rig.show(ra, rotation=ROTATION_STOPPED, rotation_id=first["id"], fresh=False)
    # 25.6° is far enough for a capture here: key 5 turns the rest.
    module.key_number(5)
    rest = polar_rig.sent()
    assert rest["type"] == "rotate_ra"
    assert rest["angle_deg"] == pytest.approx(-4.4, abs=0.01)

    # The mount turns at least 5°: 0.6° more than the rest.
    ra -= 5.0
    polar_rig.show(ra, rotation=ROTATION_DONE, rotation_id=rest["id"], fresh=False)
    polar_rig.show(ra, rotation=ROTATION_DONE, rotation_id=rest["id"])
    assert len(module.solves) == 2
    # The third turn ends at 60° from point 1.
    third = polar_rig.sent()
    assert third["angle_deg"] == pytest.approx(-29.4, abs=0.01)


@pytest.mark.integration
def test_polar_align_rest_counts_the_tracking(polar_rig):
    """Tracking also turns the RA axis: the hour angle grows while the RA
    stays. Toward the west, that is part of the turn."""
    module = polar_rig.module
    ra = _start_mount_mode(polar_rig)
    first = polar_rig.sent()
    polar_rig.show(ra, rotation=ROTATION_REFUSED, rotation_id=first["id"], fresh=False)
    assert module.state == PAState.AIM
    # 240 s later the mount (tracking) is 1° farther to the west.
    polar_rig.show(ra, later=240.0, fresh=False)
    assert module._rest_of_turn() == pytest.approx(
        30.0 - 240.0 * SIDEREAL_DEG_S, abs=1e-3
    )
    module.key_square()
    assert polar_rig.sent()["angle_deg"] == pytest.approx(-29.0, abs=0.01)


@pytest.mark.integration
def test_polar_align_late_stop_does_not_add_to_the_plan(polar_rig, monkeypatch):
    """A late stop takes the mount past the end of the plan (61° after
    the first turn). The wizard sends no more turns."""
    module = polar_rig.module
    monkeypatch.setattr(polar_align, "MOUNT_SETTLE_SECS", 0.0)
    ra = _start_mount_mode(polar_rig)
    first = polar_rig.sent()
    ra -= 61.0
    polar_rig.show(ra, rotation=ROTATION_STALE, rotation_id=first["id"], fresh=False)
    assert module.state == PAState.AIM
    assert module._rest_of_turn() == pytest.approx(-31.0, abs=0.01)
    assert polar_rig.mount_queue.empty()


def _stop_turn_at(rig: "_PolarRig", ra: float, turned: float) -> float:
    """The first turn (to the west) stops after `turned` degrees. Return
    the RA there."""
    first = rig.sent()
    assert first["type"] == "rotate_ra"
    ra -= turned
    rig.show(ra, rotation=ROTATION_STOPPED, rotation_id=first["id"], fresh=False)
    assert rig.module.state == PAState.AIM and rig.module._rotation_pending
    return ra


@pytest.mark.integration
def test_polar_align_captures_here_after_a_stop(polar_rig, monkeypatch):
    """After a stop at 25.6°, SQUARE captures at that position. The next
    turn is one step, so the sweep stays inside the plan."""
    module = polar_rig.module
    monkeypatch.setattr(polar_align, "MOUNT_SETTLE_SECS", 0.0)
    ra = _stop_turn_at(polar_rig, _start_mount_mode(polar_rig), 25.6)
    texts = _drawn_texts(module)
    polar_rig.show(ra, fresh=False)
    assert "Turned 26°." in texts
    assert "Capture here, or" in texts and "5 TURN" in texts
    assert any("CAPTURE" in text for text in texts)

    module.key_square()
    assert module.state == PAState.WAIT_SOLVE
    assert polar_rig.mount_queue.empty()
    polar_rig.show(ra)
    assert len(module.solves) == 2
    assert module.state == PAState.ROTATE
    second = polar_rig.sent()
    assert second["angle_deg"] == pytest.approx(-30.0, abs=0.01)


@pytest.mark.integration
def test_polar_align_turns_the_rest_after_a_short_turn(polar_rig):
    """After a stop at 8°, a capture is too near point 1: SQUARE turns the
    rest."""
    module = polar_rig.module
    ra = _stop_turn_at(polar_rig, _start_mount_mode(polar_rig), 8.0)
    texts = _drawn_texts(module)
    polar_rig.show(ra, fresh=False)
    assert "The mount did" in texts and "Capture here, or" not in texts
    module.key_square()
    assert polar_rig.sent()["angle_deg"] == pytest.approx(-22.0, abs=0.01)
    assert module.state == PAState.ROTATE


@pytest.mark.integration
def test_polar_align_after_a_late_stop_solves_with_two_points(polar_rig, monkeypatch):
    """A late stop takes the mount to 61°, past the plan of 60°. SQUARE
    captures point 2 there. The wizard sends no third turn and offers
    the result with two points."""
    module = polar_rig.module
    module.message = Mock()
    monkeypatch.setattr(polar_align, "MOUNT_SETTLE_SECS", 0.0)
    ra = _stop_turn_at(polar_rig, _start_mount_mode(polar_rig), 61.0)
    module.key_square()
    polar_rig.show(ra)
    assert len(module.solves) == 2
    assert module.state == PAState.AIM
    assert polar_rig.mount_queue.empty()
    assert module._pending_options() == (False, False)
    texts = _drawn_texts(module)
    polar_rig.show(ra, fresh=False)
    assert "No room to turn." in texts and "0 SOLVE NOW" in texts

    module.key_square()
    module.message.assert_called_with("No room: press 0 to solve", 2)
    module.key_number(5)
    assert polar_rig.mount_queue.empty()
    module.key_number(0)
    assert module.state == PAState.ADJUST
    assert abs(module.result["sweep"]) == pytest.approx(61.0, abs=0.1)


@pytest.mark.integration
@pytest.mark.parametrize(
    "mount_control, dec, readout, advice",
    [
        (True, 82.0, "Pole 8° OK", "Aim 6-12° from"),
        (True, 50.0, "Pole 40° far", "Aim nearer the"),
        (True, 87.0, "Pole 3° near", "Aim farther from"),
        (False, 87.0, "Pole 3° OK", "Aim 2-12° from"),
        (False, 89.5, "Pole 0° near", "Aim farther from"),
    ],
)
def test_polar_align_shows_the_pole_distance_of_the_aim(
    display, camera_image, catalogs, mount_control, dec, readout, advice
):
    """Point 1 shows the distance of the live solve from the pole, and
    what to do when it is not in the band of the mode."""
    rig = _PolarRig(display, camera_image, catalogs, mount_control=mount_control)
    try:
        module = rig.module
        ra = (rig.lst_deg - 60.0) % 360.0
        rig.show(ra, dec=dec, fresh=False)
        module.key_square()  # intro -> aim
        assert module._mount_mode() == mount_control
        texts = _drawn_texts(module)
        rig.show(ra, dec=dec, fresh=False)
        assert not any(text.startswith("Pole") for text in texts)
        texts.clear()
        rig.show(ra, dec=dec)
        assert readout in texts and advice in texts
    finally:
        rig.close()


@pytest.mark.integration
def test_polar_align_pole_distance_in_the_south(polar_rig, monkeypatch):
    monkeypatch.setattr(polar_rig.location, "lat", -34.0)
    module = polar_rig.module
    polar_rig.show(100.0, dec=-82.0, fresh=False)
    module.key_square()
    assert module._pole_distance() is None
    polar_rig.show(100.0, dec=-82.0)
    assert module._pole_distance() == pytest.approx(8.0)


@pytest.mark.integration
def test_polar_align_goto_start(polar_rig, monkeypatch):
    """Key 5 on point 1 sends the mount to the start: 8° from the pole,
    far from the meridian. During the goto the wizard does not capture.
    From the start, the first turn is a full step toward the meridian."""
    module = polar_rig.module
    module.message = Mock()
    ra = (polar_rig.lst_deg - 20.0) % 360.0
    polar_rig.show(ra, fresh=False)
    module.key_square()  # intro -> aim
    texts = _drawn_texts(module)
    polar_rig.show(ra, fresh=False)
    assert "5 GOTO START" in texts

    module.key_number(5)
    goto = polar_rig.sent()
    assert goto["type"] == "goto_target" and "epoch" not in goto
    assert goto["dec"] == pytest.approx(82.0)
    assert wrap180(polar_rig.lst_deg - goto["ra"]) == pytest.approx(75.0, abs=0.01)
    module.message.assert_called_with("GoTo start", 2)

    texts.clear()
    polar_rig.show(ra, phase="MOUNT_TARGET_ACQUISITION_MOVE", fresh=False)
    assert "The mount moves." in texts
    module.key_square()
    module.message.assert_called_with("Wait: mount moves", 2)
    assert module.state == PAState.AIM
    assert polar_rig.mount_queue.empty()

    ra = goto["ra"]
    polar_rig.show(ra, dec=goto["dec"], fresh=False)
    module.key_square()
    polar_rig.show(ra, dec=goto["dec"])
    assert len(module.solves) == 1
    first = polar_rig.sent()
    assert first["angle_deg"] == pytest.approx(30.0, abs=0.01)


@pytest.mark.integration
def test_polar_align_goto_start_only_in_mount_mode(platform_rig):
    module = platform_rig.module
    ra = (platform_rig.lst_deg - 20.0) % 360.0
    platform_rig.show(ra, fresh=False)
    module.key_square()
    texts = _drawn_texts(module)
    platform_rig.show(ra, fresh=False)
    assert "5 GOTO START" not in texts
    module.key_number(5)
    assert platform_rig.mount_queue.empty()


@pytest.mark.integration
def test_polar_align_refusals_say_what_to_do(polar_rig):
    """Each refusal names the action, not only the fault."""
    module = polar_rig.module
    module.message = Mock()
    ra = (polar_rig.lst_deg - 75.0) % 360.0
    polar_rig.show(ra, fresh=False)
    module.key_square()  # intro -> aim, mount mode
    module.mm_stats(None, None)
    module.message.assert_called_with("Capture 2 points first", 2)
    module.mm_redo_point(None, None)
    module.message.assert_called_with("Capture a point first", 2)
    polar_rig.show(ra, phase="MOUNT_UNKNOWN", fresh=False)
    module.key_square()
    module.message.assert_called_with("Connect the mount", 2)
    module.key_number(5)
    module.message.assert_called_with("Connect the mount", 2)
    # Without the location the plan waits for GPS.
    UIModule.snapshot = StateSnapshot(
        {
            "mount_status": MountStatus(
                "MOUNT_TRACKING", "", None, 1.0, "Sim", time.monotonic(), ra_deg=ra
            ),
            "solution": _CameraSolve(ra, 30.0, 10.0, time.monotonic() + 0.1),
        }
    )
    module.key_square()
    module.message.assert_called_with("Wait for GPS lock", 2)


@pytest.mark.integration
def test_polar_align_hint_line_fits_two_keys(polar_rig, monkeypatch):
    """Point 3 after a stop: key 5 and key 0 share the second hint line,
    with the short text for key 0."""
    module = polar_rig.module
    monkeypatch.setattr(polar_align, "MOUNT_SETTLE_SECS", 0.0)
    ra = _start_mount_mode(polar_rig)
    first = polar_rig.sent()
    ra -= 30.0
    polar_rig.show(ra, rotation=ROTATION_DONE, rotation_id=first["id"], fresh=False)
    polar_rig.show(ra, rotation=ROTATION_DONE, rotation_id=first["id"])
    assert len(module.solves) == 2
    second = polar_rig.sent()
    ra -= 15.0
    polar_rig.show(ra, rotation=ROTATION_STOPPED, rotation_id=second["id"], fresh=False)
    texts = _drawn_texts(module)
    polar_rig.show(ra, fresh=False)
    assert "5 TURN  0 SOLVE" in texts
