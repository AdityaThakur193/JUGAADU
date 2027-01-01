"""Decide music-edit / talking-head / long-form from simple, explainable measurements."""

from __future__ import annotations

from vrec import config
from vrec.models import VideoMode


def detect_mode(duration_s: float, speech_share: float, beat_strength: float | None,
                cuts_per_min: float) -> tuple[VideoMode, str]:
    if duration_s > config.LONG_FORM_MIN_S:
        return VideoMode.LONG_FORM, (
            f"duration {duration_s:.0f}s > {config.LONG_FORM_MIN_S:.0f}s"
        )
    if (speech_share >= config.TALKING_HEAD_MIN_SPEECH
            and cuts_per_min <= config.TALKING_HEAD_MAX_CUTS_PER_MIN):
        return VideoMode.TALKING_HEAD, (
            f"speech share {speech_share:.0%} and only {cuts_per_min:.1f} cuts/min"
        )
    strong = beat_strength is not None and beat_strength >= config.STRONG_BEAT_RATIO
    if strong and speech_share < config.MUSIC_EDIT_MAX_SPEECH:
        return VideoMode.MUSIC_EDIT, (
            f"strong beat ({beat_strength:.2f}x) and low speech share ({speech_share:.0%})"
        )
    if speech_share >= config.TALKING_HEAD_MIN_SPEECH:
        return VideoMode.TALKING_HEAD, (
            f"speech share {speech_share:.0%} (fast cutting, {cuts_per_min:.1f} cuts/min)"
        )
    return VideoMode.MUSIC_EDIT, (
        f"low speech share ({speech_share:.0%}); beat strength "
        f"{'n/a' if beat_strength is None else f'{beat_strength:.2f}x'}"
    )
