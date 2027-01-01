"""Shot detection and per-frame motion energy (tiny grayscale frame diffs)."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from fractions import Fraction
from pathlib import Path

import numpy as np
import numpy.typing as npt

from vrec import config
from vrec.models import PictureArea, Shot
from vrec.timeutil import frames_to_seconds
from vrec.tools import require_tool

Gray = npt.NDArray[np.uint8]
Colour = npt.NDArray[np.uint8]


def crop_filter(area: PictureArea | None) -> str:
    """ffmpeg filter prefix that keeps only the picture (no bars)."""
    return f"crop={area.width}:{area.height}:{area.x}:{area.y}," if area else ""


def outlines(gray: Gray) -> npt.NDArray[np.float32]:
    """The picture's edges, with local contrast evened out so that light doesn't matter."""
    import cv2

    g = cv2.GaussianBlur(gray.astype(np.float32), (0, 0), 1.0)
    edges = cv2.magnitude(cv2.Sobel(g, cv2.CV_32F, 1, 0), cv2.Sobel(g, cv2.CV_32F, 0, 1))
    edges = edges / (cv2.GaussianBlur(edges, (0, 0), 12) + 4.0)
    return np.asarray(cv2.GaussianBlur(edges, (0, 0), 1.2), dtype=np.float32)


def match_outlines(a: npt.NDArray[np.float32], b: npt.NDArray[np.float32]) -> float:
    """How well two outline pictures match after shifting one a little: 1 = same scene, about
    0 = unrelated."""
    import cv2

    h, w = a.shape
    my, mx = max(1, round(h * config.SAME_SCENE_REACH)), max(1, round(w * config.SAME_SCENE_REACH))
    middle = a[my:h - my, mx:w - mx]
    blank = [float(np.std(x)) < 1e-3 for x in (middle, b)]
    if any(blank):  # black frames have no outlines to match
        return 1.0 if all(blank) else 0.0
    return float(np.max(cv2.matchTemplate(b, middle, cv2.TM_CCOEFF_NORMED)))


def same_scene(a: Gray, b: Gray) -> float:
    return match_outlines(outlines(a), outlines(b))


def new_colours(a: Colour, b: Colour) -> bool:
    """Has the colour itself changed (not just the brightness) over much of the picture?"""
    import cv2

    if max(float(np.max(np.std(i, axis=(0, 1)))) for i in (a, b)) < config.CARD_PLAIN:
        # two blank cards: any clear change is a new one, black to green included
        return float(np.abs(a.astype(np.int16) - b).mean()) > config.CARD_TINT
    # bring both to the same brightness first, or a lamp going on would count as new colours
    light = (a.mean(axis=2) + 4) / (b.mean(axis=2) + 4)
    level = np.clip(b * np.clip(light, 0.1, 10)[:, :, None], 0, 255).astype(np.uint8)
    x, y = (np.asarray(cv2.cvtColor(i, cv2.COLOR_BGR2LAB), dtype=np.float64)
            for i in (a, level))
    tint = np.hypot(x[:, :, 1] - y[:, :, 1], x[:, :, 2] - y[:, :, 2])
    return float((tint > config.CARD_TINT).mean()) >= config.CARD_SHARE


def _is_cut(d: npt.NDArray[np.float64], n: int, pictures: Sequence[Colour]) -> bool:
    """Is frame n (the local peak of change) the first frame of a new scene? `pictures` are
    the frames n-2 .. n+1."""
    import cv2

    frames = [np.asarray(cv2.cvtColor(p, cv2.COLOR_BGR2GRAY), dtype=np.uint8) for p in pictures]
    around = np.concatenate([d[max(1, n - 3):n], d[n + 1:n + 4]])
    moving = around[around >= config.REPEATED_FRAME]  # 30 fps footage in a 60 fps video
    around = moving if moving.size else around
    ratio = float(d[n]) / max(float(np.median(around)), 1e-4)
    limit = next((same for least, same in (
        (config.JUMP_RATIO_CLEAN, config.SAME_SCENE_CLEAN),
        (config.JUMP_RATIO, config.SAME_SCENE),
        (config.JUMP_RATIO_BUSY, config.SAME_SCENE_BUSY)) if ratio >= least), 0.0)
    if not limit:
        return False
    # Graphics: a plain card swaps for one in another colour, with the same outlines or none.
    if ratio >= config.CARD_RATIO and new_colours(pictures[1], pictures[2]) and \
            new_colours(pictures[0], pictures[3]):
        return True
    # also across two more frames: after a flash or a glitch the same scene comes back
    return same_scene(frames[1], frames[2]) < limit and same_scene(frames[0], frames[3]) < limit


def find_cuts(video_path: Path, width: int, height: int, area: PictureArea | None = None
              ) -> tuple[list[int], npt.NDArray[np.float64]]:
    """(hard cuts, per-frame change). One decoding pass; only a few frames are kept."""
    pw, ph = (area.width, area.height) if area else (width, height)
    scale = config.JUMP_FRAME_SIZE / max(pw, ph)
    w, h = max(16, round(pw * scale)), max(16, round(ph * scale))
    cmd = [require_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-i", str(video_path),
           "-vf", f"{crop_filter(area)}scale={w}:{h}:flags=area,format=bgr24",
           "-f", "rawvideo", "-"]
    change: list[float] = []
    recent: dict[int, Colour] = {}
    prev: npt.NDArray[np.int16] | None = None
    found: dict[int, float] = {}

    def check(n: int) -> None:
        """Judge frame n once the three frames after it are known."""
        if n < 1 or n + 1 >= len(change) or change[n] < config.JUMP_MIN:
            return
        if change[n] < max(change[n - 1], change[n + 1]):
            return
        four = [recent[min(max(k, 0), len(change) - 1)] for k in (n - 2, n - 1, n, n + 1)]
        if _is_cut(np.asarray(change), n, four):
            found[n] = change[n]

    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        assert proc.stdout is not None
        while len(buf := proc.stdout.read(w * h * 3)) == w * h * 3:
            img = np.frombuffer(buf, dtype=np.uint8).reshape(h, w, 3)
            cur = img.astype(np.int16)
            n = len(change)
            change.append(float(np.abs(cur - prev).mean()) / 255 if prev is not None else 0.0)
            recent[n] = img
            recent.pop(n - 7, None)
            prev = cur
            check(n - 3)
    for n in range(len(change) - 3, len(change)):
        check(n)
    # two cuts closer than the shortest shot: the bigger jump is the real one
    cuts: list[int] = []
    for n in sorted(found, key=lambda k: -found[k]):
        if all(abs(n - c) >= config.MIN_SHOT_FRAMES for c in cuts):
            cuts.append(n)
    return sorted(cuts), np.asarray(change, dtype=np.float64)


def detect_cut_frames(video_path: Path, total_frames: int, area: PictureArea | None = None
                      ) -> tuple[list[int], str]:
    """Return sorted cut frames (first frame of each new shot, excluding 0) and detector name.
    `area` limits every comparison to the picture, leaving out bars around it."""
    from vrec.analyze.soft_cuts import find_soft_cuts
    from vrec.ingest.probe import probe

    info = probe(video_path)
    size = (info.width, info.height)
    hard = [c for c in find_cuts(video_path, *size, area)[0] if 0 < c < total_frames]
    soft = find_soft_cuts(video_path, *size, float(info.fps), total_frames, hard, area)
    if not soft:
        return hard, "jumps"
    soft = centre_on_black(video_path, soft, hard, total_frames)
    return sorted({*hard, *soft}), f"jumps+{len(soft)} soft"


def centre_on_black(video_path: Path, soft: Sequence[int], hard: Sequence[int],
                    total_frames: int) -> list[int]:
    """The detector fires where a fade starts or ends; the shots really change while the
    screen is black. Move such cuts to the middle of the darkest stretch nearby."""
    import cv2

    cap = cv2.VideoCapture(str(video_path))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    reach = max(3, round(config.FADE_CENTRE_REACH_S * fps))
    others = sorted({0, total_frames, *hard, *soft})
    spans: dict[int, tuple[int, int]] = {}
    for c in soft:
        i = others.index(c)
        # stay clear of the neighbouring cuts, so two fades can't claim the same black
        spans[c] = (max(c - reach, (others[i - 1] + c) // 2 + 1),
                    min(c + reach, (c + others[i + 1]) // 2))
    last = max(hi for _, hi in spans.values())
    level: dict[int, float] = {}
    n = 0
    while n < last and cap.grab():
        if any(lo <= n < hi for lo, hi in spans.values()):
            ok, img = cap.retrieve()
            if ok:
                small = cv2.resize(img, (32, 32), interpolation=cv2.INTER_AREA)
                level[n] = float(np.asarray(small, dtype=np.float64).mean())
        n += 1
    cap.release()
    out: list[int] = []
    for c, (lo, hi) in spans.items():
        seen = {f: level[f] for f in range(lo, hi) if f in level}
        if not seen:
            out.append(c)
            continue
        darkest, brightest = min(seen.values()), max(seen.values())
        if darkest > config.FADE_BLACK_LEVEL or darkest > 0.35 * brightest:
            out.append(c)  # a dissolve or a flash, not a fade through black
            continue
        black = [f for f, v in seen.items() if v <= darkest + 1.5]
        out.append(black[len(black) // 2])
    return sorted(set(out))


def frame_diffs(video_path: Path, size: tuple[int, int] = config.MOTION_SAMPLE_SIZE,
                area: PictureArea | None = None) -> npt.NDArray[np.float64]:
    """Mean absolute difference between consecutive tiny grayscale frames, in [0, 1].
    diffs[n] compares frame n with n-1; diffs[0] = 0. Streams, so memory stays flat."""
    ffmpeg = require_tool("ffmpeg")
    w, h = size
    frame_bytes = w * h
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(video_path),
           "-vf", f"{crop_filter(area)}scale={w}:{h}:flags=area,format=gray", "-f", "rawvideo", "-"]
    diffs: list[float] = []
    prev: npt.NDArray[np.int16] | None = None
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        assert proc.stdout is not None
        while True:
            buf = proc.stdout.read(frame_bytes)
            if len(buf) < frame_bytes:
                break
            cur = np.frombuffer(buf, dtype=np.uint8).astype(np.int16)
            diffs.append(0.0 if prev is None else float(np.abs(cur - prev).mean()) / 255.0)
            prev = cur
    return np.asarray(diffs, dtype=np.float64)


def build_shots(cut_frames: Sequence[int], total_frames: int, fps: Fraction,
                diffs: npt.NDArray[np.float64] | None = None) -> list[Shot]:
    bounds = [0, *sorted(set(cut_frames)), total_frames]
    shots: list[Shot] = []
    for i, (start, end) in enumerate(zip(bounds[:-1], bounds[1:], strict=True)):
        if end <= start:
            continue
        motion = 0.0
        if diffs is not None and diffs.size:
            # Skip the cut frame itself (its diff measures the cut, not motion).
            inner = diffs[start + 1:min(end, diffs.size)]
            motion = float(inner.mean()) if inner.size else 0.0
        shots.append(Shot(
            index=i,
            start_frame=start,
            end_frame=end,
            duration_s=round(frames_to_seconds(end - start, fps), 4),
            motion_energy=round(motion, 5),
        ))
    return shots
