"""The language menu callback.

The UI loads its fonts once at start. Only Chinese needs a different font,
so a switch to Chinese must restart PiFinder. Other switches must not.
"""

from types import SimpleNamespace

import pytest

# Installs the ``_()`` gettext builtin that PiFinder.ui modules rely on.
import PiFinder.i18n  # noqa: F401

from PiFinder.ui import callbacks


class _Translation:
    def install(self):
        pass


def _ui_module(language):
    return SimpleNamespace(
        config_object=SimpleNamespace(get_option=lambda _key: language),
        message=lambda *args, **kwargs: None,
    )


@pytest.fixture
def restarts(monkeypatch):
    calls = []
    monkeypatch.setattr(
        callbacks.gettext, "translation", lambda *args, **kwargs: _Translation()
    )
    monkeypatch.setattr(
        callbacks, "restart_pifinder", lambda ui_module: calls.append(ui_module)
    )
    return calls


@pytest.mark.unit
def test_switch_to_chinese_restarts(restarts):
    ui_module = _ui_module("zh")
    callbacks.switch_language(ui_module)
    assert restarts == [ui_module]


@pytest.mark.unit
@pytest.mark.parametrize("language", ["en", "de", "fr", "es"])
def test_switch_to_other_language_does_not_restart(restarts, language):
    callbacks.switch_language(_ui_module(language))
    assert restarts == []
