"""
Find the i2c-gpio adapter in sysfs.

On NixOS the peripheral I2C bus (BNO055 IMU, BQ25895 charger) is a
bit-banged i2c-gpio adapter, and the kernel gives it a dynamic bus
number. This module finds that number from sysfs. It imports no hardware
library, so ``PiFinder.bringup`` can use it on a dev machine too.
"""

import glob
import os
from typing import Optional

I2C_SYSFS_DIR = "/sys/bus/i2c/devices"


def is_gpio_adapter(adapter_dir: str) -> bool:
    """Return True when the sysfs adapter dir belongs to an i2c-gpio bus.

    Checks the adapter name first, then the platform device's device-tree
    compatible string (the adapter dir's parent). The name format has
    varied across kernel versions, the compatible string has not.
    """
    try:
        with open(os.path.join(adapter_dir, "name")) as handle:
            if handle.read().strip().startswith("i2c-gpio"):
                return True
    except OSError:
        pass
    compatible = os.path.join(adapter_dir, "..", "of_node", "compatible")
    try:
        with open(compatible, "rb") as handle:
            return b"i2c-gpio" in handle.read()
    except OSError:
        return False


def find_gpio_bus(sysfs_dir: str = I2C_SYSFS_DIR) -> Optional[int]:
    """The bus number of the first i2c-gpio adapter, or None."""
    for name_path in sorted(glob.glob(os.path.join(sysfs_dir, "i2c-*", "name"))):
        adapter_dir = os.path.dirname(name_path)
        if is_gpio_adapter(adapter_dir):
            try:
                return int(adapter_dir.rsplit("/i2c-", 1)[1])
            except ValueError:
                continue
    return None
