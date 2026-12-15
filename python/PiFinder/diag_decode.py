"""
Reads the diagnostics QR codes from photos or a video, and prints the report
(ADR 0056). For the PiFinder team, not for the device: it needs zxing-cpp
from the dev dependencies, and ffmpeg for a video.

    cd python
    uv run python -m PiFinder.diag_decode photo1.jpg photo2.jpg
    uv run python -m PiFinder.diag_decode video.mp4 > report.txt

The photos can be in any order, and a page can be in more than one photo.
"""

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Iterable, List

import zxingcpp
from PIL import Image, ImageOps

from PiFinder import diag_qr

VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}
# Frames for each second of a video. A page is on the screen for some seconds.
VIDEO_FPS = 4


def read_image(image: Image.Image) -> List[str]:
    """The texts of the QR codes in an image."""
    # The screen is red on black: the red channel has the full contrast.
    gray = image.convert("RGB").getchannel("R")
    found = [r.text for r in zxingcpp.read_barcodes(gray) if r.valid]
    if not found:
        # A photo with a dark code on a light screen can also be inverted.
        found = [
            r.text for r in zxingcpp.read_barcodes(ImageOps.invert(gray)) if r.valid
        ]
    return found


def video_frames(video: Path, folder: Path) -> List[Path]:
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-i", str(video)]
        + ["-vf", f"fps={VIDEO_FPS}", str(folder / "frame%05d.png")],
        check=True,
    )
    return sorted(folder.glob("frame*.png"))


def read_files(paths: Iterable[Path]) -> List[str]:
    texts: List[str] = []
    for path in paths:
        if path.suffix.lower() in VIDEO_SUFFIXES:
            with tempfile.TemporaryDirectory() as folder:
                for frame in video_frames(path, Path(folder)):
                    with Image.open(frame) as image:
                        texts += read_image(image)
        else:
            with Image.open(path) as image:
                found = read_image(ImageOps.exif_transpose(image))
            if not found:
                print(f"{path}: no QR code found", file=sys.stderr)
            texts += found
    return texts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("files", nargs="+", type=Path, help="photos or videos")
    args = parser.parse_args()
    try:
        print(diag_qr.join_pages(read_files(args.files)))
    except ValueError as e:
        sys.exit(f"Cannot make the report: {e}")


if __name__ == "__main__":
    main()
