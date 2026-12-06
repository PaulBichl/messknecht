"""Webcam photos of the instrument under test, taken at the lab tests' check points.

Lab runs with ``--camera [INDEX]`` photograph the bench at every
``camera_check("...")`` (see ``tests/lab_results.py``); Claude Code reviews the
photos afterwards (``hatch run lab-review``).

Aim the camera before a lab run - this saves a test photo::

    hatch run lab-camera [--camera INDEX] [--out photo.jpg]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import cv2

#: Photos are scaled down to this width (enough to read an instrument display).
MAX_WIDTH = 1280
JPEG_QUALITY = 85
#: Frames read after opening, so auto exposure and white balance settle.
WARM_UP_FRAMES = 15
#: Frames dropped before a photo: the driver buffers a few old frames.
STALE_FRAMES = 5


class Webcam:
    """One camera, opened on the first photo and kept open for the session."""

    def __init__(self, index: int = 0) -> None:
        self.index = index
        self._capture: cv2.VideoCapture | None = None

    def _open(self) -> cv2.VideoCapture:
        if self._capture is None:
            capture = cv2.VideoCapture(self.index)
            if not capture.isOpened():
                msg = f"Cannot open webcam {self.index} (try another --camera index)"
                raise RuntimeError(msg)
            for _ in range(WARM_UP_FRAMES):
                capture.read()
            self._capture = capture
        return self._capture

    def photo(self, path: Path) -> Path:
        """Take a photo now and save it as JPEG to ``path``."""
        capture = self._open()
        for _ in range(STALE_FRAMES):
            capture.grab()
        ok, frame = capture.read()
        if not ok:
            msg = f"Webcam {self.index} returned no image"
            raise RuntimeError(msg)
        height, width = frame.shape[:2]
        if width > MAX_WIDTH:
            frame = cv2.resize(frame, (MAX_WIDTH, round(height * MAX_WIDTH / width)), interpolation=cv2.INTER_AREA)
        path.parent.mkdir(parents=True, exist_ok=True)
        if not cv2.imwrite(str(path), frame, [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY]):
            msg = f"Could not write {path}"
            raise RuntimeError(msg)
        return path

    def close(self) -> None:
        if self._capture is not None:
            self._capture.release()
            self._capture = None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Take a test photo to aim the lab webcam.")
    parser.add_argument("--camera", type=int, default=0, help="camera index (default 0, the built-in camera)")
    parser.add_argument("--out", type=Path, default=Path("lab-camera.jpg"), help="photo file (default lab-camera.jpg)")
    args = parser.parse_args(argv)
    camera = Webcam(args.camera)
    try:
        path = camera.photo(args.out)
    except RuntimeError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    finally:
        camera.close()
    print(f"Photo saved to {path.resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
