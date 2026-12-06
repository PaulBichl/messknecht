"""Webcam photo of the instrument under test, for the lab sign-off (``.claude/skills/lab-signoff``)::

    hatch run lab-camera --out .lab-photos/scope/label.jpg [--camera INDEX]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import cv2

#: Photos are scaled down to this width (enough to read an instrument display).
MAX_WIDTH = 1280
#: Frames read first, so auto exposure and white balance settle.
WARM_UP_FRAMES = 15


def take_photo(path: Path, camera: int = 0) -> Path:
    """Take a photo with webcam ``camera`` and save it as JPEG to ``path``."""
    capture = cv2.VideoCapture(camera)
    try:
        if not capture.isOpened():
            msg = f"Cannot open webcam {camera} (try another --camera index)"
            raise RuntimeError(msg)
        for _ in range(WARM_UP_FRAMES):
            capture.read()
        ok, frame = capture.read()
    finally:
        capture.release()
    if not ok:
        msg = f"Webcam {camera} returned no image"
        raise RuntimeError(msg)
    height, width = frame.shape[:2]
    if width > MAX_WIDTH:
        frame = cv2.resize(frame, (MAX_WIDTH, round(height * MAX_WIDTH / width)), interpolation=cv2.INTER_AREA)
    path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(path), frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Take a webcam photo of the instrument under test.")
    parser.add_argument("--camera", type=int, default=0, help="camera index (default 0, the built-in camera)")
    parser.add_argument("--out", type=Path, default=Path(".lab-photos/photo.jpg"), help="photo file")
    args = parser.parse_args(argv)
    try:
        path = take_photo(args.out, args.camera)
    except RuntimeError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"Photo saved to {path.resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
