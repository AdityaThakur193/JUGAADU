"""Shared timeline facts for every exporter: markers, captions, beat list, flattened video.

The Resolve XML is built from `build_timeline`, the preview from `flatten`.
"""

from __future__ import annotations

import csv
import math
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from vrec.models import (
    Blueprint,
    CaptionLine,
    FitMode,
    Mapping,
    Placement,
    StylePlan,
)
from vrec.timeutil import frames_to_seconds, seconds_to_frames


@dataclass(frozen=True)
class Marker:
    frame: int
    name: str  # "B", "DB", or "S: <section label>"
    color: str  # OTIO marker colour name
    comment: str = ""


@dataclass(frozen=True)
class Timeline:
    name: str
    fps: Fraction
    width: int
    height: int
    frame_count: int
    v1: list[Placement]
    v2: list[Placement]
    audio_path: Path | None  # source.mp4 (the reference audio), or None if silent
    markers: list[Marker]
    captions: list[CaptionLine]
    titles_track: str  # name of the empty track left for titles
    bars_path: Path | None = None  # transparent video with the reference's black bars


def build_markers(bp: Blueprint, frame_count: int) -> list[Marker]:
    fps = Fraction(*bp.source.fps_rational)
    markers: list[Marker] = []
    if bp.audio is not None:
        downbeats = {seconds_to_frames(t, fps) for t in bp.audio.downbeats_s}
        for n, t in enumerate(bp.audio.beats_s):
            f = seconds_to_frames(t, fps)
            if 0 <= f < frame_count:
                db = f in downbeats
                markers.append(Marker(f, "DB" if db else "B", "RED" if db else "BLUE",
                                      f"beat {n + 1}" + (" (downbeat)" if db else "")))
    for k, sec in enumerate(bp.sections):
        f = seconds_to_frames(sec.start_s, fps)
        if 0 <= f < frame_count:
            markers.append(Marker(f, f"S{k + 1}: {sec.label}", "GREEN",
                                  f"section {k + 1}, avg shot {sec.avg_shot_s:.2f}s"))
    markers.sort(key=lambda m: (m.frame, m.name))
    # Editors (Resolve) keep one marker per frame: merge markers that share a frame.
    merged: list[Marker] = []
    for m in markers:
        if merged and merged[-1].frame == m.frame:
            prev = merged[-1]
            merged[-1] = Marker(m.frame, f"{prev.name} / {m.name}",
                                "GREEN" if "GREEN" in (prev.color, m.color) else prev.color,
                                f"{prev.comment}; {m.comment}")
        else:
            merged.append(m)
    return merged


def apply_style_speed(p: Placement, speed: float) -> Placement:
    """Slow a placement down (never speed it up): it then uses fewer source frames."""
    if speed >= p.speed:
        return p
    used = p.source_out - p.source_in
    new_out = p.source_in + max(1, math.ceil(used * speed / p.speed))
    return p.model_copy(update={"speed": round(speed, 4),
                                "source_out": min(p.source_out, new_out),
                                "reason": p.reason + f"; slowed to {speed:.2f}x like the "
                                          "reference (estimate)"})


def apply_style_speeds(mapping: Mapping, style: StylePlan | None) -> Mapping:
    """The mapping with the style's slow motion applied (what every exporter gets)."""
    if style is None:
        return mapping
    speeds = {c.index: c.speed for c in style.clips}
    return mapping.model_copy(update={"placements": [
        apply_style_speed(p, speeds.get(p.index, 1.0)) for p in mapping.placements]})


def build_timeline(bp: Blueprint, mapping: Mapping, job_dir: Path,
                   bars_path: Path | None = None) -> Timeline:
    source = (job_dir / bp.source.path).resolve()
    return Timeline(
        name=f"vrec {mapping.job_id}",
        fps=mapping.fps,
        width=mapping.width,
        height=mapping.height,
        frame_count=mapping.frame_count,
        v1=list(mapping.placements),
        v2=list(mapping.inserts),
        audio_path=source if bp.source.has_audio else None,
        markers=build_markers(bp, mapping.frame_count),
        captions=list(bp.caption_lines),
        titles_track=f"V{2 + bool(mapping.inserts) + (bars_path is not None)}",
        bars_path=bars_path,
    )


def source_in_timeline_frames(p: Placement, fps: Fraction) -> int:
    """A clip's in point expressed in timeline frames (used by formats that want one rate)."""
    return round(Fraction(p.source_in) * fps / Fraction(*p.clip_fps_rational))


# --- side files -----------------------------------------------------------------------


def _srt_time(seconds: float) -> str:
    ms = max(0, round(seconds * 1000))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_srt(lines: list[CaptionLine], path: Path) -> Path:
    blocks = [
        f"{i}\n{_srt_time(line.start_s)} --> {_srt_time(line.end_s)}\n{line.text}\n"
        for i, line in enumerate(lines, 1)
    ]
    # utf-8 with BOM: some Windows tools mis-read Devanagari without it.
    path.write_text("\n".join(blocks), encoding="utf-8-sig")
    return path


