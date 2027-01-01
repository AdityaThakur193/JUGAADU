"""Build style.json: transitions at cuts, per-shot zoom, slow motion and colour-match LUTs.

Everything here is an ESTIMATE from the reference's pixels. The editor's real effect stack
isn't in the video, so the goal is the same feel with the user's clips, not a copy:

- Transitions: around each reference cut, a brightness spike means a flash (dip to white),
  a gradual fall to near-black means a fade through black, and frames that really are a mix
  of the picture before and the picture after mean a dissolve. Hard cuts stay hard.
- Zoom: features tracked through each reference shot give its overall scale change
  (a push-in or pull-out), applied to the user's clip as a scale ramp.
- Slow motion: a medium-confidence frame-repeat estimate becomes the clip's speed.
- Colour: per slot, a 3D LUT moves the user's clip's colour statistics (Lab mean and
  spread) toward the reference shot's, at partial strength.

Slots filled with the reference itself get none of this (the footage already has it), and a
continuous talking-head A-roll gets one shared colour match and no zoom or speed change.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import numpy as np
import numpy.typing as npt

from vrec import config
from vrec.models import (
    Blueprint,
    Mapping,
    PictureArea,
    Placement,
    Shot,
    StyleClip,
    StylePlan,
    StyleTransition,
)

Img = npt.NDArray[np.uint8]
FloatArray = npt.NDArray[np.float64]
Stats = tuple[FloatArray, FloatArray]
TransitionKind = Literal["dissolve", "dip-white", "dip-black"]


def _resize(img: Any, width: int) -> Img:
    import cv2

    h, w = img.shape[:2]
    return np.asarray(cv2.resize(img, (width, max(2, width * h // max(w, 1))),
                                 interpolation=cv2.INTER_AREA), dtype=np.uint8)


# --- reference scan (one pass, bounded memory) ------------------------------------------


@dataclass
class ReferenceScan:
    brightness: FloatArray
    thumbs: list[Img]  # tiny gray frames, for the dissolve test
    zoom: dict[int, float]  # shot index -> scale at the end vs the start
    colour: dict[int, list[Img]] = field(default_factory=dict)  # a few frames per shot


def step_scale(a: Img, b: Img) -> float | None:
    """Scale change between two gray frames from tracked features, or None if unreliable.
    Optical flow assumes constant brightness, so frames inside a fade are refused."""
    import cv2

    mean_a, mean_b = float(a.mean()), float(b.mean())
    if min(mean_a, mean_b) < config.STYLE_DIP_DARK or \
            abs(mean_a - mean_b) > config.STYLE_ZOOM_MAX_FADE * max(mean_a, mean_b):
        return None
    pts = cv2.goodFeaturesToTrack(a, maxCorners=150, qualityLevel=0.01, minDistance=6)
    if pts is None or len(pts) < 12:
        return None
    nxt, status, _err = cv2.calcOpticalFlowPyrLK(a, b, pts, None)
    good = status.ravel() == 1
    if good.sum() < 12:
        return None
    m, inliers = cv2.estimateAffinePartial2D(pts[good], nxt[good], method=cv2.RANSAC,
                                             ransacReprojThreshold=0.6)
    if m is None or inliers is None or int(inliers.sum()) < 10 or \
            float(inliers.mean()) < config.STYLE_ZOOM_MIN_AGREE:
        return None
    s = math.hypot(float(m[0, 0]), float(m[1, 0]))
    return s if 0.8 < s < 1.25 else None  # a cut or a glitch otherwise


def total_zoom(scales: Sequence[float | None]) -> float:
    """Whole-shot zoom from its steps. Steps refused inside fades are assumed to continue at
    the shot's average rate; with too few good steps there's no estimate (1.0)."""
    logs = [math.log(s) for s in scales if s is not None]
    if len(logs) < 3 or len(logs) < config.STYLE_ZOOM_MIN_STEPS * len(scales):
        return 1.0
    return math.exp(sum(logs) / len(logs) * len(scales))


def scan_reference(video: Path, shots: Sequence[Shot], fps: float,
                   area: PictureArea | None = None) -> ReferenceScan:
    import cv2

    step = max(1, round(fps / 10))
    keep = config.STYLE_COLOUR_SAMPLES
    brightness: list[float] = []
    thumbs: list[Img] = []
    scales: dict[int, list[float | None]] = {s.index: [] for s in shots}
    colour: dict[int, list[Img]] = {s.index: [] for s in shots}
    wanted = {s.index: {s.start_frame + round((s.frames - 1) * (k + 0.5) / keep)
                        for k in range(keep)} for s in shots}
    ordered = sorted(shots, key=lambda s: s.start_frame)
    cap = cv2.VideoCapture(str(video))
    cur = 0
    prev: Img | None = None
    n = 0
    while n < config.STYLE_MAX_FRAMES:
        ok, img = cap.read()
        if not ok:
            break
        while cur < len(ordered) - 1 and n >= ordered[cur].end_frame:
            cur += 1
            prev = None
        if area:  # bars would drag brightness and colour toward black
            img = img[area.y:area.y + area.height, area.x:area.x + area.width]
        small = _resize(img, config.STYLE_FRAME_WIDTH)
        gray = np.asarray(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), dtype=np.uint8)
        brightness.append(float(gray.mean()))
        thumbs.append(_resize(gray, config.STYLE_THUMB_WIDTH))
        if ordered and ordered[cur].start_frame <= n < ordered[cur].end_frame:
            shot = ordered[cur]
            if (n - shot.start_frame) % step == 0:
                if prev is not None:
                    scales[shot.index].append(step_scale(prev, gray))
                prev = gray
            if n in wanted[shot.index]:
                colour[shot.index].append(_resize(small, config.STYLE_FRAME_WIDTH // 2))
        n += 1
    cap.release()
    return ReferenceScan(np.asarray(brightness, dtype=np.float64), thumbs,
                         {i: total_zoom(s) for i, s in scales.items()}, colour)


# --- transitions ------------------------------------------------------------------------


def _is_ramp(levels: FloatArray, dark: float, bright: float) -> bool:
    """Do these frames pass gradually between dark and bright (a fade), not in one jump?"""
    lo = dark + 0.2 * (bright - dark)
    hi = dark + 0.8 * (bright - dark)
    return int(((levels > lo) & (levels < hi)).sum()) >= config.STYLE_FADE_MIN_FRAMES


def blended_frames(cut: int, thumbs: Sequence[Img], fps: float) -> int:
    """How many frames around the cut are a mix of the pictures before and after it.

    Each frame f is fitted as (1-a)*before + a*after. In a dissolve the fit is good and `a`
    climbs through the middle; at a hard cut `a` jumps from 0 to 1; camera motion within a
    shot doesn't fit at all."""
    best = 0
    for reach_s in config.STYLE_BLEND_REACH_S:
        reach = max(3, round(reach_s * fps))
        lo, hi = cut - reach, cut + reach
        if lo < 0 or hi >= len(thumbs):
            continue
        a = thumbs[lo].astype(np.float64).ravel()
        b = thumbs[hi].astype(np.float64).ravel()
        d = b - a
        energy = float(d @ d)
        if energy / d.size < config.STYLE_BLEND_MIN_CHANGE ** 2:
            continue  # the two sides look the same: nothing to dissolve between
        alphas: list[float] = []
        fits = True
        for f in range(lo, hi + 1):
            x = thumbs[f].astype(np.float64).ravel() - a
            alpha = float(x @ d) / energy
            residual = x - alpha * d
            fits = fits and float(residual @ residual) <= config.STYLE_BLEND_MAX_ERROR * energy
            alphas.append(alpha)
        steps = np.diff(alphas)
        if fits and float(np.min(steps)) > -0.1:
            best = max(best, sum(0.1 < x < 0.9 for x in alphas))
    return best


