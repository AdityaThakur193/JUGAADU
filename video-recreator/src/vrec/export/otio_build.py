"""Internal Timeline -> OpenTimelineIO timeline (used by the Resolve XML exporter)."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path
from typing import Any

import opentimelineio as otio

from vrec import config
from vrec.export.timeline import Timeline, source_in_timeline_frames
from vrec.models import Placement

RT = otio.opentime.RationalTime
TR = otio.opentime.TimeRange


def rt(frames: float, fps: Fraction) -> otio.opentime.RationalTime:
    return RT(frames, float(fps))


def clip_display_name(p: Placement) -> str:
    return f"{p.index + 1:03d} {p.clip_name}"


def file_rate(fps: Fraction) -> Fraction:
    """The clip's rate as timecode can express it. Phone and WhatsApp files have others (24.08,
    59, 120 in slow motion): those become the nearest standard rate here, and
    xml_fcp7.postprocess writes the real one back for whole rates."""
    return min((Fraction(*r) for r in config.STANDARD_RATES), key=lambda r: abs(r - fps))


def _clip(p: Placement, fps: Fraction, prefix: str = "") -> otio.schema.Clip:
    own = Fraction(*p.clip_fps_rational)
    cfps = file_rate(own)
    ref = otio.schema.ExternalReference(
        target_url=otio.url_utils.url_from_filepath(Path(p.clip_path).as_posix()),
        available_range=TR(rt(0, cfps), rt(round(p.clip_frame_count * cfps / own), cfps)),
    )
    meta: dict[str, Any] = {"vrec": {
        "role": p.role, "shot_index": p.shot_index, "source_in_clip_frames": p.source_in,
        "source_out_clip_frames": p.source_out, "speed": p.speed, "fit": p.fit.value,
        "reason": p.reason,
    }}
    clip = otio.schema.Clip(
        name=prefix + clip_display_name(p),
        media_reference=ref,
        # One rate for everything: in/out in timeline frames, duration = slot length.
        source_range=TR(rt(source_in_timeline_frames(p, fps), fps), rt(p.frames, fps)),
        metadata=meta,
    )
    if p.speed != 1.0:
        clip.effects.append(otio.schema.LinearTimeWarp(time_scalar=p.speed))
    return clip


def _gap(frames: int, fps: Fraction) -> otio.schema.Gap:
    return otio.schema.Gap(source_range=TR(rt(0, fps), rt(frames, fps)))


def to_otio(tl: Timeline) -> otio.schema.Timeline:
    fps = tl.fps
    timeline = otio.schema.Timeline(name=tl.name, global_start_time=rt(0, fps))
    timeline.metadata["vrec"] = {"width": tl.width, "height": tl.height,
                                 "fps_rational": [fps.numerator, fps.denominator]}

    v1 = otio.schema.Track(name="V1", kind=otio.schema.TrackKind.Video)
    for p in tl.v1:
        v1.append(_clip(p, fps))
    tracks = [v1]

    if tl.v2:
        v2 = otio.schema.Track(name="V2 B-roll", kind=otio.schema.TrackKind.Video)
        pos = 0
        for p in sorted(tl.v2, key=lambda x: x.timeline_start):
            if p.timeline_start > pos:
                v2.append(_gap(p.timeline_start - pos, fps))
            v2.append(_clip(p, fps, prefix="B-roll "))
            pos = p.timeline_end
        if pos < tl.frame_count:
            v2.append(_gap(tl.frame_count - pos, fps))
        tracks.append(v2)

    if tl.bars_path is not None:
        bars = otio.schema.Track(name="Black bars", kind=otio.schema.TrackKind.Video)
        whole = TR(rt(0, fps), rt(tl.frame_count, fps))
        bars.append(otio.schema.Clip(
            name="black bars", source_range=whole,
            media_reference=otio.schema.ExternalReference(
                target_url=otio.url_utils.url_from_filepath(tl.bars_path.as_posix()),
                available_range=whole)))
        tracks.append(bars)

    titles = otio.schema.Track(name=f"{tl.titles_track} titles", kind=otio.schema.TrackKind.Video)
    titles.append(_gap(tl.frame_count, fps))
    tracks.append(titles)

    if tl.audio_path is not None:
        a1 = otio.schema.Track(name="A1", kind=otio.schema.TrackKind.Audio)
        a1.append(otio.schema.Clip(
            name="reference audio",
            media_reference=otio.schema.ExternalReference(
                target_url=otio.url_utils.url_from_filepath(tl.audio_path.as_posix()),
                available_range=TR(rt(0, fps), rt(tl.frame_count, fps)),
            ),
            source_range=TR(rt(0, fps), rt(tl.frame_count, fps)),
        ))
        tracks.append(a1)

    timeline.tracks.extend(tracks)
    for m in tl.markers:
        timeline.tracks.markers.append(otio.schema.Marker(
            name=m.name, marked_range=TR(rt(m.frame, fps), rt(0, fps)), color=m.color,
            metadata={"vrec": {"comment": m.comment}},
        ))
    return timeline