def write_beats_csv(bp: Blueprint, path: Path) -> Path:
    fps = Fraction(*bp.source.fps_rational)
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["beat", "time_s", "frame", "timecode", "downbeat"])
        if bp.audio is not None:
            downs = set(bp.audio.downbeats_s)
            for n, t in enumerate(bp.audio.beats_s, 1):
                f = seconds_to_frames(t, fps)
                w.writerow([n, f"{t:.3f}", f, timecode(f, fps), "yes" if t in downs else ""])
    return path


def timecode(frame: int, fps: Fraction) -> str:
    """Non-drop-frame HH:MM:SS:FF on the nominal (rounded) rate, like editors display."""
    base = round(fps)
    ff = frame % base
    total_s = frame // base
    return f"{total_s // 3600:02d}:{total_s // 60 % 60:02d}:{total_s % 60:02d}:{ff:02d}"


# --- flattened video (for renders) -----------------------------------------------------


@dataclass(frozen=True)
class Fade:
    kind: str  # "in" or "out"
    start: int  # first frame, counted from the start of the segment
    frames: int
    colour: str = "black"


@dataclass(frozen=True)
class Segment:
    """One piece of the final picture, in timeline order."""

    clip_path: str
    clip_fps: Fraction
    source_in: int  # clip frames
    frames: int  # timeline frames to output
    speed: float
    fit: FitMode
    label: str
    placement: int = -1  # V1 placement it belongs to; -1 = a B-roll insert
    offset: int = 0  # timeline frames into that placement
    # the style (see export/effects.py); the defaults draw the plain clip
    total: int = 0  # length of the placement, which a zoom is spread over
    zoom_to: float = 1.0
    lut: str | None = None
    fades: tuple[Fade, ...] = ()
    mix_from: Segment | None = None  # dissolve: this segment fades in over that one


def flatten(mapping: Mapping) -> list[Segment]:
    """V1 slots with any V2 insert replacing the start of its slot (inserts always start on a
    slot boundary and are no longer than the slot)."""
    fps = mapping.fps
    by_start = {p.timeline_start: p for p in mapping.inserts}
    out: list[Segment] = []
    for p in mapping.placements:
        ins = by_start.get(p.timeline_start)
        cfps = Fraction(*p.clip_fps_rational)
        if ins is not None and ins.timeline_end <= p.timeline_end:
            out.append(Segment(ins.clip_path, Fraction(*ins.clip_fps_rational), ins.source_in,
                               ins.frames, ins.speed, ins.fit, f"insert {ins.index}"))
            rest = p.timeline_end - ins.timeline_end
            if rest > 0:
                skip = round(Fraction(ins.frames) * cfps / fps)
                out.append(Segment(p.clip_path, cfps, p.source_in + skip, rest, p.speed, p.fit,
                                   f"slot {p.index} (after insert)", p.index, ins.frames))
        else:
            out.append(Segment(p.clip_path, cfps, p.source_in, p.frames, p.speed, p.fit,
                               f"slot {p.index}", p.index))
    return out


def seconds(frames: int, fps: Fraction) -> float:
    return frames_to_seconds(frames, fps)


def reference_hints(bp: Blueprint, mapping: Mapping, max_rows: int = 20) -> str:
    """Markdown: what the reference seems to do that vrec doesn't rebuild (estimates)."""
    fps = mapping.fps
    by_shot = {s.index: s for s in bp.shots}
    rows: list[str] = []
    for p in mapping.placements:
        shot = by_shot.get(p.shot_index) if p.shot_index is not None else None
        if shot and p.speed <= shot.speed_estimate.value < 1.0 and p.role != "reference":
            continue  # already slowed like the reference
        if shot and shot.speed_estimate.confidence != "none" and shot.speed_estimate.note:
            rows.append(f"- slot {p.index + 1:03d} at {timecode(p.timeline_start, fps)} "
                        f"({shot.speed_estimate.confidence}): {shot.speed_estimate.note}")
    cs = bp.caption_style
    if not rows and cs is None:
        return ""
    out = ["", "## Reference hints (estimates, not rebuilt)", ""]
    if cs is not None:
        out.append(f"- On-screen text sits in the {cs.position} of the frame (centre at "
                   f"{cs.y_center_frac:.0%} down, one line about {cs.line_height_frac:.1%} of "
                   f"the frame height, {cs.tone} text; {cs.confidence} confidence).")
    if rows:
        out.append("- Speed: the reference may retime these shots. Recreate by hand if you "
                   "want the same feel:")
        out += ["  " + r for r in rows[:max_rows]]
        if len(rows) > max_rows:
            out.append(f"  - ... and {len(rows) - max_rows} more (see blueprint.json)")
    return "\n".join(out) + "\n"
