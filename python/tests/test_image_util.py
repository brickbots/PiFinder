import numpy as np
import pytest
from PIL import Image

from PiFinder.image_util import stretch_above_noise, subtract_background


def _frame(sky, star_peak, seed=0):
    """128x128 float frame: Poisson sky, plus one star when star_peak > 0."""
    rng = np.random.default_rng(seed)
    frame = rng.poisson(sky, (128, 128)).astype(np.float32)
    if star_peak:
        frame[60:62, 70:72] += star_peak
    return Image.fromarray(frame)


def _stretched(sky, star_peak, seed=0):
    image = subtract_background(_frame(sky, star_peak, seed), percent=0.5)
    return np.asarray(stretch_above_noise(image))


@pytest.mark.unit
@pytest.mark.parametrize("sky", [3, 8, 30])
def test_noise_stays_dark_without_star(sky):
    out = _stretched(sky, star_peak=0)
    assert out.dtype == np.uint8
    assert np.median(out) == 0
    assert np.percentile(out, 95) < 64


@pytest.mark.unit
@pytest.mark.parametrize("sky", [3, 8, 30])
def test_background_same_with_and_without_star(sky):
    without = _stretched(sky, star_peak=0)
    with_star = _stretched(sky, star_peak=200)
    assert (
        abs(float(np.percentile(without, 95)) - float(np.percentile(with_star, 95)))
        < 48
    )


@pytest.mark.unit
def test_bright_star_reaches_full_scale():
    out = _stretched(sky=8, star_peak=200)
    assert out.max() == 255
    assert out[60, 70] > 200


@pytest.mark.unit
def test_flat_frame_gives_black():
    out = np.asarray(
        stretch_above_noise(Image.fromarray(np.full((16, 16), 5.0, np.float32)))
    )
    assert out.max() == 0
