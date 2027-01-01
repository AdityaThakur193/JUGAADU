"""Map my clips onto the blueprint's shot slots. Plain, deterministic code (seeded tie-breaks).

Timeline frames are in the sequence fps; clip in/out frames are in each clip's own fps.
Conversions go through Fraction so 29.97 / 23.976 never drift.
"""

from __future__ import annotations

import math
import random
from collections.abc import Collection, Sequence
from fractions import Fraction

import numpy as np

from vrec import config
from vrec.assemble.moments import appeal, look_distance
from vrec.errors import ClipsError
from vrec.models import (
    Blueprint,
    ClipInfo,
    FitMode,
    Mapping,
    Placement,
    SnapChange,
    VideoMode,
)

# --- beat snapping -----------------------------------------------------------------------


def snap_cuts(
    cuts: Sequence[int],
    beats: Sequence[int],
    total_frames: int,
    max_shift: int = config.SNAP_MAX_FRAMES,
    min_slot: int = config.MIN_SLOT_FRAMES,
) -> tuple[list[int], list[SnapChange]]:
    """Move each cut to the nearest beat within ±max_shift frames. A move is refused if it would
    make either neighbouring slot shorter than min_slot (or than it already is, if shorter)."""
    beat_arr = np.asarray(sorted(set(beats)), dtype=np.int64)
    out: list[int] = []
    changes: list[SnapChange] = []
    for i, cut in enumerate(cuts):
        prev = out[-1] if out else 0
        nxt = cuts[i + 1] if i + 1 < len(cuts) else total_frames
        new = cut
        if beat_arr.size:
            near = beat_arr[np.abs(beat_arr - cut) <= max_shift]
            if near.size:
                best = int(min(near.tolist(), key=lambda b: (abs(b - cut), b)))
                left_ok = best - prev >= min(min_slot, cut - prev)
                right_ok = nxt - best >= min(min_slot, nxt - cut)
                if best != cut and prev < best < nxt and left_ok and right_ok:
                    new = best
                    changes.append(SnapChange(cut_index=i, from_frame=cut, to_frame=best))
        out.append(new)
    return out, changes


# --- helpers ---------------------------------------------------------------------------


def motion_ranks(values: Sequence[float]) -> list[float]:
    """Rank-normalise to [0, 1] (0 = calmest). Ties share their average rank."""
    n = len(values)
    if n <= 1:
        return [0.5] * n
    order = sorted(range(n), key=lambda i: values[i])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg = (i + j) / 2
        for k in range(i, j + 1):
            ranks[order[k]] = avg / (n - 1)
        i = j + 1
    return ranks


def choose_fit(clip: ClipInfo, width: int, height: int, mismatch: FitMode) -> FitMode:
    clip_ratio = clip.width / clip.height
    tl_ratio = width / height
    if abs(clip_ratio / tl_ratio - 1) <= config.FIT_ASPECT_TOLERANCE:
        return FitMode.FILL
    return mismatch


def source_frames_needed(slot_frames: int, tl_fps: Fraction, clip_fps: Fraction) -> Fraction:
    return Fraction(slot_frames) * clip_fps / tl_fps


