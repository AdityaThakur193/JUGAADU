"""Score every moment of a clip: is it sharp, steady, well lit, and is there anything in it?

It measures pixels, not meaning: it can tell a smooth shot from a blurry swing at the ceiling,
but not a good smile from a dull one."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import numpy.typing as npt

from vrec import config
from vrec.tools import require_tool

FloatArray = npt.NDArray[np.float64]


@dataclass
class ClipScan:
    motion: FloatArray  # mean frame difference per frame, 0-1 (frame 0 = 0)
    quality: FloatArray  # 0 (unusable) to 1 (clean) per frame
    looks: list[list[int]]  # a tiny colour picture every LOOK_EVERY_S seconds


def _falloff(x: FloatArray, good: float, bad: float) -> FloatArray:
    """1 up to `good`, 0 from `bad`, straight in between (works in either direction)."""
    return np.clip((x - bad) / (good - bad), 0.0, 1.0)


def _smooth(x: FloatArray, n: int) -> FloatArray:
    if x.size < 3 or n < 2:
        return x
    n = min(n, x.size)
    pad = np.pad(x, (n // 2, n - 1 - n // 2), mode="edge")
    return np.convolve(pad, np.ones(n) / n, mode="valid")


def quality_from(light: FloatArray, dark: FloatArray, blown: FloatArray, sharp: FloatArray,
                 detail: FloatArray, shift: FloatArray, fps: float) -> FloatArray:
    """Combine the per-frame measurements. `shift` is (n, 2) camera movement per frame, as a
    share of the frame size. The worst property decides: a sharp shot of nothing is no good,
    and neither is a well-lit blur."""
    win = max(1, round(config.MOMENT_SMOOTH_S * fps))
    path = np.stack([_smooth(shift[:, k], win) for k in (0, 1)], axis=1)
    speed = np.hypot(path[:, 0], path[:, 1]) * fps  # frame widths per second
    wobble = np.hypot(*(shift - path).T) * fps
    parts = [
        _falloff(_smooth(speed, win), *config.MOMENT_SPEED),
        _falloff(_smooth(wobble, win), *config.MOMENT_WOBBLE),
        _falloff(sharp, *config.MOMENT_SHARP),
        # blurry compared with the clip's own sharp frames
        _falloff(sharp / max(float(np.percentile(sharp, 90)), 1e-6), *config.MOMENT_SHARP_REL),
        _falloff(light, *config.MOMENT_LIGHT),
        _falloff(dark, *config.MOMENT_DARK),
        _falloff(blown, *config.MOMENT_BLOWN),
        _falloff(detail, *config.MOMENT_DETAIL),
    ]
    stack = np.stack(parts)
    return np.asarray(_smooth(0.7 * stack.min(axis=0) + 0.3 * stack.mean(axis=0), win))


def scan_clip(path: Path, width: int, height: int, fps: float, frame_count: int = 0
              ) -> ClipScan:
    """One decoding pass over the clip, on the graphics card when that works (about 3x
    faster on 4K / HEVC phone clips), else on the processor."""
    for hw in (["-hwaccel", "cuda"], []):
        scan = _scan(path, width, height, fps, hw)
        if scan.looks and scan.motion.size >= 0.9 * frame_count:
            break
    return scan


def _scan(path: Path, width: int, height: int, fps: float, hw: list[str]) -> ClipScan:
    import cv2

    scale = config.MOMENT_FRAME_SIZE / max(width, height)
    w, h = (max(16, round(v * scale / 2) * 2) for v in (width, height))
    cmd = [require_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-threads",
           str(config.MOMENT_THREADS), *hw, "-i", str(path), "-an", "-vf",
           f"scale={w}:{h}:flags=area,format=bgr24", "-f", "rawvideo", "-"]
    small = (max(16, w // 4 * 2), max(16, h // 4 * 2))
    hann = cv2.createHanningWindow(small, cv2.CV_32F)
    look_every = max(1, round(config.LOOK_EVERY_S * fps))
    rows: list[tuple[float, ...]] = []
    looks: list[list[int]] = []
    prev: npt.NDArray[np.float32] | None = None
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          bufsize=w * h * 3 * 4) as proc:
        assert proc.stdout is not None
        while len(buf := proc.stdout.read(w * h * 3)) == w * h * 3:
            img = np.frombuffer(buf, dtype=np.uint8).reshape(h, w, 3)
            if len(rows) % look_every == 0:
                tiny = cv2.resize(img, (config.LOOK_GRID, config.LOOK_GRID),
                                  interpolation=cv2.INTER_AREA)
                lab = cv2.cvtColor(tiny, cv2.COLOR_BGR2LAB)
                looks.append([int(v) for v in lab.ravel()])
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            edges = np.abs(cv2.Laplacian(gray, cv2.CV_32F))
            spread = float(gray.std())
            # share of the picture that has any texture at all
            cells = cv2.resize(edges, (12, 12), interpolation=cv2.INTER_AREA)
            cur = np.asarray(cv2.resize(gray, small, interpolation=cv2.INTER_AREA),
                             dtype=np.float32)
            dx = dy = diff = 0.0
            if prev is not None:
                (dx, dy), _ = cv2.phaseCorrelate(prev, cur, hann)
                diff = float(np.abs(cur - prev).mean()) / 255.0
            prev = cur
            rows.append((diff, float(gray.mean()), float((gray < 18).mean()),
                         float((gray > 250).mean()), float(edges.mean()) / (spread + 6.0),
                         float((cells > config.MOMENT_TEXTURE).mean()),
                         dx / small[0], dy / small[1]))
    if not rows:
        return ClipScan(np.zeros(1), np.zeros(1), [])
    m = np.asarray(rows, dtype=np.float64)
    quality = quality_from(m[:, 1], m[:, 2], m[:, 3], m[:, 4], m[:, 5], m[:, 6:8], fps)
    return ClipScan(m[:, 0], quality, looks)


def look_distance(a: list[int], b: list[int]) -> float:
    """How different two tiny pictures are (0 = same scene and light; 20+ = another scene).
    The layout counts more than overall brightness."""
    x, y = (np.asarray(v, dtype=np.float64).reshape(-1, 3) for v in (a, b))
    shift = (x - y).mean(axis=0) * 0.5
    return float(np.sqrt(((x - y - shift) ** 2).sum(axis=1)).mean())


def appeal(look: list[int]) -> float:
    """0-1: how colourful a moment is (a sunset or a fire against a grey road)."""
    lab = np.asarray(look, dtype=np.float64).reshape(-1, 3)
    return float(np.clip(np.hypot(lab[:, 1] - 128, lab[:, 2] - 128).mean() / 40.0, 0.0, 1.0))
