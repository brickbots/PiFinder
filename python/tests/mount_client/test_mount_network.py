"""Advanced > Mount Network (PiFinder.mount_client.network)."""

from types import SimpleNamespace

import pytest

from PiFinder.mount_client import network as mount_network
from PiFinder.ui import callbacks

pytestmark = pytest.mark.unit


def test_the_marker_follows_the_option(tmp_path):
    marker = tmp_path / "mount-network"
    assert mount_network.set_mount_network(True, marker) is True
    assert marker.exists()
    assert mount_network.set_mount_network(True, marker) is False
    assert mount_network.set_mount_network(False, marker) is True
    assert not marker.exists()
    assert mount_network.set_mount_network(False, marker) is False


def test_nothing_changes_without_the_directory(tmp_path):
    marker = tmp_path / "missing" / "mount-network"
    assert mount_network.set_mount_network(True, marker) is False
    assert not marker.exists()


def test_the_menu_applies_the_stored_option(monkeypatch):
    seen = []
    monkeypatch.setattr(
        mount_network, "set_mount_network", lambda enabled: seen.append(enabled)
    )
    config = SimpleNamespace(get_option=lambda key: key == "mount_network")
    callbacks.mount_network_changed(SimpleNamespace(config_object=config))
    assert seen == [True]
