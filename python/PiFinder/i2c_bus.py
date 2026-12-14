#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
I2C bus selection for PiFinder peripherals (BNO055 IMU, BQ25895 charger).

The BCM2835/BCM2711 hardware I2C block (Pi 4 and earlier) has a
well-documented silicon bug: when a slave stretches the clock — which the
BNO055 does on almost every transaction — the controller can emit a
too-short SCL pulse and corrupt the transfer. Boards affected by that bug
provision a software (bit-banged) i2c-gpio bus on the same SDA/SCL pins
via a device-tree overlay; i2c-gpio implements clock stretching per spec.

Which bus exists is a boot-configuration decision (the per-board NixOS
hardware profile). This module hands out whatever the device tree
provides: the i2c-gpio adapter when one is present, the default hardware
bus otherwise. Boards with a correct I2C controller (Pi 5 / CM5 with RP1)
simply don't provision the overlay and get the hardware bus.
"""

import logging

from PiFinder.blinka_board import force_pi_board
from PiFinder.i2c_adapters import find_gpio_bus

# Must run before Blinka's board detection (import board below).
force_pi_board()

import board  # noqa: E402
from adafruit_extended_bus import ExtendedI2C  # noqa: E402

logger = logging.getLogger("I2C")


def get_i2c():
    """Return the I2C bus object for PiFinder peripherals.

    Prefers a bit-banged i2c-gpio adapter when the device tree provides
    one; falls back to the default hardware bus (``board.I2C()``).
    """
    bus_number = find_gpio_bus()
    if bus_number is not None:
        logger.info("Using i2c-gpio bus /dev/i2c-%d", bus_number)
        return ExtendedI2C(bus_number)
    logger.info("Using default hardware I2C bus")
    return board.I2C()
