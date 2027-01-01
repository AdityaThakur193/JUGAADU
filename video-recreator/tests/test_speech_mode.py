from __future__ import annotations

import pytest

from vrec.analyze.mode import detect_mode
from vrec.analyze.speech import group_caption_lines, speech_share
from vrec.models import VideoMode, Word


def _words(spec: list[tuple[str, float, float]]) -> list[Word]:
    return [Word(text=t, start_s=s, end_s=e) for t, s, e in spec]


def test_caption_lines_break_on_max_words() -> None:
    words = _words([(f"w{i}", i * 0.2, i * 0.2 + 0.18) for i in range(7)])
    lines = group_caption_lines(words)
    assert [line.text for line in lines] == ["w0 w1 w2 w3 w4", "w5 w6"]
    assert lines[0].start_s == 0.0 and lines[1].end_s == pytest.approx(1.38)


def test_caption_lines_break_on_pause() -> None:
    words = _words([("kabhi", 0.0, 0.3), ("kabhi", 0.32, 0.6), ("yaar", 1.0, 1.3)])
    assert [line.text for line in group_caption_lines(words)] == ["kabhi kabhi", "yaar"]


def test_caption_lines_break_on_duration() -> None:
    words = _words([("a", 0.0, 0.9), ("b", 0.9, 1.5), ("c", 1.5, 2.2)])
    assert [line.text for line in group_caption_lines(words)] == ["a b", "c"]


def test_wide_lines_are_longer() -> None:
    words = _words([(f"w{i}", i * 0.2, i * 0.2 + 0.18) for i in range(8)])
    assert len(group_caption_lines(words, wide=True)) == 1


def test_speech_share() -> None:
    words = _words([("a", 0.0, 1.0), ("b", 2.0, 3.0)])
    assert speech_share(words, 10.0) == 0.2
    assert speech_share([], 10.0) == 0.0
    assert speech_share(words, 0.0) == 0.0


@pytest.mark.parametrize(
    ("duration", "speech", "beat", "cpm", "expected"),
    [
        (240.0, 0.1, 3.0, 40.0, VideoMode.LONG_FORM),
        (60.0, 0.6, 1.1, 6.0, VideoMode.TALKING_HEAD),
        (30.0, 0.05, 2.5, 50.0, VideoMode.MUSIC_EDIT),
        (30.0, 0.6, 2.5, 60.0, VideoMode.TALKING_HEAD),  # fast-cut but mostly speech
        (30.0, 0.1, None, 30.0, VideoMode.MUSIC_EDIT),
    ],
)
def test_detect_mode(duration: float, speech: float, beat: float | None, cpm: float,
                     expected: VideoMode) -> None:
    mode, reason = detect_mode(duration, speech, beat, cpm)
    assert mode == expected
    assert reason
