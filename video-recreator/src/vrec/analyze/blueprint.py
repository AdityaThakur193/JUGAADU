"""Combine audio, shots and speech into blueprint.json (pure functions, no I/O except save/load)."""

from __future__ import annotations

import bisect
import os
from collections.abc import Sequence
from fractions import Fraction
from pathlib import Path

from vrec import config
from vrec.analyze.mode import detect_mode
from vrec.analyze.speech import group_caption_lines, speech_share
from vrec.models import (
    AudioAnalysis,
    Blueprint,
    Chapter,
    ModeInfo,
    Section,
    Shot,
    SourceInfo,
    Speech,
    Stats,
    VideoMode,
    Word,
)
from vrec.timeutil import frames_to_seconds


def annotate_beats(shots: Sequence[Shot], beats_frame: Sequence[int], fps: Fraction,
                   tolerance: int = config.ON_BEAT_FRAMES) -> list[Shot]:
    """For each shot, find the beat nearest to the cut that ends it."""
    if not beats_frame:
        return list(shots)
    beats = sorted(beats_frame)
    out: list[Shot] = []
    for shot in shots:
        cut = shot.end_frame
        i = bisect.bisect_left(beats, cut)
        candidates = [beats[j] for j in (i - 1, i) if 0 <= j < len(beats)]
        nearest = min(candidates, key=lambda b: abs(b - cut))
        offset_frames = cut - nearest
        out.append(shot.model_copy(update={
            "nearest_beat_s": round(frames_to_seconds(nearest, fps), 4),
            "beat_offset_ms": round(frames_to_seconds(offset_frames, fps) * 1000, 1),
            "on_beat": abs(offset_frames) <= tolerance,
        }))
    return out


def compute_stats(shots: Sequence[Shot], duration_s: float, has_beats: bool) -> Stats:
    cuts = list(shots[:-1])  # the last shot ends at the end of the video, not at a cut
    avg = duration_s / len(shots) if shots else 0.0
    per_min = len(cuts) / (duration_s / 60) if duration_s > 0 else 0.0
    on_beat = (round(100 * sum(s.on_beat for s in cuts) / len(cuts), 1)
               if has_beats and cuts else None)
    return Stats(shot_count=len(shots), avg_shot_s=round(avg, 3), cuts_per_min=round(per_min, 2),
                 cuts_on_beat_pct=on_beat)


def _label(energy: float, avg_shot_s: float) -> str:
    level = ("low" if energy <= config.ENERGY_LOW_MAX
             else "high" if energy >= config.ENERGY_HIGH_MIN else "medium")
    pace = ("fast" if avg_shot_s <= config.PACING_FAST_MAX_S
            else "slow" if avg_shot_s >= config.PACING_SLOW_MIN_S else "medium")
    return f"{level} energy, {pace} cuts"


def _changed(a: float, b: float, min_delta: float) -> bool:
    delta = abs(a - b)
    return delta >= min_delta and delta / max(a, b, 1e-6) > config.SECTION_CHANGE


def _window_stats(start: float, end: float, cut_times_s: Sequence[float],
                  energy: Sequence[float], energy_hop_s: float) -> tuple[float, float]:
    """(mean energy, cuts per second) between start and end."""
    a = int(start / energy_hop_s)
    b = max(a + 1, int(end / energy_hop_s))
    chunk = energy[a:b]
    e = sum(chunk) / len(chunk) if chunk else 0.0
    cuts = sum(1 for t in cut_times_s if start <= t < end)
    return e, cuts / max(end - start, 1e-6)


