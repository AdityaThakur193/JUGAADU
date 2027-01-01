"""Where do the reference's burned-in captions sit, and how big are they? (v2, an ESTIMATE)

Samples frames (at caption-line midpoints when there's speech, else spread over the video),
finds text-like regions (strong edges merged horizontally into wide, short boxes), drops
pixels that never change across samples (logos, watermarks), and reports the horizontal band
where text shows up most often. It does not read the text, its font, or its animation.
"""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Literal

import numpy as np
import numpy.typing as npt

from vrec import config
from vrec.errors import VrecError
from vrec.models import CaptionLine, CaptionStyle
from vrec.timeutil import seconds_to_frames
from vrec.tools import require_tool

Gray = npt.NDArray[np.uint8]


@dataclass(frozen=True)
class TextBox:
    sample: int
    x: int
    y: int
    w: int
    h: int
    light: bool


def sample_frames(frame_count: int, fps: Fraction, lines: Sequence[CaptionLine],
                  n: int = config.TEXT_SAMPLES) -> list[int]:
    """Frame numbers to look at: caption-line midpoints, topped up with evenly spaced frames."""
    if frame_count <= 0 or n <= 0:
        return []
    picks = {min(frame_count - 1, seconds_to_frames((ln.start_s + ln.end_s) / 2, fps))
             for ln in lines}
    chosen = sorted(picks)
    if len(chosen) > n:
        chosen = [chosen[round(i * (len(chosen) - 1) / max(n - 1, 1))] for i in range(n)]
    elif len(chosen) < max(1, n // 4):
        lo, hi = int(frame_count * 0.02), max(int(frame_count * 0.98), 1)
        chosen = sorted(set(chosen) | {lo + round(i * (hi - lo - 1) / max(n - 1, 1))
                                       for i in range(n)})
    return [f for f in dict.fromkeys(chosen) if 0 <= f < frame_count]


def read_frames(video: Path, frames: Sequence[int], width: int, height: int) -> list[Gray]:
    """Grab the given frames as small grayscale images with a single ffmpeg run."""
    if not frames:
        return []
    ffmpeg = require_tool("ffmpeg")
    sw = config.TEXT_SAMPLE_WIDTH
    sh = max(2, int(round(sw * height / max(width, 1) / 2)) * 2)
    expr = "+".join(f"eq(n\\,{f})" for f in frames)
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(video),
           "-vf", f"select='{expr}',scale={sw}:{sh}:flags=area,format=gray",
           "-fps_mode", "vfr", "-f", "rawvideo", "-"]
    proc = subprocess.run(cmd, capture_output=True, check=False)
    if proc.returncode != 0:  # raising keeps a failure out of the cache, so it's retried
        raise VrecError("ffmpeg could not sample frames for the caption-style estimate: "
                        + proc.stderr.decode("utf-8", errors="replace").strip()[-300:])
    data = proc.stdout
    size = sw * sh
    return [np.frombuffer(data[i:i + size], dtype=np.uint8).reshape(sh, sw)
            for i in range(0, len(data) - size + 1, size)]


