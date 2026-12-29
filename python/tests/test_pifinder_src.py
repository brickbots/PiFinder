"""The device source tree has every root path that the app reads.

nixos/pkgs/pifinder-src.nix copies only the root paths in its runtimeFiles
list to the device. This test finds the root paths that the app code reads
below utils.pifinder_dir and makes sure that the list has each of them.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
NIX_FILE = ROOT / "nixos" / "pkgs" / "pifinder-src.nix"
APP_DIR = ROOT / "python" / "PiFinder"

# Root paths that pifinder-src.nix links to their own derivations.
LINKED = {"astro_data", "catalog_arrays", "fonts"}
# Root paths that only development tools read. The device does not have them.
DEV_ONLY = {"bin", "scripts", "test_ubx"}

# The forms that the app code uses to make a path below the repository root.
ROOT_PATH_PATTERNS = [
    re.compile(r'pifinder_dir\s*/\s*"([^"/]+)'),
    re.compile(r'Path\(\s*utils\.pifinder_dir,\s*"([^"/]+)'),
    re.compile(r"\{utils\.pifinder_dir\}/([\w.-]+)"),
]
# Some modules make root_dir from their own file path, then join it.
ROOT_DIR_FROM_FILE = re.compile(
    r"root_dir = os\.path\.realpath\(\s*os\.path\.join\(\s*os\.path\.dirname\(__file__\)"
)
ROOT_DIR_JOIN = re.compile(r'os\.path\.join\(\s*root_dir,\s*"([^"/]+)"')


def runtime_roots() -> set[str]:
    text = NIX_FILE.read_text()
    block = text.split("runtimeFiles = lib.fileset.unions [", 1)[1].split("];", 1)[0]
    return {path.split("/")[0] for path in re.findall(r"\.\./\.\./([\w./-]+)", block)}


def app_roots() -> set[str]:
    roots = set()
    for source in APP_DIR.rglob("*.py"):
        text = source.read_text()
        for pattern in ROOT_PATH_PATTERNS:
            roots.update(pattern.findall(text))
        if ROOT_DIR_FROM_FILE.search(text):
            roots.update(ROOT_DIR_JOIN.findall(text))
    return roots


@pytest.mark.unit
def test_runtime_list_is_found():
    assert {"python", "default_config.json", "markers"} <= runtime_roots()


@pytest.mark.unit
def test_app_root_paths_are_found():
    expected = {"default_config.json", "images", "markers", "test_images"}
    assert expected <= app_roots()


@pytest.mark.unit
def test_device_source_has_every_root_path_the_app_reads():
    missing = app_roots() - runtime_roots() - LINKED - DEV_ONLY
    assert not missing, f"add {sorted(missing)} to runtimeFiles in {NIX_FILE}"
