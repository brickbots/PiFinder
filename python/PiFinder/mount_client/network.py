"""Advanced > Mount Network: the mount INDI server on the network.

The mount indiserver (port 7625, nixos/indi.nix) is local only: PiFinder
mount control is its only client. With this option on, PiFinder creates
MOUNT_NETWORK_FILE, and the firewall opens port 7625, so an advanced INDI
client such as KStars/Ekos can use the mount directly. A path unit reloads
the firewall when the file appears or goes. The file persists, so the
firewall holds the choice at boot too.
"""

import logging
from pathlib import Path

logger = logging.getLogger("MountNetwork")

MOUNT_NETWORK_FILE = Path("/var/lib/pifinder/indi/mount-network")


def set_mount_network(enabled: bool, marker: Path = MOUNT_NETWORK_FILE) -> bool:
    """Create or remove the marker. Return True if this changed it. Does
    nothing where the directory does not exist (not the NixOS image)."""
    if not marker.parent.is_dir():
        return False
    if enabled == marker.exists():
        return False
    try:
        if enabled:
            marker.touch()
        else:
            marker.unlink()
    except OSError as e:
        logger.warning("Cannot update %s: %s", marker, e)
        return False
    logger.info("Mount INDI server on the network: %s", enabled)
    return True
