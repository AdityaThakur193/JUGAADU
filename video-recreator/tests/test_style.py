"""Style layer: transition classification, zoom, colour-match LUTs, XML output."""

from __future__ import annotations

import subprocess
from fractions import Fraction
from pathlib import Path

import cv2
import numpy as np

from tests.fixtures import make_motion_video
from tests.helpers import make_bp, make_clipinfo
from vrec.analyze.shots import build_shots, detect_cut_frames
from vrec.assemble.mapper import map_clips, map_reference, most_active_window
from vrec.export.timeline import apply_style_speeds, build_timeline, flatten
from vrec.models import StyleClip, StylePlan
from vrec.style.plan import (
    build_style,
    classify_transition,
    lab_stats,
    lit_frames,
    scan_reference,
    total_zoom,
    usable_look,
    write_match_lut,
)

FPS = 30.0


def _picture(seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    img = cv2.GaussianBlur(rng.integers(0, 256, (85, 400), dtype=np.uint8), (0, 0), 3)
    return cv2.normalize(img, None, 40, 200, cv2.NORM_MINMAX)


def _run(frames: list[np.ndarray], cut: int) -> tuple[str, int] | None:
    thumbs = [f.astype(np.uint8) for f in frames]
    return classify_transition(cut, np.array([float(f.mean()) for f in thumbs]), thumbs, FPS)


def test_hard_cuts_between_moving_shots_stay_hard() -> None:
    a, b = _picture(1), _picture(2)
    frames = [a[:, 3 * n:3 * n + 48] for n in range(60)]
    frames += [b[:, 3 * n:3 * n + 48] for n in range(60)]
    assert _run(frames, 60) is None  # panning on both sides used to read as a dissolve
    assert _run(frames, 30) is None  # and so did plain motion inside a shot


def test_real_dissolve_is_found() -> None:
    a, b = (_picture(s)[:, :48].astype(float) for s in (1, 2))
    frames = [a] * 50 + [a + (b - a) * k / 11 for k in range(1, 11)] + [b] * 50
    kind, n = _run(frames, 55) or ("", 0)
    assert kind == "dissolve" and 6 <= n <= 12


def test_fades_and_flashes() -> None:
    a, b = (_picture(s)[:, :48].astype(float) for s in (1, 2))
    fade = [a] * 45 + [a * (1 - k / 10) for k in range(10)] + [b * k / 10 for k in range(10)]
    assert (_run([*fade, *[b] * 45], 55) or ("",))[0] == "dip-black"
    flash = [a] * 50 + [np.full_like(a, 250)] * 4 + [b] * 50
    assert (_run(flash, 52) or ("",))[0] == "dip-white"
    # a hard cut into a night shot is not a fade
    assert _run([a] * 60 + [b * 0.03] * 60, 60) is None
    # near the very start and end of a video nothing breaks
    assert _run([a] * 10, 1) is None and _run([a] * 10, 9) is None


def test_soft_cut_moves_to_the_black_moment(tmp_path: Path) -> None:
    a, b = (cv2.resize(_picture(s)[:, :150], (320, 180)).astype(float) for s in (1, 2))
    gray = [a] * 40 + [a * (1 - k / 12) for k in range(13)] + [b * k / 12 for k in range(13)]
    gray += [b] * 40
    raw = b"".join(np.repeat(g.astype(np.uint8)[:, :, None], 3, axis=2).tobytes() for g in gray)
    path = tmp_path / "fade.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24",
                    "-s", "320x180", "-r", "30", "-i", "-", "-crf", "12", "-pix_fmt", "yuv420p",
                    str(path)], input=raw, check=True)
    cuts, _ = detect_cut_frames(path, len(gray))
    assert len(cuts) == 1 and abs(cuts[0] - 52) <= 2, cuts  # black at frame 52


def test_zoom_ignores_fades() -> None:
    assert total_zoom([0.99] * 10) == np.float64(0.99) ** 10
    # steps refused inside a fade continue at the shot's own rate
    assert abs(total_zoom([None, None, *[0.99] * 8]) - 0.99 ** 10) < 1e-9
    assert total_zoom([None] * 8 + [0.9, 0.9]) == 1.0  # too little to go on


def test_scan_reads_each_shot(tmp_path: Path) -> None:
    video, cuts, _ = make_motion_video(tmp_path / "m.mp4")
    shots = build_shots(cuts, 255, Fraction(30))
    scan = scan_reference(video, shots, FPS)
    assert len(scan.brightness) == len(scan.thumbs) == 255
    assert all(len(v) == 6 for v in scan.colour.values()) and len(scan.colour) == len(shots)


def test_colour_target_skips_black() -> None:
    lit, black = np.full((8, 8, 3), 120, np.uint8), np.zeros((8, 8, 3), np.uint8)
    assert len(lit_frames([black, lit, lit, lit])) == 3  # a frame caught inside the fade
    assert not usable_look(lab_stats([black]))  # a black intro has no look to copy
    noisy = np.random.default_rng(0).integers(0, 255, (8, 8, 3), dtype=np.uint8)
    assert usable_look(lab_stats([noisy]))


def test_match_lut_is_identity_when_stats_match(tmp_path: Path) -> None:
    stats = (np.array([128.0, 128.0, 128.0]), np.array([40.0, 10.0, 10.0]))
    path = write_match_lut(tmp_path / "x.cube", stats, stats, strength=1.0, size=5)
    rows = [list(map(float, ln.split())) for ln in path.read_text().splitlines()[2:]]
    axis = np.linspace(0, 1, 5)
    expected = [(r, g, b) for b in axis for g in axis for r in axis]  # red fastest
    err = np.abs(np.array(rows) - np.array(expected))
    assert err.mean() < 0.02 and err.max() < 0.1  # 8-bit Lab round trip loses a little


def test_reference_footage_gets_no_style(tmp_path: Path) -> None:
    bp = make_bp([30], 60)
    plan = build_style(bp, map_reference(bp, "j", str(tmp_path / "source.mp4")), tmp_path)
    assert plan.clips == [] and plan.transitions == [] and "already" in plan.notes[0]


def test_slow_motion_reaches_every_exporter(tmp_path: Path) -> None:
    bp = make_bp([60], 120)
    m = map_clips(bp, [make_clipinfo(f"c{i}.mp4", 600) for i in range(2)], "j", "x")
    slow = apply_style_speeds(m, StylePlan(clips=[StyleClip(index=0, speed=0.5)]))
    p = slow.placements[0]
    assert (p.speed, p.source_out - p.source_in) == (0.5, 30)
    assert flatten(slow)[0].speed == 0.5  # the preview's list
    assert build_timeline(bp, slow, tmp_path).v1[0].speed == 0.5
    assert m.placements[0].speed == 1.0


def test_reused_clip_prefers_a_free_window() -> None:
    clip = make_clipinfo("a.mp4", 100)
    start = most_active_window(clip, 40, avoid=[(15, 55)])
    assert start >= 55  # spare footage gives way before a repeat does
    assert 15 <= most_active_window(clip, 40) <= 45
