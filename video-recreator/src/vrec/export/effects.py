"""Turn a mapping plus its style into render segments that look like the Resolve timeline:
zooms, colour match, fades and transitions. The preview draws these; the Resolve script builds
the same things with Resolve's own tools."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

from vrec.export.timeline import Fade, Segment, flatten
from vrec.export.xml_fcp7 import transition_half
from vrec.models import Mapping, StylePlan


def _source_frames(frames: int, seg: Segment, fps: Fraction) -> int:
    """Clip frames used by `frames` timeline frames of this segment."""
    return round(frames * seg.clip_fps / fps * Fraction(seg.speed).limit_denominator(1000))


def _dissolve(a: Segment, b: Segment, half: int, fps: Fraction
              ) -> tuple[Segment, Segment, Segment]:
    """Cut the overlap out of two neighbours: (a, both mixed, b)."""
    keep = a.frames - half
    tail = replace(a, source_in=a.source_in + _source_frames(keep, a, fps), frames=2 * half,
                   offset=a.offset + keep, fades=())
    head = replace(b, source_in=max(0, b.source_in - _source_frames(half, b, fps)),
                   frames=2 * half, offset=b.offset - half, fades=(),
                   label=f"{b.label} (dissolve)")
    rest = replace(b, source_in=b.source_in + _source_frames(half, b, fps),
                   frames=b.frames - half, offset=b.offset + half,
                   fades=tuple(replace(f, start=f.start - half) for f in b.fades))
    return replace(a, frames=keep), replace(head, mix_from=tail), rest


def styled_segments(mapping: Mapping, style: StylePlan | None) -> list[Segment]:
    """flatten(mapping) with the style drawn in."""
    segments = flatten(mapping)
    if style is None:
        return segments
    looks = {c.index: c for c in style.clips}
    length = {p.index: p.frames for p in mapping.placements}
    out: list[Segment] = []
    for seg in segments:
        clip = looks.get(seg.placement)
        if clip is None:
            out.append(seg)
            continue
        total = length[seg.placement]
        fades: list[Fade] = []
        if clip.fade_in and seg.offset == 0:
            fades.append(Fade("in", 0, clip.fade_in))
        if clip.fade_out and seg.offset + seg.frames == total:
            fades.append(Fade("out", seg.frames - clip.fade_out, clip.fade_out))
        out.append(replace(
            seg, total=total, zoom_to=clip.zoom_to, fades=tuple(fades),
            lut=clip.lut if clip.lut and Path(clip.lut).is_file() else None))

    for t in style.transitions:
        half = transition_half(t, mapping.placements, mapping.fps)
        at = 0
        k = 0
        while k < len(out) and at < t.at_frame:
            at += out[k].frames
            k += 1
        if at != t.at_frame or half < 2 or not 0 < k < len(out):
            continue
        a, b = out[k - 1], out[k]
        if min(a.frames, b.frames) <= half or a.mix_from or b.mix_from:
            continue
        if t.kind == "dissolve":
            out[k - 1:k + 1] = _dissolve(a, b, half, mapping.fps)
            continue
        colour = "white" if t.kind == "dip-white" else "black"
        out[k - 1] = replace(a, fades=(*a.fades, Fade("out", a.frames - half, half, colour)))
        out[k] = replace(b, fades=(*b.fades, Fade("in", 0, half, colour)))
    return out


def bar_boxes(mapping: Mapping, size: tuple[int, int]) -> str:
    """ffmpeg filter that covers everything outside mapping.bars with black ("" = no bars)."""
    if mapping.bars is None:
        return ""
    w, h = size
    sx, sy = w / mapping.width, h / mapping.height
    b = mapping.bars
    x0, y0 = round(b.x * sx), round(b.y * sy)
    x1, y1 = round((b.x + b.width) * sx), round((b.y + b.height) * sy)
    boxes: Sequence[tuple[int, int, int, int]] = (
        (0, 0, w, y0), (0, y1, w, h - y1), (0, 0, x0, h), (x1, 0, w - x1, h))
    return ",".join(f"drawbox=x={x}:y={y}:w={bw}:h={bh}:color=black:t=fill"
                    for x, y, bw, bh in boxes if bw > 0 and bh > 0)
