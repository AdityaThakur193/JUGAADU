from __future__ import annotations

import random
from fractions import Fraction

import pytest

from tests.helpers import make_bp, make_clipinfo
from vrec.assemble.mapper import (
    check_tiling,
    map_clips,
    map_reference,
    most_active_window,
    motion_ranks,
    snap_cuts,
)
from vrec.errors import ClipsError
from vrec.models import FitMode, VideoMode


def test_snap_moves_within_three_frames_only() -> None:
    cuts, changes = snap_cuts([31, 64, 100], [30, 60, 90, 120], 150)
    assert cuts == [30, 64, 100]  # 64 is 4 from 60; 100 is 10 from 90/110
    assert [(c.from_frame, c.to_frame) for c in changes] == [(31, 30)]


def test_snap_never_shrinks_slot_below_six() -> None:
    # moving 20 -> 22 would leave the next slot 22..26 = 4 frames (it is 6 now)
    cuts, _ = snap_cuts([20, 26], [22], 60)
    assert cuts[0] == 20
    cuts, _ = snap_cuts([20, 26], [18], 60)  # growing the next slot is fine
    assert cuts[0] == 18


def test_snap_leaves_already_short_slots_alone_but_can_keep_them() -> None:
    # slot 10..14 is 4 frames; snapping 14 -> 13 would shrink it further: refused
    cuts, _ = snap_cuts([10, 14], [13], 40)
    assert cuts == [10, 14]
    # snapping 14 -> 15 grows it: allowed
    cuts, _ = snap_cuts([10, 14], [15], 40)
    assert cuts == [10, 15]


def test_snap_random_invariants() -> None:
    rng = random.Random(1)
    for _ in range(300):
        total = rng.randint(50, 400)
        cuts = sorted(rng.sample(range(1, total), rng.randint(1, min(40, total - 2))))
        beats = sorted(rng.sample(range(0, total), rng.randint(0, min(60, total))))
        out, _ = snap_cuts(cuts, beats, total)
        bounds = [0, *out, total]
        orig = [0, *cuts, total]
        assert all(a < b for a, b in zip(bounds, bounds[1:], strict=False))
        assert all(abs(a - b) <= 3 for a, b in zip(out, cuts, strict=True))
        for i in range(len(bounds) - 1):
            assert bounds[i + 1] - bounds[i] >= min(6, orig[i + 1] - orig[i]) - 3


def test_motion_ranks() -> None:
    assert motion_ranks([0.3, 0.1, 0.2]) == [1.0, 0.0, 0.5]
    assert motion_ranks([0.1, 0.1, 0.5]) == [0.25, 0.25, 1.0]
    assert motion_ranks([0.4]) == [0.5]


def _clips() -> list:
    return [
        make_clipinfo("calm.mp4", 300, motion=0.001),
        make_clipinfo("mid.mp4", 300, motion=0.01),
        make_clipinfo("busy.mp4", 300, motion=0.05),
    ]


def test_map_tiles_and_matches_motion() -> None:
    bp = make_bp([30, 60, 90], 120, motions=[0.001, 0.05, 0.01, 0.002])
    m = map_clips(bp, _clips(), "j", "C:/clips", seed=1)
    check_tiling(m)
    names = [p.clip_name for p in m.placements]
    assert names[:3] == ["calm.mp4", "busy.mp4", "mid.mp4"]  # high to high, calm to calm
    assert all(a != b for a, b in zip(names, names[1:], strict=False))
    assert all(p.speed == 1.0 and p.fit == FitMode.FILL for p in m.placements)


def test_no_reuse_until_all_used_and_never_twice_in_a_row() -> None:
    bp = make_bp(list(range(15, 300, 15)), 300)
    m = map_clips(bp, _clips(), "j", "C:/clips")
    names = [p.clip_name for p in m.placements]
    for k in range(0, len(names) - 2, 3):
        assert len(set(names[k:k + 3])) == 3
    assert all(a != b for a, b in zip(names, names[1:], strict=False))


def test_same_seed_same_mapping() -> None:
    bp = make_bp(list(range(10, 200, 10)), 200)
    clips = [make_clipinfo(f"c{i}.mp4", 200, motion=0.01) for i in range(5)]  # all ties
    a = map_clips(bp, clips, "j", "C:/clips", seed=3).model_dump_json()
    b = map_clips(bp, clips, "j", "C:/clips", seed=3).model_dump_json()
    c = map_clips(bp, clips, "j", "C:/clips", seed=4).model_dump_json()
    assert a == b
    assert a != c


