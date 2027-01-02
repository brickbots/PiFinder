import os

# scripts/check.sh runs the tests with an empty HOME and gives its path in
# PIFINDER_TEST_HOME. Each pytest-xdist worker gets a folder of its own in
# it before PiFinder reads HOME: two workers in one PiFinder_data would
# build the catalog cache at the same time and read each other's half
# written files.
_worker = os.environ.get("PYTEST_XDIST_WORKER")
_test_home = os.environ.get("PIFINDER_TEST_HOME")
if _worker and _test_home:
    os.environ["HOME"] = os.path.join(_test_home, _worker)
    os.makedirs(os.environ["HOME"], exist_ok=True)

from PiFinder import sys_utils_fake, utils  # noqa: E402
from PiFinder.compile_translations import compile_translations  # noqa: E402

# gettext needs the .mo files, which are not in the repository.
compile_translations()

# The tests never change the operating system. get_sys_utils() returns the
# real sys_utils wherever its imports work. dbus-python is in the aarch64
# environment only, so on an aarch64 host the tests would get the module that
# runs sudo, systemctl and shutdown. The fake module makes the tests the same
# on x86 and aarch64.
utils._sys_utils_module = sys_utils_fake

# Adafruit Blinka detects the board when a module does "import board". It
# knows a Raspberry Pi and a generic x86 PC, but not a generic aarch64 host
# such as a GitHub arm runner, and the import fails there. The tests use no
# real hardware, so they always run as a generic PC. A value that is already
# set wins.
os.environ.setdefault("BLINKA_FORCECHIP", "GENERIC_X86")
os.environ.setdefault("BLINKA_FORCEBOARD", "GENERIC_LINUX_PC")


def pytest_addoption(parser):
    parser.addoption(
        "--browser",
        action="store",
        default="chrome",
        choices=["chrome", "firefox", "safari"],
        help="Browser to use for web tests (default: chrome)",
    )
    parser.addoption(
        "--local",
        action="store_true",
        default=False,
        help="Use local WebDriver instead of Selenium Grid",
    )
    parser.addoption(
        "--url",
        action="store",
        default=None,
        help="Base URL of the PiFinder web server (default: http://localhost)",
    )


def pytest_configure(config):
    url = config.getoption("--url", default=None)
    if url:
        os.environ["PIFINDER_HOMEPAGE"] = url
