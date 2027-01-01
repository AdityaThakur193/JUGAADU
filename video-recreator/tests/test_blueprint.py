from __future__ import annotations

from fractions import Fraction

import pytest

from vrec.analyze.blueprint import annotate_beats, compute_sections, compute_stats
from vrec.analyze.shots import build_shots

FPS = Fraction(30)


def test_on_beat_within_two_frames() -> None:
    shots = build_shots([30, 62, 95], 120, FPS)
    beats = [30, 60, 90, 120]
    out = annotate_beats(shots, beats, FPS)
    # cuts at 30 (0 off), 62 (+2 off), 95 (+5 off), end 120 (0 off)
    assert [s.on_beat for s in out] == [True, True, False, True]
    assert out[1].beat_offset_ms == pytest.approx(66.7, abs=0.1)
    assert out[2].nearest_beat_s == pytest.approx(3.0)


def test_stats_ignore_final_shot_end() -> None:
    shots = annotate_beats(build_shots([30, 62, 95], 120, FPS), [30, 60, 90, 120], FPS)
    stats = compute_stats(shots, 4.0, has_beats=True)
    assert stats.shot_count == 4
    assert stats.cuts_on_beat_pct == pytest.approx(66.7)
    assert stats.cuts_per_min == pytest.approx(45.0)
    assert compute_stats(shots, 4.0, has_beats=False).cuts_on_beat_pct is None


def test_sections_split_on_energy_drop() -> None:
    hop = 0.05
    energy = [0.8] * int(40 / hop) + [0.15] * int(40 / hop)
    cuts = [i * 0.5 for i in range(1, 80)] + [40 + i * 4.0 for i in range(1, 10)]
    sections = compute_sections(80.0, sorted(cuts), energy, hop)
    assert len(sections) == 2
    # the energy drops at 40.0 s, mid-shot; the boundary snaps to the cut at 39.5 s
    assert sections[0].end_s == pytest.approx(39.5) and sections[1].start_s == 39.5
    assert sections[0].label == "high energy, fast cuts"
    assert sections[1].label == "low energy, slow cuts"


def test_sections_short_video_single_section() -> None:
    sections = compute_sections(8.0, [1.0, 2.0], [0.5] * 160, 0.05)
    assert len(sections) == 1 and sections[0].end_s == 8.0


def test_section_boundary_snaps_to_speech_pause_and_cut() -> None:
    from vrec.analyze.blueprint import snap_boundaries
    from vrec.models import Word

    words = [Word(text="a", start_s=t, end_s=t + 0.4) for t in (38.0, 38.5, 39.0, 41.2, 41.7)]
    # pause 39.4..41.2; a cut at 40.8 sits inside it, another at 40.1 does too
    assert snap_boundaries([40.0], 80.0, [37.0, 40.1, 40.8], words) == [40.1]
    # no cut in the pause: use the pause middle
    assert snap_boundaries([40.0], 80.0, [38.2], words) == [40.3]
    # nothing nearby: unchanged
    assert snap_boundaries([60.0], 80.0, [], words) == [60.0]
    # never closer than half the minimum section to the previous boundary or the end
    assert snap_boundaries([78.0], 80.0, [79.5], []) == [78.0]


def test_chapters_become_sections() -> None:
    from vrec.models import Chapter

    chapters = [Chapter(start_s=5, end_s=30, title="Intro"),
                Chapter(start_s=30, end_s=70, title='Q&A "live" <1>'),
                Chapter(start_s=70, end_s=200, title="Outro")]
    secs = compute_sections(100.0, [10.0, 50.0], [0.5] * 2000, 0.05, chapters=chapters)
    assert [(s.start_s, s.end_s) for s in secs] == [(0, 5), (5, 30), (30, 70), (70, 100)]
    assert [s.title for s in secs] == [None, "Intro", 'Q&A "live" <1>', "Outro"]
    assert all(s.source == "chapters" for s in secs)
    assert secs[1].label.startswith("Intro (")
    # one chapter that leaves a gap still makes titled sections
    one = compute_sections(100.0, [], [0.5] * 2000, 0.05, chapters=chapters[:1])
    assert [(s.start_s, s.end_s, s.title) for s in one] == [(0, 5, None), (5, 30, "Intro"),
                                                             (30, 100, None)]
    # one chapter covering everything says nothing: fall back to detection
    whole = compute_sections(100.0, [], [0.5] * 2000, 0.05,
                             chapters=[Chapter(start_s=0, end_s=100, title="All")])
    assert all(s.source == "detected" for s in whole)


