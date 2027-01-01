"""Per-shot speed ESTIMATE (v2). Always reported as an estimate, never used for mapping.

Two signals, both from small grayscale frames:

- Repeated frames: slow motion made by repeating frames (very common in phone editors)
  shows as frame pairs with ~zero difference inside a moving shot. Half the pairs
  repeated -> about 0.5x. If most moving shots repeat frames, the source was probably
  frame-rate converted (24 -> 30 fps), so that share becomes the baseline instead.
- Speed ramps: dense optical flow (Farneback) per frame pair; if motion at the end of the
  shot is much larger (or smaller) than at the start, and the middle lies in between, the
  shot is flagged as a ramp up (or down).

What it cannot see: slow motion made by frame interpolation (no repeats), or the true
camera/subject speed. A fast pan and a sped-up slow pan look the same.
"""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from pathlib import Path

import numpy as np
import numpy.typing as npt

from vrec import config
from vrec.models import Shot, SpeedEstimate
from vrec.tools import require_tool

FloatArray = npt.NDArray[np.float64]


def measure_motion(video: Path, width: int, height: int, frame_count: int
                   ) -> tuple[FloatArray, FloatArray]:
    """Return (diffs, flows), one value per frame n (frame n vs n-1; index 0 = 0).

    diffs: mean absolute grayscale difference in [0, 1].
    flows: mean optical-flow magnitude in pixels/frame at SPEED_FLOW_WIDTH. NaN on repeated
           frames (they carry no motion) and, on long videos, on all but every Nth
           non-repeated pair. Counting only non-repeated pairs for the stride keeps it from
           lining up with a frame-repeat pattern (e.g. stride 2 vs every-other-frame repeats).
    """
    import cv2

    ffmpeg = require_tool("ffmpeg")
    fw = config.SPEED_FLOW_WIDTH
    fh = max(2, int(round(fw * height / max(width, 1) / 2)) * 2)
    stride = max(1, -(-frame_count // config.SPEED_MAX_FLOW_PAIRS))
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(video),
           "-vf", f"scale={fw}:{fh}:flags=area,format=gray", "-f", "rawvideo", "-"]
    size = fw * fh
    diffs: list[float] = []
    flows: list[float] = []
    prev: npt.NDArray[np.uint8] | None = None
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        assert proc.stdout is not None
        moving_pairs = 0
        while True:
            buf = proc.stdout.read(size)
            if len(buf) < size:
                break
            cur = np.frombuffer(buf, dtype=np.uint8).reshape(fh, fw)
            if prev is None:
                diffs.append(0.0)
                flows.append(0.0)
            else:
                d = float(np.abs(cur.astype(np.int16) - prev).mean()) / 255.0
                diffs.append(d)
                if d >= config.SPEED_DUP_DIFF and moving_pairs % stride == 0:
                    flow = cv2.calcOpticalFlowFarneback(prev, cur, None, 0.5, 3, 15, 3, 5, 1.2,
                                                        0)
                    flows.append(float(np.linalg.norm(flow, axis=2).mean()))
                else:
                    flows.append(float("nan"))
                if d >= config.SPEED_DUP_DIFF:
                    moving_pairs += 1
            prev = cur
    return np.asarray(diffs, dtype=np.float64), np.asarray(flows, dtype=np.float64)


def _shot_signals(shot: Shot, diffs: FloatArray, flows: FloatArray
                  ) -> tuple[FloatArray, FloatArray] | None:
    """Pairs strictly inside the shot (the pair across the cut measures the cut)."""
    a, b = shot.start_frame + 1, min(shot.end_frame, diffs.size)
    if b - a < config.SPEED_MIN_FRAMES - 1:
        return None
    return diffs[a:b], flows[a:b]


def _repeat_runs(d: FloatArray) -> tuple[int, int]:
    """(repeats in short runs, repeats in long runs). Frame-repeat slow motion repeats each
    frame a few times (runs of 1-3); a freeze frame is one long run."""
    short = long_ = run = 0
    for rep in [*(d < config.SPEED_DUP_DIFF), False]:
        if rep:
            run += 1
            continue
        if run:
            if run <= config.SPEED_MAX_REPEAT_RUN:
                short += run
            else:
                long_ += run
        run = 0
    return short, long_


def _dup_share(d: FloatArray, f: FloatArray) -> tuple[float, float] | None:
    """(slow-motion repeat share, freeze share) in a moving shot, or None if it doesn't move."""
    # Average motion per pair = flow of the (measured) non-repeated pairs x their share.
    # Repeated pairs count as zero motion, so a mostly-still shot stays static, and the
    # result doesn't depend on how sparsely flow was sampled on long videos.
    changed = d >= config.SPEED_DUP_DIFF
    measured = f[changed & ~np.isnan(f)]
    if measured.size == 0:
        return None
    if float(measured.mean()) * float(changed.mean()) < config.SPEED_STATIC_FLOW:
        return None
    short, long_ = _repeat_runs(d)
    return short / d.size, long_ / d.size


def _spearman(x: FloatArray) -> float:
    """Rank correlation of x with time (+1 = steadily rising, -1 = steadily falling)."""
    if x.size < 3 or float(np.ptp(x)) == 0:
        return 0.0
    r = np.argsort(np.argsort(x)).astype(np.float64)
    t = np.arange(x.size, dtype=np.float64)
    return float(np.corrcoef(r, t)[0, 1])


def _ramp(d: FloatArray, f: FloatArray) -> tuple[str, float | None]:
    keep = (~np.isnan(f)) & (d >= config.SPEED_DUP_DIFF)  # repeated frames carry no motion
    m = f[keep]
    if m.size < config.SPEED_RAMP_MIN_FRAMES or float(m.mean()) < config.SPEED_STATIC_FLOW:
        return "none", None
    thirds = np.array_split(m, 3)
    first, mid, last = (float(np.median(t)) for t in thirds)
    eps = config.SPEED_STATIC_FLOW / 3
    ratio = (last + eps) / (first + eps)
    # smooth over ~5 frames before checking that the change is steady, not a single jolt
    k = min(5, m.size)
    rho = _spearman(np.convolve(m, np.ones(k) / k, mode="valid"))
    steady = abs(rho) >= config.SPEED_RAMP_MIN_RHO
    if ratio >= config.SPEED_RAMP_RATIO and first <= mid <= last and steady and rho > 0:
        return "up", ratio
    if ratio <= 1 / config.SPEED_RAMP_RATIO and first >= mid >= last and steady and rho < 0:
        return "down", ratio
    return "none", ratio


def conversion_share(median: float, fps: float | None) -> bool:
    """Does this repeat share look like a frame-rate conversion to `fps`? (24 -> 30 = 20%,
    25 -> 30 = 17%, 30 -> 60 = 50%, 24 -> 60 = 60%)."""
    if fps:
        for src in config.SPEED_COMMON_SOURCE_FPS:
            if src < fps * 0.99 and abs(median - (1 - src / fps)) <= config.SPEED_FPS_CONV_TOL:
                return True
        return False
    return median <= config.SPEED_FPS_CONV_MAX


def estimate_from_motion(shots: Sequence[Shot], diffs: FloatArray, flows: FloatArray,
                         fps: float | None = None) -> tuple[list[Shot], list[str]]:
    """Pure part: per-shot estimates from the measured signals. Returns (shots, notes)."""
    shares: dict[int, float] = {}
    freezes: dict[int, float] = {}
    for s in shots:
        sig = _shot_signals(s, diffs, flows)
        if sig is not None and (got := _dup_share(*sig)) is not None:
            shares[s.index], freezes[s.index] = got
    notes: list[str] = []
    baseline = 0.0
    if shares:
        dup_shots = sum(v >= config.SPEED_GLOBAL_DUP_MIN for v in shares.values())
        median = float(np.median(list(shares.values())))
        widespread = (len(shares) >= 3
                      and dup_shots / len(shares) >= config.SPEED_GLOBAL_DUP_SHARE)
        # Only a share that matches a frame-rate conversion is a baseline; an edit that is
        # mostly 0.5x slow motion at 30 fps (50%) is not.
        if widespread and not conversion_share(median, fps):
            notes.append(f"speed estimate: most moving shots repeat ~{median:.0%} of frames; "
                         "read as slow motion, but it could also be a frame-rate conversion")
        if widespread and conversion_share(median, fps):
            baseline = median
            notes.append(f"speed estimate: {dup_shots}/{len(shares)} moving shots repeat frames "
                         f"(median {baseline:.0%}); the source looks frame-rate converted, so "
                         "repeats are treated as normal speed")

    out: list[Shot] = []
    for s in shots:
        sig = _shot_signals(s, diffs, flows)
        est = SpeedEstimate()
        if sig is None:
            est.note = "too short to estimate"
        elif s.index not in shares:
            est.note = "static shot"
        else:
            share = shares[s.index]
            ramp, ratio = _ramp(*sig)
            est.duplicate_frames_pct = round(100 * (share + freezes[s.index]), 1)
            est.ramp = ramp  # type: ignore[assignment]
            est.ramp_ratio = round(ratio, 2) if ratio is not None else None
            parts: list[str] = []
            if share - baseline >= config.SPEED_DUP_MIN_SHARE:
                est.value = round(max(0.1, (1 - share) / (1 - baseline)), 2)
                regular = _regular_repeats(sig[0])
                est.confidence = "medium" if regular else "low"
                parts.append(f"{share:.0%} repeated frames: slow motion at about {est.value}x")
            if ramp != "none":
                strong = (ratio or 1) >= config.SPEED_RAMP_RATIO_STRONG or \
                    (ratio or 1) <= 1 / config.SPEED_RAMP_RATIO_STRONG
                if est.confidence == "none":
                    est.confidence = "medium" if strong else "low"
                parts.append(f"motion {'speeds up' if ramp == 'up' else 'slows down'} "
                             f"{ratio:.1f}x through the shot (possible speed ramp)")
            if freezes[s.index] >= config.SPEED_DUP_MIN_SHARE:
                est.freeze_pct = round(100 * freezes[s.index], 1)
                if est.confidence == "none":
                    est.confidence = "low"
                parts.append(f"{freezes[s.index]:.0%} of the shot is a held (frozen) frame")
            est.note = "; ".join(parts) or "looks like normal speed"
        out.append(s.model_copy(update={"speed_estimate": est}))
    return out, notes


def _regular_repeats(d: FloatArray) -> bool:
    """Repeats in a steady pattern (every 2nd frame, every 3rd...) rather than at random."""
    idx = np.flatnonzero(d < config.SPEED_DUP_DIFF)
    if idx.size < 4:
        return False
    gaps = np.diff(idx)
    return float(np.std(gaps)) <= 0.5


def estimate_speeds(shots: list[Shot], video: Path | None = None, width: int = 0,
                    height: int = 0, frame_count: int = 0, fps: float | None = None
                    ) -> tuple[list[Shot], list[str]]:
    """Measure the video and estimate per-shot speed. Without a video, every shot is 'none'."""
    if video is None:
        return [s.model_copy(update={"speed_estimate": SpeedEstimate(note="not measured")})
                for s in shots], []
    diffs, flows = measure_motion(video, width, height, frame_count)
    return estimate_from_motion(shots, diffs, flows, fps)
