"""Find transitions that have no single jump: dissolves, fades, wipes, slides, zooms, blurs.

The idea: across a transition the picture before and the picture after have nothing in common,
while on each side of it the shot still matches itself. Three signals say how much of a picture
is still there a moment later: points that can be followed from frame to frame, outlines, and
colours. Judging each side by its own steadiness keeps hand-held and driving shots, which
change quickly all the time, from looking like a string of transitions."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from pathlib import Path

import numpy as np
import numpy.typing as npt

from vrec import config
from vrec.analyze.shots import Gray, crop_filter, match_outlines, outlines
from vrec.models import PictureArea
from vrec.tools import require_tool

FloatArray = npt.NDArray[np.float64]
PATCH = 13


def _patch(img: Gray, x: float, y: float) -> npt.NDArray[np.float32]:
    """A small square around a point, with its own brightness and contrast taken out."""
    import cv2

    p = np.asarray(cv2.getRectSubPix(img, (PATCH, PATCH), (x, y)), dtype=np.float32)
    return np.asarray((p - p.mean()) / (p.std() + 2.0), dtype=np.float32)


def points_left(frames: Sequence[Gray], spans: Sequence[int], step: int) -> list[float]:
    """Share of the first frame's points that can still be followed (and still look the same)
    after each span. Points that leave the picture don't count; NaN = nothing to follow."""
    import cv2

    nan = float("nan")
    pts = cv2.goodFeaturesToTrack(frames[0], 70, 0.02, 8)
    if pts is None or len(pts) < 8:
        return [nan] * len(spans)
    h, w = frames[0].shape
    first = [_patch(frames[0], float(x), float(y)) for x, y in pts.reshape(-1, 2)]
    alive, left = np.arange(len(pts)), 0
    out = {s: nan for s in spans}
    at = 0  # the last frame the points were seen in
    to = 0
    while to < len(frames) - 1:
        to = min(to + step, len(frames) - 1)
        if len(alive):
            moved, status, _ = cv2.calcOpticalFlowPyrLK(
                frames[at], frames[to], pts, None, winSize=(PATCH, PATCH), maxLevel=2,
                criteria=(3, 10, 0.03))
            xy = moved.reshape(-1, 2)
            found = status.ravel() == 1
            if found.any():  # a flash frame leaves "found" points that look like nothing
                found &= np.array([float((_patch(frames[to], float(x), float(y))
                                          * _patch(frames[at], float(p), float(q))).mean())
                                   > 0.3 for (x, y), (p, q) in
                                   zip(xy, pts.reshape(-1, 2), strict=True)])
            if found.mean() < 0.2 and to - at < config.SOFT_FLASH_FRAMES * step and \
                    to < len(frames) - 1:
                continue  # nearly all lost at once: a flash? try the next frame instead
            gone = ((xy < 3) | (xy > np.array([w - 4, h - 4]))).any(axis=1)
            left += int((found & gone).sum())
            pts, alive = moved[found & ~gone], alive[found & ~gone]
        at = to
        for s in spans:
            if s - step < to <= s:
                same = sum(float((_patch(frames[to], float(x), float(y)) * first[i]).mean())
                           > config.SOFT_POINT_MATCH
                           for (x, y), i in zip(pts.reshape(-1, 2), alive, strict=True))
                total = len(first) - left
                out[s] = same / total if total >= 8 else nan
    return [out[s] for s in spans]


def _colours(img: npt.NDArray[np.uint8]) -> npt.NDArray[np.float32]:
    import cv2

    lab = cv2.cvtColor(cv2.resize(img, (64, 64), interpolation=cv2.INTER_AREA),
                       cv2.COLOR_BGR2LAB)
    hist = cv2.GaussianBlur(cv2.calcHist([lab], [1, 2], None, [24, 24], [64, 192, 64, 192]),
                            (0, 0), 1.2)
    return np.asarray(np.sqrt(hist / max(float(hist.sum()), 1e-6)).ravel(), dtype=np.float32)


