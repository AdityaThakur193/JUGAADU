"""Make one editor-friendly source.mp4: CFR, no rotation flag, H.264/yuv420p + AAC.

Stream-copies when the input is already clean; otherwise re-encodes and records why.
"""

from __future__ import annotations

import os
from fractions import Fraction
from pathlib import Path
from typing import Literal

from vrec import config
from vrec.errors import NormalizeError
from vrec.models import NormalizeReport, ProbeResult
from vrec.timeutil import as_pair, snap_fps
from vrec.tools import require_tool, run

_MP4_FAMILY = ("mov", "mp4", "m4a", "3gp", "3g2", "mj2")


def _fps_str(fps: Fraction) -> str:
    return f"{fps.numerator}/{fps.denominator}"


def plan(p: ProbeResult, section: tuple[float, float] | None = None) -> NormalizeReport:
    """Decide copy / audio-only / transcode, with human-readable reasons."""
    reasons: list[str] = []
    target = snap_fps(Fraction(*p.avg_fps_rational)) if p.is_vfr else p.fps

    video_ok = True
    if p.is_vfr:
        video_ok = False
        reasons.append(
            f"variable frame rate (r={_fps_str(p.fps)}, avg={p.avg_fps_rational[0]}/"
            f"{p.avg_fps_rational[1]}) -> constant {float(target):.3f} fps"
        )
    if p.rotation:
        video_ok = False
        reasons.append(f"rotation flag {p.rotation} deg -> baked into the pixels")
    if p.video_codec not in config.COPY_VIDEO_CODECS:
        video_ok = False
        reasons.append(f"video codec '{p.video_codec}' -> h264")
    if p.pix_fmt not in config.COPY_PIX_FMTS:
        video_ok = False
        reasons.append(f"pixel format '{p.pix_fmt}' -> yuv420p")
    if section is not None:
        video_ok = False
        reasons.append(f"trimming to section {section[0]:.2f}-{section[1]:.2f}s (frame-accurate)")

    audio_ok = (not p.has_audio) or p.audio_codec in config.COPY_AUDIO_CODECS
    if not audio_ok:
        reasons.append(f"audio codec '{p.audio_codec}' -> aac")

    container_ok = any(name in _MP4_FAMILY for name in p.container.split(","))
    if not container_ok and video_ok and audio_ok:
        reasons.append(f"container '{p.container}' -> mp4 (remux)")

    action: Literal["copy", "audio-only", "transcode"]
    if not video_ok:
        action = "transcode"
    elif not audio_ok:
        action = "audio-only"
    else:
        action = "copy"
    return NormalizeReport(
        action=action, reasons=reasons, target_fps_rational=as_pair(target), original=p
    )


def build_command(
    src: Path, dst: Path, report: NormalizeReport, section: tuple[float, float] | None
) -> list[str]:
    ffmpeg = require_tool("ffmpeg")
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
    if section is not None:
        # Input seeking + re-encode = frame accurate.
        cmd += ["-ss", f"{section[0]:.6f}", "-to", f"{section[1]:.6f}"]
    cmd += ["-i", str(src), "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn",
            "-map_metadata", "-1"]

    if report.action == "transcode":
        fps = Fraction(*report.target_fps_rational)
        cmd += [
            "-c:v", "libx264", "-preset", config.X264_PRESET, "-crf", str(config.X264_CRF),
            "-pix_fmt", "yuv420p", "-fps_mode", "cfr", "-r", _fps_str(fps),
        ]
    else:
        cmd += ["-c:v", "copy"]

    if report.original.has_audio:
        if report.action == "copy":
            cmd += ["-c:a", "copy"]
        else:
            cmd += ["-c:a", "aac", "-b:a", config.AUDIO_BITRATE,
                    "-ar", str(config.AUDIO_SAMPLE_RATE)]
    cmd += ["-movflags", "+faststart", str(dst)]
    return cmd


def normalize(
    src: Path, dst: Path, p: ProbeResult, section: tuple[float, float] | None = None
) -> NormalizeReport:
    report = plan(p, section)
    tmp = dst.with_name(dst.stem + ".partial.mp4")
    proc = run(build_command(src, tmp, report, section))
    if proc.returncode != 0 or not tmp.is_file():
        tmp.unlink(missing_ok=True)
        raise NormalizeError(
            f"ffmpeg failed while normalizing {src.name}: {proc.stderr.strip()[-400:]}"
        )
    os.replace(tmp, dst)
    return report