def test_shift_chapters_for_section() -> None:
    from vrec.ingest.probe import parse_chapters, shift_chapters

    raw = [{"start_time": 0, "end_time": 60, "title": "A"},
           {"start_time": 60, "end_time": 120, "title": "B"},
           {"start_time": "120.0", "end_time": "180", "tags": {"title": "C"}}]
    chs = parse_chapters(raw)
    assert [c.title for c in chs] == ["A", "B", "C"]
    shifted = shift_chapters(chs, (50.0, 130.0), 80.0)
    assert [(c.start_s, c.end_s, c.title) for c in shifted] == [(0.0, 10.0, "A"),
                                                                (10.0, 70.0, "B"),
                                                                (70.0, 80.0, "C")]


def test_chapter_edge_cases() -> None:
    from vrec.analyze.blueprint import chapter_bounds
    from vrec.ingest.probe import parse_chapters
    from vrec.models import Chapter

    # yt-dlp placeholder for the leading gap is dropped; missing end runs to the next start
    raw = [{"start_time": 0, "end_time": 10, "title": "<Untitled Chapter 1>"},
           {"start_time": 10, "end_time": None, "title": "Main"},
           {"start_time": 40, "title": "<Untitled Chapter 3>"}]
    chs = parse_chapters(raw)
    assert [(c.start_s, c.end_s, c.title) for c in chs] == [(10, 40, "Main"),
                                                            (40, float("inf"), "Chapter 3")]
    # leading gap and trailing gap become untitled sections
    two = [Chapter(start_s=5, end_s=30, title="A"), Chapter(start_s=30, end_s=60, title="B")]
    assert chapter_bounds(two, 100.0) == ([5.0, 30.0, 60.0], [None, "A", "B", None])
    # a chapter that starts in the last second is folded into the previous one
    tail = [Chapter(start_s=0, end_s=99.7, title="x"), Chapter(start_s=99.7, end_s=100, title="y")]
    assert chapter_bounds(tail, 100.0) == ([], ["x"])
    # all chapters past the end: fall back to detected sections
    late = [Chapter(start_s=200, end_s=210, title="a"), Chapter(start_s=210, end_s=220, title="b")]
    secs = compute_sections(100.0, [], [0.5] * 2000, 0.05, chapters=late)
    assert secs and all(s.source == "detected" for s in secs)


def test_ytdlp_intro_gap_plus_one_chapter() -> None:
    from vrec.ingest.probe import parse_chapters, shift_chapters

    raw = [{"start_time": 0, "end_time": 30, "title": "<Untitled Chapter 1>"},
           {"start_time": 30, "end_time": 100, "title": "Intro"}]
    secs = compute_sections(100.0, [], [0.5] * 2000, 0.05,
                            chapters=shift_chapters(parse_chapters(raw), None, 100.0))
    assert [(s.start_s, s.end_s, s.title) for s in secs] == [(0, 30, None), (30, 100, "Intro")]


def test_sung_words_keep_the_music_mode() -> None:
    from fractions import Fraction

    from tests.helpers import make_bp
    from vrec.analyze.blueprint import build_blueprint
    from vrec.models import Speech, VideoMode, Word

    bp = make_bp([300], 600, beats=list(range(0, 600, 15)))
    words = [Word(text="la", start_s=t, end_s=t + 0.9) for t in range(18)]
    speech = Speech(model="m", language="en", words=words)
    assert Fraction(*bp.source.fps_rational) == 30
    spoken = build_blueprint(bp.source, bp.shots, bp.audio, speech)
    sung = build_blueprint(bp.source, bp.shots, bp.audio, speech, singing=True)
    assert spoken.mode.value == VideoMode.TALKING_HEAD
    assert sung.mode.value == VideoMode.MUSIC_EDIT and "lyrics" in sung.mode.reason
