#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
This module has some general
image processing utils
mainly related to the preview
function

"""

from PIL import Image, ImageChops
import numpy as np


def make_red(in_image, colors):
    return ImageChops.multiply(in_image.convert("RGB"), colors.red_image)


def gamma_correct_low(in_value):
    return gamma_correct(in_value, 0.9)


def gamma_correct_med(in_value):
    return gamma_correct(in_value, 0.7)


def gamma_correct_high(in_value):
    return gamma_correct(in_value, 0.5)


def gamma_correct(in_value, gamma):
    in_value = float(in_value) / 255
    out_value = pow(in_value, gamma)
    out_value = int(255 * out_value)
    return out_value


def subtract_background(image, percent=1):
    import scipy.ndimage

    image = np.asarray(image, dtype=np.float32)
    if image.ndim == 3:
        assert image.shape[2] in (1, 3), "Colour image must have 1 or 3 colour channels"
        if image.shape[2] == 3:
            # Convert to greyscale
            image = (
                image[:, :, 0] * 0.299 + image[:, :, 1] * 0.587 + image[:, :, 2] * 0.114
            )
        else:
            # Delete empty dimension
            image = image.squeeze(axis=2)
    else:
        assert image.ndim == 2, "Image must be 2D or 3D array"

    image = image - (
        scipy.ndimage.uniform_filter(image, size=25, output=image.dtype) * percent
    )
    return Image.fromarray(image)


def stretch_above_noise(image, noise_multiple=10.0, min_range=16.0):
    """
    Stretch a background-subtracted image to 8 bit for display.

    The black point is the median. The white point is the brightest pixel,
    but never less than noise_multiple times the noise above the median, and
    never less than min_range. A frame without a bright star then stays dark:
    its noise does not fill the full brightness range.
    """
    values = np.asarray(image, dtype=np.float32)
    black = float(np.median(values))
    noise = 1.4826 * float(np.median(np.abs(values - black)))
    white = max(float(values.max()), black + max(min_range, noise_multiple * noise))
    values = (values - black) * 255.0 / (white - black)
    return Image.fromarray(np.clip(values, 0, 255).astype(np.uint8))


def convert_image_to_mode(image: Image.Image, mode: str):
    if mode == "RGB":
        return Image.fromarray(np.array(image)[:, :, ::-1])
    return image