def measure(video: Path, width: int, height: int, fps: float, frames: int,
            hard: Sequence[int], area: PictureArea | None = None
            ) -> tuple[list[int], list[tuple[FloatArray, FloatArray, FloatArray]]]:
    """(spans, per span: points / outlines / colours still there after that many frames), for
    every frame. One pass; only as many frames as the longest span are kept. Spans that cross
    a hard cut stay NaN."""
    import cv2

    pw, ph = (area.width, area.height) if area else (width, height)
    k = config.SOFT_FRAME_SIZE / max(pw, ph)
    w, h = max(32, round(pw * k)), max(32, round(ph * k))
    small = (max(16, round(w * 0.48)), max(16, round(h * 0.48)))
    step = max(1, round(fps / 30))
    stride = step * (2 if frames <= config.SOFT_LONG_FRAMES else 5)
    spans = [max(2, round(s * fps)) for s in config.SOFT_SPANS_S]
    result = [(np.full(frames, np.nan), np.full(frames, np.nan), np.full(frames, np.nan))
              for _ in spans]
    cuts = sorted(hard)
    clahe = cv2.createCLAHE(3.0, (4, 4))
    buf: list[tuple[Gray, npt.NDArray[np.float32], npt.NDArray[np.float32]]] = []
    start = 0  # frame number of buf[0]

    def judge() -> None:
        if start % stride or not buf:
            return
        limit = next((c for c in cuts if c > start), frames) - start
        usable = [s for s in spans if s < min(limit, len(buf))]
        if not usable:
            return
        points = points_left([b[0] for b in buf[:usable[-1] + 1]], usable, step)
        for n, (s, p) in enumerate(zip(usable, points, strict=True)):
            values = (p, match_outlines(buf[0][1], buf[s][1]),
                      float((buf[0][2] * buf[s][2]).sum()))
            for curve, value in zip(result[n], values, strict=True):
                curve[start:start + stride] = value

    cmd = [require_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-i", str(video),
           "-vf", f"{crop_filter(area)}scale={w}:{h}:flags=area,format=bgr24",
           "-f", "rawvideo", "-"]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        assert proc.stdout is not None
        while len(raw := proc.stdout.read(w * h * 3)) == w * h * 3:
            img = np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 3)
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            buf.append((np.asarray(clahe.apply(gray), dtype=np.uint8),
                        outlines(np.asarray(cv2.resize(gray, small,
                                                       interpolation=cv2.INTER_AREA),
                                            dtype=np.uint8)),
                        _colours(img)))
            if len(buf) > spans[-1]:
                judge()
                buf.pop(0)
                start += 1
    while buf:
        judge()
        buf.pop(0)
        start += 1
    return spans, result


def _drop(curve: FloatArray, n: int, span: int, a: int, b: int) -> float:
    """How much less matches across the span starting at n than on the less
    steady of its two sides, both measured over the same span inside the shot [a, b)."""
    sides = []
    if n - span >= a:
        sides.append(curve[max(a, n - span - 2):n - span + 1])
    if n + 2 * span < b:
        sides.append(curve[n + span:n + span + 3])
    best = [float(np.nanmax(s)) for s in sides if s.size and not np.isnan(s).all()]
    return min(best) - float(curve[n]) if best else float("nan")


def find_soft_cuts(video: Path, width: int, height: int, fps: float, frames: int,
                   hard: Sequence[int], area: PictureArea | None = None) -> list[int]:
    """Middle frames of the soft transitions inside the shots between `hard` cuts."""
    spans, curves = measure(video, width, height, fps, frames, hard, area)
    found: list[tuple[float, int]] = []
    edges = [0, *sorted(hard), frames]
    for a, b in zip(edges, edges[1:], strict=False):
        for span, (points, shape, colour) in zip(spans, curves, strict=True):
            for n in range(a, b - span if b - a >= span + 6 else a):
                if not (points[n] < config.SOFT_POINTS_CHANCE
                        and shape[n] < config.SAME_SCENE):
                    continue
                if points[n] >= config.SOFT_POINTS_LEFT and \
                        not _drop(points, n, span, a, b) >= config.SOFT_CLEAR_DROP:
                    continue
                parts = [d for c in (points, shape) if not np.isnan(d := _drop(c, n, span, a, b))]
                if not parts:
                    continue
                tint = _drop(colour, n, span, a, b)
                score = sum(parts) / len(parts) + (0.0 if np.isnan(tint) else tint)
                if score > config.SOFT_DROP:
                    found.append((score, n + span // 2))
    apart = config.SOFT_CUT_MERGE_S * fps
    cuts: list[int] = []
    for _, mid in sorted(found, reverse=True):
        if all(abs(mid - c) >= apart for c in [*cuts, *hard]):
            cuts.append(mid)
    return sorted(cuts)