def detect_boundaries(duration_s: float, cut_times_s: Sequence[float],
                      energy: Sequence[float], energy_hop_s: float) -> list[float]:
    """Internal section boundaries where energy or pacing changes (fixed windows, merged)."""
    win = config.SECTION_WINDOW_S
    n_win = max(1, int(-(-duration_s // win)))
    windows: list[tuple[float, float, float, float]] = []  # start, end, energy, cut_rate
    for k in range(n_win):
        start, end = k * win, min(duration_s, (k + 1) * win)
        windows.append((start, end, *_window_stats(start, end, cut_times_s, energy,
                                                   energy_hop_s)))
    groups: list[list[tuple[float, float, float, float]]] = [[windows[0]]]
    for w in windows[1:]:
        cur = groups[-1]
        cur_e = sum(x[2] for x in cur) / len(cur)
        cur_r = sum(x[3] for x in cur) / len(cur)
        long_enough = cur[-1][1] - cur[0][0] >= config.SECTION_MIN_S
        if long_enough and (_changed(w[2], cur_e, config.SECTION_MIN_ENERGY_DELTA)
                            or _changed(w[3], cur_r, config.SECTION_MIN_CUT_RATE_DELTA)):
            groups.append([w])
        else:
            cur.append(w)
    if len(groups) > 1 and groups[-1][-1][1] - groups[-1][0][0] < config.SECTION_MIN_S:
        groups[-2].extend(groups.pop())
    return [g[0][0] for g in groups[1:]]


def speech_pauses(words: Sequence[Word], min_gap_s: float = config.SECTION_PAUSE_S
                  ) -> list[tuple[float, float]]:
    """(start, end) of silences between consecutive words that last at least min_gap_s."""
    ws = sorted(words, key=lambda w: w.start_s)
    return [(a.end_s, b.start_s) for a, b in zip(ws, ws[1:], strict=False)
            if b.start_s - a.end_s >= min_gap_s]


def snap_boundaries(bounds: Sequence[float], duration_s: float, cut_times_s: Sequence[float],
                    words: Sequence[Word], window_s: float = config.SECTION_SNAP_S
                    ) -> list[float]:
    """Move each boundary to a nearby natural break so a section doesn't start mid-sentence
    or mid-shot. Preference: a cut inside a speech pause, then the middle of a speech pause,
    then a cut that isn't inside a word. Boundaries with nothing nearby stay put. Boundaries
    stay in order and every section stays at least SECTION_MIN_S / 2 long, so snapping can
    shorten a section by up to 2 * SECTION_SNAP_S."""
    pauses = speech_pauses(words)
    spans = [(w.start_s, w.end_s) for w in words]

    def inside_word(t: float) -> bool:
        return any(a < t < b for a, b in spans)

    out: list[float] = []
    for b in bounds:
        near_cuts = [c for c in cut_times_s if abs(c - b) <= window_s]
        cut_in_pause = [c for c in near_cuts if any(a <= c <= z for a, z in pauses)]
        pause_mids = [(a + z) / 2 for a, z in pauses if abs((a + z) / 2 - b) <= window_s]
        clean_cuts = [c for c in near_cuts if not inside_word(c)]
        choice = b
        for options in (cut_in_pause, pause_mids, clean_cuts):
            if options:
                choice = min(options, key=lambda t: abs(t - b))
                break
        prev = out[-1] if out else 0.0
        half = config.SECTION_MIN_S / 2
        if choice - prev < half or duration_s - choice < half:
            choice = b
        out.append(round(choice, 3))
    return out


def _sections_from_bounds(bounds: Sequence[float], duration_s: float,
                          cut_times_s: Sequence[float], energy: Sequence[float],
                          energy_hop_s: float, titles: Sequence[str | None] = ()
                          ) -> list[Section]:
    edges = [0.0, *bounds, duration_s]
    sections: list[Section] = []
    for k, (start, end) in enumerate(zip(edges[:-1], edges[1:], strict=True)):
        e, _rate = _window_stats(start, end, cut_times_s, energy, energy_hop_s)
        n_cuts = sum(1 for t in cut_times_s if start < t < end)
        avg_shot = (end - start) / (n_cuts + 1)
        desc = _label(e, avg_shot)
        title = titles[k] if k < len(titles) else None
        sections.append(Section(start_s=round(start, 3), end_s=round(end, 3),
                                label=f"{title} ({desc})" if title else desc,
                                title=title,
                                source="chapters" if any(titles) else "detected",
                                avg_shot_s=round(avg_shot, 3), avg_energy=round(e, 3)))
    return sections


def chapter_bounds(chapters: Sequence[Chapter], duration_s: float
                   ) -> tuple[list[float], list[str | None]]:
    """Chapters -> contiguous boundaries + titles. A gap before the first chapter or after
    the last one becomes an untitled section; a gap between chapters joins the chapter
    before it. No section is shorter than CHAPTER_MIN_S (tiny ones merge into a neighbour)."""
    gap = config.CHAPTER_MIN_S
    chs = [c for c in sorted(chapters, key=lambda c: c.start_s)
           if c.start_s < duration_s - gap]
    if not chs:
        return [], [None]
    bounds: list[float] = []
    titles: list[str | None] = []
    if chs[0].start_s >= gap:
        titles.append(None)
        bounds.append(chs[0].start_s)
    titles.append(chs[0].title)
    for c in chs[1:]:
        if c.start_s - (bounds[-1] if bounds else 0.0) >= gap:
            bounds.append(c.start_s)
            titles.append(c.title)
    last_end = max(c.end_s for c in chs)
    if duration_s - last_end >= gap and last_end - (bounds[-1] if bounds else 0.0) >= gap:
        bounds.append(last_end)
        titles.append(None)
    return [round(b, 3) for b in bounds], titles


def compute_sections(duration_s: float, cut_times_s: Sequence[float],
                     energy: Sequence[float], energy_hop_s: float,
                     words: Sequence[Word] = (), chapters: Sequence[Chapter] = ()
                     ) -> list[Section]:
    """Sections that tile [0, duration]. Chapters (from the platform or the file) win when
    they split the video into at least two sections; otherwise split where energy or pacing
    changes and snap each split to a nearby cut or speech pause."""
    if duration_s <= 0:
        return []
    if chapters:
        bounds, titles = chapter_bounds(chapters, duration_s)
        if bounds and any(titles):  # at least two sections survived, one of them titled
            return _sections_from_bounds(bounds, duration_s, cut_times_s, energy,
                                         energy_hop_s, titles)
    bounds = detect_boundaries(duration_s, cut_times_s, energy, energy_hop_s)
    bounds = snap_boundaries(bounds, duration_s, cut_times_s, words)
    return _sections_from_bounds(bounds, duration_s, cut_times_s, energy, energy_hop_s)


def build_blueprint(source: SourceInfo, shots: Sequence[Shot], audio: AudioAnalysis | None,
                    speech: Speech | None, mode_override: VideoMode | None = None,
                    notes: Sequence[str] = (), singing: bool = False) -> Blueprint:
    fps = Fraction(*source.fps_rational)
    annotated = annotate_beats(shots, audio.beats_frame, fps) if audio else list(shots)
    stats = compute_stats(annotated, source.duration_s, has_beats=bool(audio and audio.beats_s))
    words = speech.words if speech else []
    share = speech_share(words, source.duration_s)
    detected, reason = detect_mode(source.duration_s, 0.0 if singing else share,
                                   audio.beat_strength if audio else None, stats.cuts_per_min)
    if singing:
        reason += f"; the words are sung ({share:.0%} of the video), so they count as lyrics"
    wide = source.width / max(source.height, 1) >= 1.5
    cut_times = [frames_to_seconds(s.start_frame, fps) for s in annotated[1:]]
    sections = compute_sections(source.duration_s, cut_times,
                                audio.energy.values if audio else [],
                                audio.energy.hop_s if audio else config.ENERGY_HOP_S,
                                words=words, chapters=source.chapters)
    return Blueprint(
        source=source,
        mode=ModeInfo(value=mode_override or detected, detected=detected, speech_share=share,
                      reason=reason if mode_override is None
                      else f"overridden by --mode (detected: {reason})"),
        audio=audio,
        shots=annotated,
        words=words,
        caption_lines=group_caption_lines(words, wide=wide),
        sections=sections,
        stats=stats,
        speech_language=speech.language if speech else None,
        notes=list(notes),
    )


def save_blueprint(path: Path, bp: Blueprint) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(bp.model_dump_json(indent=2), encoding="utf-8")
    os.replace(tmp, path)


def load_blueprint(path: Path) -> Blueprint:
    return Blueprint.model_validate_json(path.read_text(encoding="utf-8"))
