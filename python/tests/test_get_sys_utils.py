"""utils.get_sys_utils() picks the real or the fake sys_utils module.

PIFINDER_USE_FAKE_SYS_UTILS forces the fake module, also on a machine
where the real one imports.
"""

import importlib
from types import SimpleNamespace

import pytest

from PiFinder import utils

REAL = SimpleNamespace(name="real")


@pytest.fixture
def real_imports(monkeypatch):
    """PiFinder.sys_utils imports; the cached choice is cleared."""
    import_module = importlib.import_module

    def fake_import(name):
        if name == "PiFinder.sys_utils":
            return REAL
        return import_module(name)

    monkeypatch.setattr(utils.importlib, "import_module", fake_import)
    monkeypatch.setattr(utils, "_sys_utils_module", None)
    monkeypatch.delenv(utils.FAKE_SYS_UTILS_ENV, raising=False)


@pytest.mark.unit
def test_real_module_without_the_env(real_imports):
    assert utils.get_sys_utils() is REAL


@pytest.mark.unit
@pytest.mark.parametrize("value", ["1", "true", "YES"])
def test_env_forces_the_fake_module(real_imports, monkeypatch, value):
    monkeypatch.setenv(utils.FAKE_SYS_UTILS_ENV, value)
    module = utils.get_sys_utils()
    assert module.__name__ == "PiFinder.sys_utils_fake"


@pytest.mark.unit
@pytest.mark.parametrize("value", ["", "0", "no"])
def test_other_env_values_keep_the_real_module(real_imports, monkeypatch, value):
    monkeypatch.setenv(utils.FAKE_SYS_UTILS_ENV, value)
    assert utils.get_sys_utils() is REAL
