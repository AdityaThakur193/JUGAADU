"""Build small Blueprint / ClipInfo objects in memory for mapper and exporter unit tests."""

from __future__ import annotations

from fractions import Fraction

from vrec.analyze.shots import build_shots
from vrec.models import (
    AudioAnalysis,
    Blueprint,
    CaptionLine,
    ClipInfo,
    Energy,
    ModeInfo,
    NormalizeReport,
    Platform,
    ProbeResult,
    SourceInfo,
    Stats,
    VideoMode,
)
from vrec.timeutil import frames_to_seconds


def make_bp(cuts: list[int], total: int, fps: Fraction = Fraction(30),
            beats: list[int] | None = None, motions: list[float] | None = None,
            mode: VideoMode = VideoMode.MUSIC_EDIT, size: tuple[int, int] = (720, 1280),
            captions: list[CaptionLine] | None = None) -> Blueprint:
    shots = build_shots(cuts, total, fps)
    if motions:
        shots = [s.model_copy(update={"motion_energy": m}) for s, m in zip(shots, motions,
                                                                             strict=False)]
    pair = (fps.numerator, fps.denominator)
    w, h = size
    dur = frames_to_seconds(total, fps)
    probe = ProbeResult(path="source.mp4", container="mp4", duration_s=dur, video_codec="h264",
                        pix_fmt="yuv420p", coded_width=w, coded_height=h, rotation=0, width=w,
                        height=h, fps_rational=pair, avg_fps_rational=pair, is_vfr=False,
                        frame_count=total, has_audio=beats is not None, audio_codec="aac",
                        audio_sample_rate=48000)
    source = SourceInfo(platform=Platform.LOCAL, url=None, title="t", uploader=None,
                        fps_rational=pair, width=w, height=h, aspect="9:16", duration_s=dur,
                        frame_count=total, has_audio=beats is not None,
                        normalization=NormalizeReport(action="copy", reasons=[],
                                                      target_fps_rational=pair, original=probe))
    audio = None
    if beats is not None:
        beats_s = [frames_to_seconds(b, fps) for b in beats]
        audio = AudioAnalysis(bpm=120.0, beats_s=beats_s, beats_frame=list(beats),
                              downbeats_s=beats_s[::4], onsets_s=[],
                              energy=Energy(hop_s=0.05, values=[0.5]), beat_strength=2.0)
    return Blueprint(
        source=source,
        mode=ModeInfo(value=mode, detected=mode, speech_share=0.0, reason="test"),
        audio=audio, shots=shots, words=[], caption_lines=captions or [], sections=[],
        stats=Stats(shot_count=len(shots), avg_shot_s=1.0, cuts_per_min=10.0,
                    cuts_on_beat_pct=None),
    )


def make_clipinfo(name: str, frames: int, fps: Fraction = Fraction(30), motion: float = 0.01,
                  size: tuple[int, int] = (720, 1280), curve: list[float] | None = None
                  ) -> ClipInfo:
    w, h = size
    return ClipInfo(
        path=f"C:/clips/{name}", name=name, size_bytes=1, mtime_ns=1,
        fps_rational=(fps.numerator, fps.denominator), frame_count=frames,
        duration_s=float(Fraction(frames) / fps), width=w, height=h, aspect="9:16",
        has_audio=False, motion_energy=motion, motion=curve or [motion] * frames,
    )