def test_short_clip_is_slowed_at_most_125x() -> None:
    bp = make_bp([100], 200)
    clips = [make_clipinfo("short.mp4", 85), make_clipinfo("long.mp4", 400)]
    m = map_clips(bp, clips, "j", "C:/clips")
    slowed = [p for p in m.placements if p.speed < 1]
    assert len(slowed) == 1 and slowed[0].clip_name == "short.mp4"
    assert slowed[0].speed == pytest.approx(0.85)
    assert slowed[0].source_out - slowed[0].source_in == 85
    assert any("slowed" in w for w in m.warnings)


def test_clips_too_short_error() -> None:
    bp = make_bp([], 100)
    with pytest.raises(ClipsError, match="too short"):
        map_clips(bp, [make_clipinfo("a.mp4", 70)], "j", "C:/clips")


def test_mixed_fps_source_range_in_clip_frames() -> None:
    bp = make_bp([30], 60, fps=Fraction(30))
    clips = [make_clipinfo("pal.mp4", 500, fps=Fraction(25)),
             make_clipinfo("ntsc.mp4", 500, fps=Fraction(30000, 1001))]
    m = map_clips(bp, clips, "j", "C:/clips")
    by = {p.clip_name: p for p in m.placements}
    assert by["pal.mp4"].source_out - by["pal.mp4"].source_in == 25
    assert by["ntsc.mp4"].source_out - by["ntsc.mp4"].source_in == 30  # ceil(29.97)


def test_fit_modes() -> None:
    bp = make_bp([], 30, size=(720, 1280))
    wide = make_clipinfo("wide.mp4", 100, size=(1920, 1080))
    assert map_clips(bp, [wide], "j", "x").placements[0].fit == FitMode.CROP_CENTER
    assert map_clips(bp, [wide], "j", "x", mismatch_fit=FitMode.FIT).placements[0].fit \
        == FitMode.FIT
    tall = make_clipinfo("tall.mp4", 100, size=(1080, 1920))
    assert map_clips(bp, [tall], "j", "x").placements[0].fit == FitMode.FILL


def test_most_active_window() -> None:
    curve = [0.0] * 50 + [1.0] * 10 + [0.0] * 40
    clip = make_clipinfo("c.mp4", 100, curve=curve)
    assert most_active_window(clip, 10) == 50
    assert most_active_window(clip, 10, avoid=[(50, 60)]) not in range(41, 60)


def test_snapping_follows_mode() -> None:
    bp = make_bp([31], 90, beats=[0, 30, 60])
    assert map_clips(bp, _clips(), "j", "x").placements[1].timeline_start == 30
    talk = make_bp([31], 90, beats=[0, 30, 60], mode=VideoMode.LONG_FORM)
    assert map_clips(talk, _clips(), "j", "x").placements[1].timeline_start == 31
    assert map_clips(talk, _clips(), "j", "x", snap=True).placements[1].timeline_start == 30


def test_talking_head_aroll_and_broll() -> None:
    bp = make_bp([30, 90, 150, 210], 300, mode=VideoMode.TALKING_HEAD)
    clips = [make_clipinfo("broll1.mp4", 200), make_clipinfo("speaker.mp4", 400),
             make_clipinfo("broll2.mp4", 200)]
    m = map_clips(bp, clips, "j", "x")
    check_tiling(m)
    assert {p.clip_name for p in m.placements} == {"speaker.mp4"}
    assert [p.source_in for p in m.placements] == [0, 30, 90, 150, 210]  # continuous
    assert [p.timeline_start for p in m.inserts] == [30, 150]  # every 2nd slot
    assert all(p.frames <= 60 and p.track == "V2" for p in m.inserts)
    assert {p.clip_name for p in m.inserts} <= {"broll1.mp4", "broll2.mp4"}
    m2 = map_clips(bp, clips, "j", "x", aroll="broll1.mp4")
    assert m2.placements[0].clip_name == "broll1.mp4"
    with pytest.raises(ClipsError):
        map_clips(bp, clips, "j", "x", aroll="nope.mp4")


def test_reference_mapping() -> None:
    bp = make_bp([30, 60], 90)
    m = map_reference(bp, "j", "C:/job/source.mp4")
    check_tiling(m)
    assert [(p.source_in, p.source_out) for p in m.placements] == [(0, 30), (30, 60), (60, 90)]
    assert all(p.role == "reference" for p in m.placements)
