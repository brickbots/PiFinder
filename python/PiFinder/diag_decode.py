"""
Reads the diagnostics QR codes from photos or a video, and prints the report
(ADR 0065). For the PiFinder team, not for the device: it needs zxing-cpp
from the dev dependencies, and ffmpeg for a video.

    cd python
    uv run python -m PiFinder.diag_decode photo1.jpg photo2.jpg
    uv run python -m PiFinder.diag_decode video.mp4 > report.txt

The photos can be in any order, and a page can be in more than one photo.
A video of the QR video screen must show at least one full loop (10 s).
"""

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Iterable, List

import zxingcpp
from PIL import Image, ImageOps, UnidentifiedImageError

from PiFinder import diag_qr

QR_FORMAT = zxingcpp.BarcodeFormats(zxingcpp.BarcodeFormat.QRCode)
VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}
# Frames read for each second of a video: about 2 for each QR frame of the
# video screen (diag_qr.VIDEO_FPS).
VIDEO_FPS = 15
# Cap video extraction duration so a long video cannot fill /tmp with PNGs.
MAX_VIDEO_SECONDS = 60


def read_image(image: Image.Image) -> List[str]:
    """The texts of the QR codes in an image."""
    # The screen is red on black: the red channel has the full contrast.
    gray = image.convert("RGB").getchannel("R")
    for candidate in (gray, ImageOps.invert(gray)):
        # Only QR codes: the pixel grid can look like a short barcode.
        found = [
            r.text
            for r in zxingcpp.read_barcodes(candidate, formats=QR_FORMAT)
            if r.valid
        ]
        if found:
            return found
    return []


def video_frames(
    video: Path, folder: Path, max_seconds: int = MAX_VIDEO_SECONDS
) -> List[Path]:
    subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-i",
            str(video.resolve()),
            "-t",
            str(max_seconds),
            "-vf",
            f"fps={VIDEO_FPS}",
            str(folder / "frame%05d.png"),
        ],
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
        print(diag_qr.decode_frames(read_files(args.files)))
    except (
        ValueError,
        OSError,
        subprocess.CalledProcessError,
        UnidentifiedImageError,
    ) as e:
        sys.exit(f"Cannot make the report: {e}")


if __name__ == "__main__":
    main()