def find_text_boxes(grays: Sequence[Gray]) -> list[TextBox]:
    """Text-like boxes in each sample, ignoring pixels that are static across samples."""
    import cv2

    if not grays:
        return []
    h, w = grays[0].shape
    stack = np.stack(grays).astype(np.float32)
    if len(grays) >= 4:
        # A static overlay's strokes don't change, but its edge pixels border the moving
        # background, so grow the static mask over those edges.
        still = (stack.std(axis=0) < config.TEXT_STATIC_STD).astype(np.uint8)
        static = cv2.dilate(still, np.ones((5, 5), np.uint8)).astype(bool)
    else:
        static = np.zeros((h, w), dtype=bool)
    ellipse = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    join = cv2.getStructuringElement(cv2.MORPH_RECT, (max(3, w // 40), 1))
    min_h, max_h = config.TEXT_MIN_LINE_FRAC * h, config.TEXT_MAX_LINE_FRAC * h
    boxes: list[TextBox] = []
    for k, g in enumerate(grays):
        grad = cv2.morphologyEx(g, cv2.MORPH_GRADIENT, ellipse)
        otsu, _ = cv2.threshold(grad, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        edges = (grad >= max(60.0, otsu)) & ~static
        merged = cv2.morphologyEx(edges.astype(np.uint8) * 255, cv2.MORPH_CLOSE, join)
        count, _labels, stats, _ = cv2.connectedComponentsWithStats(merged, connectivity=8)
        for i in range(1, count):
            x, y, bw, bh, _area = (int(v) for v in stats[i])
            if not (min_h <= bh <= max_h and bw >= 0.06 * w and bw >= 1.5 * bh):
                continue
            density = float(edges[y:y + bh, x:x + bw].mean())
            if not 0.12 <= density <= 0.85:
                continue
            patch = g[y:y + bh, x:x + bw]
            t, _ = cv2.threshold(patch, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
            light = float((patch > t).mean()) < 0.5  # the minority class is the text
            boxes.append(TextBox(k, x, y, bw, bh, light))
    return boxes


def summarise(boxes: Sequence[TextBox], samples: int, frame_h: int) -> CaptionStyle | None:
    """The band where text appears most often across samples, or None if there's none."""
    if samples == 0 or not boxes:
        return None
    hits = np.zeros(frame_h, dtype=np.float64)
    for k in range(samples):
        rows = np.zeros(frame_h, dtype=bool)
        for b in boxes:
            if b.sample == k:
                rows[b.y:b.y + b.h] = True
        hits += rows
    peak = int(np.argmax(hits))
    if hits[peak] == 0:
        return None
    strong = hits >= hits[peak] / 2
    # the run of strong rows around the peak, bridging gaps up to one text line (the space
    # between the two lines of a two-line caption)
    line_px = int(np.median([b.h for b in boxes]))
    reach = 2 * line_px + 1  # line spacing in a two-line caption, or a caption that shifts
    lo = hi = peak
    while True:
        below = [r for r in range(max(0, lo - reach), lo) if strong[r]]
        above = [r for r in range(hi + 1, min(frame_h, hi + reach + 1)) if strong[r]]
        if not below and not above:
            break
        lo = min([lo, *below])
        hi = max([hi, *above])
    # a caption is a few lines tall; a taller "band" is busy texture chained together
    if hi - lo + 1 > config.TEXT_MAX_BAND_LINES * line_px:
        return None
    # a second, distant band about as busy as this one: ambiguous (captions top AND bottom?)
    far = int(config.TEXT_AMBIGUOUS_GAP * frame_h)
    outside = np.concatenate([hits[:max(0, lo - far)], hits[min(frame_h, hi + far + 1):]])
    if outside.size and float(outside.max()) >= 0.8 * hits[peak]:
        return None
    inside = [b for b in boxes if lo <= b.y + b.h / 2 <= hi]
    coverage = len({b.sample for b in inside}) / samples
    # Captions put most text-like boxes in one band; busy texture scatters them everywhere.
    band_share = len(inside) / len(boxes)
    if coverage < config.TEXT_COVERAGE_LOW or band_share < config.TEXT_MIN_BAND_SHARE:
        return None
    line_h = float(np.median([b.h for b in inside])) / frame_h
    centre = float(np.median([b.y + b.h / 2 for b in inside])) / frame_h
    per_sample = sorted({b.sample for b in inside})
    # Anchor on the line nearest the frame edge, as editors do: a two-line bottom caption
    # keeps its last line in place, so place a one-line caption where that line sits.
    if centre > 0.65:
        bottoms = [max(b.y + b.h for b in inside if b.sample == k) for k in per_sample]
        y_center = float(np.median(bottoms)) / frame_h - line_h / 2
    elif centre < 0.35:
        tops = [min(b.y for b in inside if b.sample == k) for k in per_sample]
        y_center = float(np.median(tops)) / frame_h + line_h / 2
    else:
        y_center = centre
    light = sum(b.light for b in inside) >= len(inside) / 2
    confidence = ("high" if coverage >= config.TEXT_COVERAGE_HIGH and samples >= 8
                  and band_share >= config.TEXT_HIGH_BAND_SHARE
                  else "medium" if coverage >= config.TEXT_COVERAGE_MEDIUM else "low")
    position: Literal["top", "middle", "bottom"] = (
        "top" if y_center < 0.35 else "bottom" if y_center > 0.65 else "middle")
    return CaptionStyle(position=position, y_center_frac=round(y_center, 3),
                        line_height_frac=round(line_h, 4), tone="light" if light else "dark",
                        coverage=round(coverage, 2), samples=samples,
                        confidence=confidence)  # type: ignore[arg-type]


def estimate_caption_style(video: Path, width: int, height: int, frame_count: int,
                           fps: Fraction, lines: Sequence[CaptionLine]) -> CaptionStyle | None:
    frames = sample_frames(frame_count, fps, lines)
    grays = read_frames(video, frames, width, height)
    if not grays:
        return None
    return summarise(find_text_boxes(grays), len(grays), grays[0].shape[0])
