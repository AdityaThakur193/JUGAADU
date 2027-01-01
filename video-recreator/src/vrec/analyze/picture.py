"""Find the real picture inside a video that has bars around it (a square clip in a 9:16
frame, say). Bars never change, so leaving them in makes every cut look smaller than it is and
drags colour measurements toward black."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import numpy.typing as npt

from vrec import config
from vrec.models import PictureArea


def _bar_length(flat: npt.NDArray[np.bool_]) -> int:
    """How many entries from the start are bar."""
    return int(flat.size if flat.all() else np.argmin(flat))


def area_from_frames(frames: npt.NDArray[np.uint8]) -> tuple[int, int, int, int]:
    """(x, y, w, h) of the picture in gray frames shaped (n, height, width)."""
    n, h, w = frames.shape
    x = frames.astype(np.float64)
    # A line is bar when it is one flat colour and that colour never changes.
    def flat(lines: npt.NDArray[np.float64]) -> npt.NDArray[np.bool_]:  # (n, line, pixels)
        level = np.median(lines, axis=(0, 2))
        off = np.abs(lines - level[None, :, None]) > config.BAR_TOLERANCE
        return np.asarray(off.mean(axis=(0, 2)) <= config.BAR_MAX_NOISE)

    rows = flat(x)
    top, bottom = _bar_length(rows), _bar_length(rows[::-1])
    if top + bottom >= h:
        return 0, 0, w, h
    cols = flat(x[:, top:h - bottom].transpose(0, 2, 1))
    left, right = _bar_length(cols), _bar_length(cols[::-1])
    if left + right >= w:
        return 0, 0, w, h
    return left, top, w - left - right, h - top - bottom


def detect_picture(video: Path, width: int, height: int, frame_count: int
                   ) -> PictureArea | None:
    """The picture's rectangle in source pixels, or None when it fills the frame."""
    import cv2

    cap = cv2.VideoCapture(str(video))
    frames = []
    scale = min(1.0, config.BAR_SAMPLE_WIDTH / max(width, 1))
    size = (max(8, round(width * scale)), max(8, round(height * scale)))
    count = min(config.BAR_SAMPLES, max(1, frame_count))
    for k in range(count):
        cap.set(cv2.CAP_PROP_POS_FRAMES, (2 * k + 1) * frame_count // (2 * count))
        ok, img = cap.read()
        if ok:
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            frames.append(cv2.resize(gray, size, interpolation=cv2.INTER_AREA))
    cap.release()
    # frames inside a fade to black would look like one big bar
    lit = [f for f in frames if float(f.std()) > config.BAR_TOLERANCE]
    if len(lit) < 3:
        return None
    x, y, w, h = area_from_frames(np.asarray(lit, dtype=np.uint8))
    sx, sy = width / size[0], height / size[1]
    # one sample line inward: the edge line is half bar, half picture
    left = round((x + 1) * sx) if x else 0
    top = round((y + 1) * sy) if y else 0
    right = round((x + w - 1) * sx) if x + w < size[0] else width
    bottom = round((y + h - 1) * sy) if y + h < size[1] else height
    left, top = left + left % 2, top + top % 2
    pw, ph = (right - left) // 2 * 2, (bottom - top) // 2 * 2
    if pw * ph > config.BAR_MIN_SHARE * width * height or pw < 0.2 * width or ph < 0.2 * height:
        return None
    return PictureArea(x=left, y=top, width=pw, height=ph)