def most_active_window(
    clip: ClipInfo, length: int, avoid: Sequence[tuple[int, int]] = ()
) -> int:
    """Start frame of the `length`-frame window with the most motion. Windows overlapping
    `avoid` (already used parts of this clip) are skipped if any other window fits.
    When the clip is long enough, the window keeps MAP_HANDLE_S of spare footage at both
    ends, so editors (and vrec's transitions) can borrow frames across the cut."""
    last_start = clip.frame_count - length
    if last_start <= 0:
        return 0
    margin = round(config.MAP_HANDLE_S * clip.fps_rational[0] / clip.fps_rational[1])
    step = clip.motion_step
    motion = np.asarray(clip.motion, dtype=np.float64)
    w = max(1, round(length / step))
    csum = np.concatenate([[0.0], np.cumsum(motion)])
    n_starts = max(1, min(len(motion) - w + 1, last_start // step + 1))
    sums = csum[w:w + n_starts] - csum[:n_starts]
    order = sorted(range(n_starts), key=lambda s: (-round(float(sums[s]), 9), s))
    starts = [min(s * step, last_start) for s in order]  # most motion first
    if last_start >= 2 * margin:
        # the margins themselves are candidates too, in case the motion grid skips them
        roomy = [s for s in starts if margin <= s <= last_start - margin] or [margin]
    else:
        roomy = starts

    def free(start: int) -> bool:
        return not any(start < b and start + length > a for a, b in avoid)

    # Spare footage is nice to have; not repeating a used part of the clip matters more.
    for pool in (roomy, starts):
        for start in pool:
            if free(start):
                return start
    return roomy[0]


def best_moment(clip: ClipInfo, length: int, slot_rank: float,
                avoid: Sequence[tuple[int, int]] = ()) -> tuple[int, float]:
    """(start frame, quality) of the best `length`-frame window: clean throughout, and busy or
    calm like the slot. Used parts of the clip are skipped while there is anything else."""
    if not clip.quality:  # an index without quality scores: fall back to motion alone
        return most_active_window(clip, length, avoid), 1.0
    step = clip.motion_step
    last_start = max(0, clip.frame_count - length)
    quality = np.asarray(clip.quality, dtype=np.float64)
    motion = np.asarray(clip.motion, dtype=np.float64)
    w = min(len(quality), max(1, round(length / step)))
    q = np.lib.stride_tricks.sliding_window_view(quality, w)
    m = np.lib.stride_tricks.sliding_window_view(motion, w).mean(axis=1)
    clean = 0.5 * q.mean(axis=1) + 0.5 * q.min(axis=1)
    starts = np.minimum(np.arange(len(clean)) * step, last_start)
    busy = np.asarray(motion_ranks(m.tolist())) if len(m) > 1 else np.full(1, 0.5)
    score = clean - 0.1 * np.abs(busy - slot_rank)
    margin = round(config.MAP_HANDLE_S * clip.fps)
    if last_start >= 2 * margin:  # leave spare footage for transitions
        score = score - 0.15 * ((starts < margin) | (starts > last_start - margin))
    for a, b in avoid:
        score = score - 2.0 * ((starts < b) & (starts + length > a))
    k = int(np.argmax(np.round(score, 4)))
    return int(starts[k]), float(clean[k])


def _look_at(clip: ClipInfo, start: int, length: int) -> list[int] | None:
    if not clip.looks:
        return None
    every = max(1, round(config.LOOK_EVERY_S * clip.fps))
    return clip.looks[min(len(clip.looks) - 1, round((start + length / 2) / every))]


class _Picker:
    """Greedy, seeded clip choice. Each slot gets the best moment available: clean footage
    first, then colour and matching motion. No clip comes back until every usable one has been
    used, never twice in a row, and scenery that was already shown counts against a clip."""

    def __init__(self, clips: Sequence[ClipInfo], seed: int) -> None:
        self.clips = list(clips)
        self.ranks = motion_ranks([c.motion_energy for c in clips])
        self.rng = random.Random(seed)
        self.used_round: set[int] = set()
        self.windows: dict[int, list[tuple[int, int]]] = {}
        self.seen: list[list[int]] = []
        self.weak = 0  # slots that had to take a poor moment
        self.repeats = 0

    def _length(self, c: int, slot_frames: int, tl_fps: Fraction) -> tuple[int, float]:
        """(clip frames to use, speed)."""
        clip = self.clips[c]
        need = source_frames_needed(slot_frames, tl_fps, clip.fps)
        if clip.frame_count >= need:
            return math.ceil(need), 1.0
        return clip.frame_count, round(float(Fraction(clip.frame_count) / need), 4)

    def pick(self, slot_frames: int, slot_rank: float, tl_fps: Fraction,
             beside: Collection[int] = ()) -> tuple[int, str]:
        """(clip, reason) for one slot. `beside`: clips already placed next to it."""
        n = len(self.clips)
        not_last = [c for c in range(n) if c not in beside] or list(range(n))

        def covers(c: int) -> bool:
            clip = self.clips[c]
            need = source_frames_needed(slot_frames, tl_fps, clip.fps)
            return clip.frame_count >= need * Fraction(config.MIN_CLIP_SPEED).limit_denominator()

        moments: dict[int, tuple[float, float]] = {}  # clip -> (quality, overall value)

        def rate(c: int) -> tuple[float, float]:
            if c not in moments:
                clip = self.clips[c]
                length, speed = self._length(c, slot_frames, tl_fps)
                start, quality = best_moment(clip, length, slot_rank, self.windows.get(c, []))
                value = quality - config.PICK_MOTION * abs(slot_rank - self.ranks[c])
                if speed < 1.0:
                    value -= config.PICK_SLOWED
                look = _look_at(clip, start, length)
                if look is not None:
                    value += config.PICK_APPEAL * appeal(look)
                    nearest = min((look_distance(look, s) for s in self.seen), default=1e9)
                    same, other = config.SAME_LOOK, config.OTHER_LOOK
                    alike = min(1.0, max(0.0, (other - nearest) / (other - same)))
                    value -= config.PICK_SEEN * alike
                moments[c] = (quality, value)
            return moments[c]

        def good(c: int) -> bool:
            return covers(c) and rate(c)[0] >= config.GOOD_MOMENT

        note = ""
        pool = [c for c in not_last if c not in self.used_round and good(c)]
        if not pool:
            pool = [c for c in not_last if good(c)]
            fresh = [c for c in not_last if c not in self.used_round]
            if pool and any(not covers(c) for c in fresh):
                note = "; unused clips were too short, so a clip was reused early"
            if not any(covers(c) for c in fresh):
                # every clip has had a turn (or can't fill this slot): start a new round
                self.used_round = {c for c in self.used_round if not covers(c)}
        if not pool:  # nothing clean is left: take the least bad
            pool = [c for c in not_last if covers(c)]
            self.weak += bool(pool)
            note = "; no clean moment was left"
        if not pool:
            pool = [c for c in range(n) if covers(c)]
        if not pool:
            longest = max(self.clips, key=lambda c: c.duration_s)
            need_s = float(Fraction(slot_frames) / tl_fps)
            raise ClipsError(
                f"A {need_s:.2f}s slot can't be filled: the longest clip ({longest.name}, "
                f"{longest.duration_s:.2f}s) is too short even slowed down to "
                f"{1 / config.MIN_CLIP_SPEED:.2f}x.",
                hint="Add longer clips to the folder.",
            )
        order = sorted(pool)
        self.rng.shuffle(order)
        top = max(rate(c)[1] for c in order)
        choice = next(c for c in order if rate(c)[1] >= top - config.PICK_BUCKET)
        if n > 1 and choice in beside:
            note += "; only one clip can cover this slot, so it repeats"
        self.repeats += choice in self.windows
        self.used_round.add(choice)
        reason = (f"quality {rate(choice)[0]:.2f}, motion rank {self.ranks[choice]:.2f} vs slot "
                  f"{slot_rank:.2f} (best of {len(pool)} candidates){note}")
        return choice, reason

    def window(self, c: int, slot_frames: int, tl_fps: Fraction, slot_rank: float = 0.5
               ) -> tuple[int, int, float]:
        """(source_in, source_out, speed) for clip c filling slot_frames timeline frames."""
        clip = self.clips[c]
        length, speed = self._length(c, slot_frames, tl_fps)
        start, _ = best_moment(clip, length, slot_rank, self.windows.get(c, []))
        self.windows.setdefault(c, []).append((start, start + length))
        look = _look_at(clip, start, length)
        if look is not None:
            self.seen.append(look)
        return start, start + length, speed

    def warnings(self, slots: int) -> list[str]:
        """What the user should know about the clips they gave."""
        out: list[str] = []
        poor = [c.name for c in self.clips if c.quality and
                float(np.percentile(c.quality, 90)) < config.GOOD_MOMENT]
        if poor:
            out.append(f"{len(poor)} clip(s) are blurry, dark or shaky throughout and were "
                       f"avoided: {', '.join(poor[:4])}{', ...' if len(poor) > 4 else ''}")
        usable = len(self.clips) - len(poor)
        if self.repeats:
            out.append(f"{usable} usable clips for {slots} shots: {self.repeats} shots reuse a "
                       f"clip (a different moment of it where there is one). Add about "
                       f"{max(1, slots - usable)} more clips to avoid repeats")
        if self.weak:
            out.append(f"{self.weak} shot(s) had no clean footage left and use a weak moment")
        return out


# --- main entry points -------------------------------------------------------------------


def _slots(bp: Blueprint, snap: bool) -> tuple[list[tuple[int, int, int]], list[SnapChange]]:
    """[(shot_index, start, end)] tiling [0, frame_count)."""
    total = bp.source.frame_count
    cuts = [s.start_frame for s in bp.shots[1:]]
    changes: list[SnapChange] = []
    if snap and bp.audio is not None and bp.audio.beats_frame:
        cuts, changes = snap_cuts(cuts, bp.audio.beats_frame, total)
    bounds = [0, *cuts, total]
    return [(bp.shots[i].index, a, b) for i, (a, b) in enumerate(zip(bounds, bounds[1:],
                                                                       strict=False))], changes


def _shot_motion(bp: Blueprint) -> list[float]:
    return motion_ranks([s.motion_energy for s in bp.shots])


def map_reference(bp: Blueprint, job_id: str, source_path: str) -> Mapping:
    """No clips given: lay the reference video itself on the cut grid (a cut map you can
    replace shot by shot in the editor). Also the default for long-form."""
    fps = Fraction(*bp.source.fps_rational)
    placements = [
        Placement(
            index=i, role="reference", shot_index=shot, timeline_start=a, timeline_end=b,
            clip_path=source_path, clip_name="source.mp4", clip_fps_rational=(
                fps.numerator, fps.denominator), clip_frame_count=bp.source.frame_count,
            source_in=a, source_out=b, speed=1.0, fit=FitMode.FILL,
            clip_width=bp.source.width, clip_height=bp.source.height,
            slot_motion=bp.shots[i].motion_energy, clip_motion=bp.shots[i].motion_energy,
            reason="reference footage (no --clips given)",
        )
        for i, (shot, a, b) in enumerate(_slots(bp, snap=False)[0])
    ]
    return Mapping(
        job_id=job_id, mode=bp.mode.value, fps_rational=bp.source.fps_rational,
        width=bp.source.width, height=bp.source.height, frame_count=bp.source.frame_count,
        seed=0, clips_dir=None, snap=False, placements=placements,
    )


def map_clips(
    bp: Blueprint,
    clips: Sequence[ClipInfo],
    job_id: str,
    clips_dir: str,
    seed: int = config.DEFAULT_SEED,
    snap: bool | None = None,
    mismatch_fit: FitMode = FitMode.CROP_CENTER,
    aroll: str | None = None,
) -> Mapping:
    if not clips:
        raise ClipsError("No clips to map.")
    mode = bp.mode.value
    if snap is None:
        snap = mode == VideoMode.MUSIC_EDIT
    tl_fps = Fraction(*bp.source.fps_rational)
    width, height = bp.source.width, bp.source.height
    slots, changes = _slots(bp, snap)
    slot_ranks = _shot_motion(bp)
    warnings: list[str] = []
    if snap and bp.audio is None:
        warnings.append("beat snapping skipped: the source has no audio")

    def place(i: int, picker: _Picker, c: int, start: int, end: int, role: str, track: str,
              reason: str, shot: int) -> Placement:
        clip = picker.clips[c]
        s_in, s_out, speed = picker.window(c, end - start, tl_fps,
                                           slot_ranks[shot_pos[shot]])
        if speed < 1.0:
            warnings.append(f"slot {i}: {clip.name} is short, slowed to {speed:.2f}x speed")
            reason += f"; slowed to {speed:.2f}x to cover the slot"
        return Placement(
            index=i, track=track, role=role, shot_index=shot,  # type: ignore[arg-type]
            timeline_start=start, timeline_end=end, clip_path=clip.path, clip_name=clip.name,
            clip_fps_rational=clip.fps_rational, clip_frame_count=clip.frame_count,
            source_in=s_in, source_out=s_out, speed=speed,
            fit=choose_fit(clip, width, height, mismatch_fit),
            clip_width=clip.width, clip_height=clip.height,
            slot_motion=bp.shots[shot_pos[shot]].motion_energy, clip_motion=clip.motion_energy,
            reason=reason,
        )

    shot_pos = {s.index: k for k, s in enumerate(bp.shots)}
    placements: list[Placement] = []
    inserts: list[Placement] = []

    if mode == VideoMode.TALKING_HEAD:
        a_idx = _pick_aroll(clips, aroll)
        a_clip = clips[a_idx]
        if a_clip.frame_count < source_frames_needed(bp.source.frame_count, tl_fps, a_clip.fps):
            warnings.append(f"A-roll {a_clip.name} is shorter than the timeline; it restarts "
                            "from its beginning where it runs out")
        for i, (shot, a, b) in enumerate(slots):
            s_in = math.floor(Fraction(a) * a_clip.fps / tl_fps)
            length = math.ceil(source_frames_needed(b - a, tl_fps, a_clip.fps))
            if length > a_clip.frame_count:
                raise ClipsError(f"A-roll {a_clip.name} is shorter than one slot "
                                 f"({(b - a) / tl_fps:.2f}s).")
            if s_in + length > a_clip.frame_count:
                s_in %= max(1, a_clip.frame_count - length + 1)
            placements.append(Placement(
                index=i, role="a-roll", shot_index=shot, timeline_start=a, timeline_end=b,
                clip_path=a_clip.path, clip_name=a_clip.name,
                clip_fps_rational=a_clip.fps_rational, clip_frame_count=a_clip.frame_count,
                source_in=s_in,
                source_out=s_in + length, speed=1.0,
                fit=choose_fit(a_clip, width, height, mismatch_fit),
                clip_width=a_clip.width, clip_height=a_clip.height,
                slot_motion=bp.shots[shot_pos[shot]].motion_energy,
                clip_motion=a_clip.motion_energy,
                reason="A-roll (speaker), continuous; cuts follow the reference's jump cuts",
            ))
        broll = [c for k, c in enumerate(clips) if k != a_idx]
        if not broll:
            warnings.append("talking-head mode: only one clip, so no B-roll inserts")
        else:
            picker = _Picker(broll, seed)
            max_len = round(config.BROLL_MAX_S * tl_fps)
            previous: list[int] = []
            for i, (shot, a, b) in enumerate(slots):
                if i % config.BROLL_EVERY != 1:
                    continue
                end = a + min(b - a, max_len)
                c, why = picker.pick(end - a, slot_ranks[shot_pos[shot]], tl_fps, previous)
                previous = [c]
                inserts.append(place(len(inserts), picker, c, a, end, "b-roll", "V2",
                                     "B-roll insert at a cut point; " + why, shot))
            warnings += picker.warnings(len(inserts))
    else:
        picker = _Picker(clips, seed)
        # The best moments go where they are seen longest: the opening, then long slots first.
        chosen: dict[int, int] = {}
        for i in sorted(range(len(slots)), key=lambda k: (k > 0, slots[k][1] - slots[k][2], k)):
            shot, a, b = slots[i]
            beside = [chosen[k] for k in (i - 1, i + 1) if k in chosen]
            c, why = picker.pick(b - a, slot_ranks[shot_pos[shot]], tl_fps, beside)
            chosen[i] = c
            placements.append(place(i, picker, c, a, b, "slot", "V1", why, shot))
        placements.sort(key=lambda p: p.index)
        warnings += picker.warnings(len(slots))

    mapping = Mapping(
        job_id=job_id, mode=mode, fps_rational=bp.source.fps_rational, width=width,
        height=height, frame_count=bp.source.frame_count, seed=seed, clips_dir=clips_dir,
        snap=snap, snaps=changes, placements=placements, inserts=inserts, warnings=warnings,
    )
    check_tiling(mapping)
    return mapping


def _pick_aroll(clips: Sequence[ClipInfo], name: str | None) -> int:
    if name is None:
        return max(range(len(clips)), key=lambda k: (clips[k].duration_s, -k))
    for k, c in enumerate(clips):
        if c.name.lower() == name.lower():
            return k
    raise ClipsError(f"--aroll {name!r} is not in the clips folder.")


def check_tiling(mapping: Mapping) -> None:
    """V1 must cover [0, frame_count) exactly: no gaps, no overlaps, no empty slots."""
    pos = 0
    for p in mapping.placements:
        if p.timeline_start != pos or p.timeline_end <= p.timeline_start:
            raise ClipsError(f"internal: slot {p.index} breaks the timeline at frame {pos}")
        pos = p.timeline_end
    if pos != mapping.frame_count:
        raise ClipsError(f"internal: slots end at {pos}, timeline has {mapping.frame_count}")