def classify_transition(cut: int, brightness: FloatArray, thumbs: Sequence[Img], fps: float,
                        start: int = 0, end: int | None = None
                        ) -> tuple[TransitionKind, int] | None:
    """('dissolve' | 'dip-white' | 'dip-black', frames) for the transition at `cut`,
    or None for a hard cut. Only the two shots it joins count, frames [start, end): in a fast
    edit a flash or a black moment nearby belongs to another cut."""
    end = len(brightness) if end is None else min(end, len(brightness))
    brightness, thumbs, cut = brightness[start:end], thumbs[start:end], cut - start
    total = len(brightness)
    win = max(3, round(config.STYLE_TRANSITION_WINDOW_S * fps))
    if cut <= 0 or cut >= total:
        return None
    shortest = config.STYLE_MIN_TRANSITION_FRAMES
    longest = max(shortest, round(config.STYLE_MAX_TRANSITION_S * fps))

    def clamp(n: int) -> int:
        return min(max(n, shortest), longest)

    # The normal level of the scene on each side, away from the transition itself.
    before = float(np.median(brightness[max(0, cut - 2 * win):max(1, cut - win // 2)]))
    after = float(np.median(brightness[min(total - 1, cut + win // 2):cut + 2 * win]))
    near = max(2, win // 3)
    seg = brightness[max(0, cut - near):min(total, cut + near)]
    bright = max(before, after)
    if float(np.max(seg)) - bright >= config.STYLE_FLASH_DELTA:
        n = int((seg > bright + config.STYLE_FLASH_DELTA / 2).sum())
        return "dip-white", clamp(n * 2)

    # Fade through black, relative to the scene (dark edits never drop far).
    lo, hi = max(0, cut - win), min(total, cut + win)
    left, right = brightness[lo:cut], brightness[cut:hi]
    darkest = float(np.min(brightness[lo:hi]))
    at = lo + int(np.argmin(brightness[lo:hi]))
    if bright >= config.STYLE_DIP_MIN_SCENE and darkest <= config.STYLE_DIP_DARK and \
            darkest <= config.STYLE_DIP_RATIO * bright:
        side_a = float(np.max(brightness[lo:at + 1]))
        side_b = float(np.max(brightness[at:hi]))
        lit = [x for x in (side_a, side_b) if x >= config.STYLE_DIP_MIN_SCENE]
        # Scene, black, scene again is a dip. With one dark side it may just be a cut into a
        # night shot, so the bright side has to fade rather than jump.
        faded = (len(left) > 0 and _is_ramp(left, darkest, side_a)) or \
            (len(right) > 0 and _is_ramp(right, darkest, side_b))
        if len(lit) == 2 or (lit and faded):
            return "dip-black", clamp(int((brightness[lo:hi] < 0.5 * bright).sum()))

    mixed = blended_frames(cut, thumbs, fps)
    return ("dissolve", clamp(mixed)) if mixed >= shortest else None


def side_fade(levels: FloatArray) -> int:
    """How many frames a shot takes to come up from black (levels in time order; reverse them
    for a fade-out). 0 when it starts lit, or jumps straight to its normal brightness."""
    if levels.size < config.STYLE_FADE_MIN_FRAMES + 1:
        return 0
    normal = float(np.percentile(levels, 80))
    if normal < config.STYLE_DIP_MIN_SCENE or \
            float(np.min(levels[:2])) > config.STYLE_DIP_RATIO * normal:
        return 0
    lit = np.nonzero(levels >= 0.85 * normal)[0]
    n = int(lit[0]) if lit.size else 0
    ramp = levels[:n + 1]
    between = (ramp > 0.3 * normal) & (ramp < 0.85 * normal)
    return n if int(between.sum()) >= config.STYLE_FADE_MIN_FRAMES else 0


# --- colour match -----------------------------------------------------------------------


def lab_stats(images: Sequence[Img]) -> Stats:
    import cv2

    lab = np.concatenate([np.asarray(cv2.cvtColor(i, cv2.COLOR_BGR2LAB)).reshape(-1, 3)
                          for i in images]).astype(np.float64)
    return lab.mean(axis=0), lab.std(axis=0) + 1e-6


def lit_frames(images: Sequence[Img]) -> list[Img]:
    """Drop frames caught inside a fade: far darker than the shot's typical frame."""
    levels = [float(i.mean()) for i in images]
    typical = float(np.median(levels)) if levels else 0.0
    return [i for i, x in zip(images, levels, strict=True) if x >= 0.6 * typical]


def usable_look(stats: Stats) -> bool:
    """A black or flat reference shot has no colour look to copy."""
    return bool(stats[0][0] >= config.STYLE_LUT_MIN_REF_L
                and stats[1][0] >= config.STYLE_LUT_MIN_REF_SPREAD)


def write_match_lut(path: Path, src_stats: Stats, ref_stats: Stats,
                    strength: float = config.STYLE_LUT_STRENGTH,
                    size: int = config.STYLE_LUT_SIZE) -> Path:
    """A .cube LUT that moves colours with src_stats toward ref_stats (Reinhard transfer
    in Lab), blended at `strength`. Spread and brightness shifts are limited so it stays a
    grade, not a wreck."""
    import cv2

    (mu_s, sd_s), (mu_r, sd_r) = src_stats, ref_stats
    ratio = np.clip(sd_r / sd_s, 0.6, 1.6)
    target = mu_r.copy()
    target[0] = np.clip(target[0], mu_s[0] - config.STYLE_LUT_MAX_SHIFT_L,
                        mu_s[0] + config.STYLE_LUT_MAX_SHIFT_L)
    axis = np.linspace(0.0, 1.0, size)
    b, g, r = np.meshgrid(axis, axis, axis, indexing="ij")  # .cube: red varies fastest
    rgb = np.stack([r.ravel(), g.ravel(), b.ravel()], axis=1)
    bgr8 = np.round(rgb[:, ::-1] * 255).astype(np.uint8).reshape(-1, 1, 3)
    lab = np.asarray(cv2.cvtColor(bgr8, cv2.COLOR_BGR2LAB)).reshape(-1, 3).astype(np.float64)
    moved = (lab - mu_s) * ratio + target
    moved_bgr = np.asarray(cv2.cvtColor(np.clip(moved, 0, 255).astype(np.uint8)
                                        .reshape(-1, 1, 3), cv2.COLOR_LAB2BGR)
                           ).reshape(-1, 3).astype(np.float64) / 255.0
    out = rgb * (1 - strength) + moved_bgr[:, ::-1] * strength
    lines = ['TITLE "vrec colour match"', f"LUT_3D_SIZE {size}"]
    lines += [f"{v[0]:.5f} {v[1]:.5f} {v[2]:.5f}" for v in np.clip(out, 0, 1)]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="ascii")
    return path


def _clip_frames(path: str, start: int, end: int, count: int) -> list[Img]:
    import cv2

    cap = cv2.VideoCapture(path)
    out: list[Img] = []
    at = -1
    for k in range(count):
        want = start + (end - start - 1) * k // max(count - 1, 1)
        if at < 0 or want - at > config.STYLE_MAX_STEP:  # seeking in a phone clip is slow
            cap.set(cv2.CAP_PROP_POS_FRAMES, want)
        else:
            for _ in range(want - at - 1):
                cap.grab()
        at = want
        ok, img = cap.read()
        if ok:
            out.append(_resize(img, config.STYLE_FRAME_WIDTH // 2))
    cap.release()
    return out


# --- the plan ---------------------------------------------------------------------------


def _find_transitions(mapping: Mapping, shots: dict[int, Shot], scan: ReferenceScan,
                      fps: float, source: Path) -> list[StyleTransition]:
    covered = {f for i in mapping.inserts for f in (i.timeline_start, i.timeline_end)}
    out: list[StyleTransition] = []
    for prev, cur in zip(mapping.placements, mapping.placements[1:], strict=False):
        shot = shots.get(cur.shot_index) if cur.shot_index is not None else None
        same_take = prev.clip_path == cur.clip_path and prev.source_out == cur.source_in
        if shot is None or same_take or _is_reference(cur, source) or \
                cur.timeline_start in covered:  # B-roll on V2 would hide half of it
            continue
        before = shots.get(shot.index - 1)
        found = classify_transition(shot.start_frame, scan.brightness, scan.thumbs, fps,
                                    before.start_frame if before else 0, shot.end_frame)
        if found and found[0] == "dip-black" and min(_fades(before, scan)[1],
                                                     _fades(shot, scan)[0]) < 3:
            continue  # black on one side only: a fade-in or fade-out of that shot
        if found:
            out.append(StyleTransition(at_frame=cur.timeline_start, kind=found[0],
                                       frames=found[1]))
    return out


def _fades(shot: Shot | None, scan: ReferenceScan) -> tuple[int, int]:
    """(fade-in, fade-out) of a reference shot, in frames."""
    if shot is None:
        return 0, 0
    levels = scan.brightness[shot.start_frame:shot.end_frame]
    return side_fade(levels), side_fade(levels[::-1])


def _is_reference(p: Placement, source: Path) -> bool:
    return p.role == "reference" or Path(p.clip_path).resolve() == source


def build_style(bp: Blueprint, mapping: Mapping, job_dir: Path,
                progress: Callable[[str], None] = lambda _m: None) -> StylePlan:
    source = (job_dir / bp.source.path).resolve()
    if all(_is_reference(p, source) for p in mapping.placements):
        return StylePlan(notes=["no clips given: the reference footage already has its own "
                                "transitions, zooms and colour, so nothing was added"])
    fps = float(mapping.fps)
    shots = {s.index: s for s in bp.shots}
    progress("measuring the reference's style...")
    scan = scan_reference(source, bp.shots, fps, bp.picture)
    if not scan.thumbs:
        return StylePlan(notes=["could not read the reference for style"])
    plan = StylePlan(transitions=_find_transitions(mapping, shots, scan, fps, source))

    progress("matching colour and motion...")
    dips = {t.at_frame for t in plan.transitions if t.kind == "dip-black"}
    lut_dir = job_dir.resolve() / "style" / "luts"
    for old in lut_dir.glob("*.cube"):  # from an earlier mapping of this job
        old.unlink()
    looks = {i: lab_stats(lit) for i, imgs in scan.colour.items() if (lit := lit_frames(imgs))}
    no_look = 0
    aroll = [p for p in mapping.placements if p.role == "a-roll"]
    aroll_lut: str | None = None
    if aroll and config.STYLE_COLOUR_MATCH:
        ref = [i for p in aroll if p.shot_index is not None
               for i in lit_frames(scan.colour.get(p.shot_index, []))]
        mine = _clip_frames(aroll[0].clip_path, aroll[0].source_in, aroll[-1].source_out, 6)
        if ref and mine and usable_look(lab_stats(ref)):
            aroll_lut = str(write_match_lut(lut_dir / "aroll.cube", lab_stats(mine),
                                            lab_stats(ref)))
    def sample(p: Placement) -> list[Img]:
        if p.role == "a-roll" or _is_reference(p, source) or not config.STYLE_COLOUR_MATCH:
            return []
        return _clip_frames(p.clip_path, p.source_in, p.source_out, 4)

    with ThreadPoolExecutor(max_workers=config.MOMENT_WORKERS) as pool:
        samples = dict(zip((p.index for p in mapping.placements),
                           pool.map(sample, mapping.placements), strict=True))
    for p in mapping.placements:
        clip = StyleClip(index=p.index)
        shot = shots.get(p.shot_index) if p.shot_index is not None else None
        if p.role == "a-roll":
            clip.lut = aroll_lut  # one take: a new look at every jump cut would flicker
        elif shot is not None and not _is_reference(p, source):
            zoom = scan.zoom.get(shot.index, 1.0)
            if abs(math.log(zoom)) >= math.log(1 + config.STYLE_MIN_ZOOM):
                clip.zoom_to = round(float(np.clip(zoom, *config.STYLE_ZOOM_RANGE)), 4)
            fade_in, fade_out = _fades(shot, scan)
            longest = int(p.frames * config.STYLE_MAX_FADE_SHARE)
            clip.fade_in = 0 if p.timeline_start in dips else min(fade_in, longest)
            clip.fade_out = 0 if p.timeline_end in dips else min(fade_out, longest)
            est = shot.speed_estimate
            if est.value < 1.0 and est.confidence in ("medium", "high"):
                clip.speed = max(config.STYLE_MIN_SPEED, est.value)
            look = looks.get(shot.index)
            if config.STYLE_COLOUR_MATCH and look is not None:
                if not usable_look(look):
                    no_look += 1
                elif mine := samples[p.index]:
                    clip.lut = str(write_match_lut(lut_dir / f"{p.index + 1:03d}.cube",
                                                   lab_stats(mine), look))
        plan.clips.append(clip)
    kinds = [t.kind for t in plan.transitions]
    plan.notes.append(
        f"{len(kinds)} transitions ({', '.join(sorted(set(kinds))) or 'none'}), "
        f"{sum((c.fade_in > 0) + (c.fade_out > 0) for c in plan.clips)} fades, "
        f"{sum(c.zoom_to != 1.0 for c in plan.clips)} zooms, "
        f"{sum(c.speed != 1.0 for c in plan.clips)} slow-motion clips, "
        f"{sum(c.lut is not None for c in plan.clips)} colour matches")
    if no_look:
        plan.notes.append(f"{no_look} slot(s) sit on a black or flat reference shot: "
                          "no colour match there")
    return plan
