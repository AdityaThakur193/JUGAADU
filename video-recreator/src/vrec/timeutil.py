"""Frame/time helpers. All conversions go through Fraction to avoid 29.97 drift."""

from __future__ import annotations

from fractions import Fraction
from math import gcd

from vrec import config


def parse_rational(text: str | None) -> Fraction:
    """Parse ffprobe rationals like '30000/1001' or '25'. '0/0' and junk give 0."""
    if not text:
        return Fraction(0)
    try:
        if "/" in text:
            num, den = text.split("/", 1)
            d = int(den)
            return Fraction(int(num), d) if d else Fraction(0)
        return Fraction(text)
    except (ValueError, ZeroDivisionError):
        return Fraction(0)


def as_pair(f: Fraction) -> tuple[int, int]:
    return (f.numerator, f.denominator)


def snap_fps(fps: Fraction) -> Fraction:
    """Snap a measured fps to the nearest standard rate, else round to an integer."""
    if fps <= 0:
        raise ValueError("fps must be positive")
    best = min(config.STANDARD_FPS, key=lambda s: abs(float(s - fps)))
    if abs(float(best - fps)) / float(best) <= config.FPS_SNAP_TOLERANCE:
        return best
    return Fraction(max(1, round(fps)))


def seconds_to_frames(seconds: float, fps: Fraction) -> int:
    return round(Fraction(seconds) * fps)


def frames_to_seconds(frames: int, fps: Fraction) -> float:
    return float(Fraction(frames) / fps)


def aspect_label(width: int, height: int) -> str:
    if width <= 0 or height <= 0:
        return "unknown"
    ratio = Fraction(width, height)
    for name, value in config.ASPECT_NAMES:
        if abs(float(ratio - value)) / float(value) <= config.ASPECT_TOLERANCE:
            return name
    g = gcd(width, height)
    return f"{width // g}:{height // g}"


def parse_timecode(text: str) -> float:
    """'90', '1:30', '01:30.5', '1:02:03' -> seconds."""
    parts = text.strip().split(":")
    if not 1 <= len(parts) <= 3 or any(p == "" for p in parts):
        raise ValueError(f"bad timecode: {text!r}")
    total = 0.0
    for p in parts:
        total = total * 60 + float(p)
    if total < 0:
        raise ValueError(f"negative timecode: {text!r}")
    return total


def parse_section(text: str) -> tuple[float, float]:
    """'00:30-01:10' -> (30.0, 70.0). End must be after start."""
    if text.count("-") != 1:
        raise ValueError("section must look like START-END, e.g. 00:30-01:10")
    start_s, end_s = (parse_timecode(p) for p in text.split("-"))
    if end_s <= start_s:
        raise ValueError("section end must be after its start")
    return start_s, end_s
