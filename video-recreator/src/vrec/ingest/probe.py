"""ffprobe wrapper: exact fps, display size after rotation, frame count, audio."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from vrec import config
from vrec.errors import ProbeError
from vrec.models import Chapter, ProbeResult
from vrec.timeutil import as_pair, parse_rational
from vrec.tools import require_tool, run


def ffprobe_json(path: Path) -> dict[str, Any]:
    ffprobe = require_tool("ffprobe")
    proc = run(
        [ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
         "-show_chapters",
         str(path)]
    )
    if proc.returncode != 0:
        raise ProbeError(f"ffprobe could not read {path.name}: {proc.stderr.strip()[:300]}")
    data: dict[str, Any] = json.loads(proc.stdout or "{}")
    return data


def _rotation(stream: dict[str, Any]) -> int:
    raw: float | None = None
    for side in stream.get("side_data_list", []) or []:
        if "rotation" in side:
            raw = float(side["rotation"])
            break
    if raw is None:
        tag = (stream.get("tags") or {}).get("rotate")
        if tag is not None:
            raw = float(tag)
    if raw is None:
        return 0
    return int(round(raw)) % 360 // 90 * 90


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def probe(path: Path) -> ProbeResult:
    if not path.is_file():
        raise ProbeError(f"File not found: {path}")
    data = ffprobe_json(path)
    streams: list[dict[str, Any]] = data.get("streams", [])
    fmt: dict[str, Any] = data.get("format", {})

    video = next(
        (s for s in streams
         if s.get("codec_type") == "video"
         and not (s.get("disposition") or {}).get("attached_pic")),
        None,
    )
    if video is None:
        raise ProbeError(f"{path.name} has no video stream.")
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)

    r_fps = parse_rational(video.get("r_frame_rate"))
    avg_fps = parse_rational(video.get("avg_frame_rate"))
    if r_fps <= 0:
        r_fps = avg_fps
    if r_fps <= 0:
        raise ProbeError(f"Could not determine the frame rate of {path.name}.")
    if avg_fps <= 0:
        avg_fps = r_fps
    is_vfr = abs(float(r_fps - avg_fps)) / float(r_fps) > config.VFR_TOLERANCE

    duration = float(video.get("duration") or fmt.get("duration") or 0.0)
    nb_frames = _int(video.get("nb_frames"))
    frame_count = nb_frames if nb_frames else round(duration * float(avg_fps))

    coded_w = int(video.get("width", 0))
    coded_h = int(video.get("height", 0))
    rotation = _rotation(video)
    width, height = (coded_h, coded_w) if rotation in (90, 270) else (coded_w, coded_h)

    return ProbeResult(
        path=str(path),
        container=str(fmt.get("format_name", "")),
        duration_s=duration,
        video_codec=str(video.get("codec_name", "")),
        pix_fmt=video.get("pix_fmt"),
        coded_width=coded_w,
        coded_height=coded_h,
        rotation=rotation,
        width=width,
        height=height,
        fps_rational=as_pair(r_fps),
        avg_fps_rational=as_pair(avg_fps),
        is_vfr=is_vfr,
        frame_count=frame_count,
        has_audio=audio is not None,
        audio_codec=audio.get("codec_name") if audio else None,
        audio_sample_rate=_int(audio.get("sample_rate")) if audio else None,
        chapters=parse_chapters(data.get("chapters") or []),
    )


_YTDLP_UNTITLED = re.compile(r"^<Untitled Chapter \d+>$")


def _float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_chapters(raw: list[dict[str, Any]]) -> list[Chapter]:
    """ffprobe or yt-dlp chapter dicts -> sorted Chapter list.

    A missing end runs to the next chapter (or the end of the video). yt-dlp fills a gap
    before the first chapter with an '<Untitled Chapter 1>' placeholder; that one is dropped
    so the gap becomes an untitled section, and other placeholders get 'Chapter N'."""
    items = sorted((ch for ch in raw if _float(ch.get("start_time", 0.0)) is not None),
                   key=lambda ch: _float(ch.get("start_time", 0.0)) or 0.0)
    out: list[Chapter] = []
    for i, ch in enumerate(items):
        start = _float(ch.get("start_time", 0.0)) or 0.0
        end = _float(ch.get("end_time"))
        if end is None:
            nxt = _float(items[i + 1].get("start_time")) if i + 1 < len(items) else None
            end = nxt if nxt is not None else float("inf")
        raw_title = (ch.get("tags") or {}).get("title") or ch.get("title")
        placeholder = bool(raw_title and _YTDLP_UNTITLED.match(str(raw_title).strip()))
        if placeholder and i == 0 and start == 0.0 and len(items) > 1:
            continue
        title = str(raw_title).strip() if raw_title and not placeholder else f"Chapter {i + 1}"
        if end > start:
            out.append(Chapter(start_s=start, end_s=end, title=title))
    return out


def shift_chapters(chapters: list[Chapter], section: tuple[float, float] | None,
                   duration: float, min_len: float = 1.0) -> list[Chapter]:
    """Move chapters into source.mp4 time when only a section was kept, clip them to the
    video, and drop slivers shorter than min_len seconds."""
    offset = section[0] if section else 0.0
    out: list[Chapter] = []
    for c in chapters:
        start = max(0.0, c.start_s - offset)
        end = min(duration, c.end_s - offset)
        if end - start >= min_len:
            out.append(Chapter(start_s=round(start, 3), end_s=round(end, 3), title=c.title))
    return out
