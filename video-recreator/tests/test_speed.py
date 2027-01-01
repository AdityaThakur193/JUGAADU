"""Speed estimate (v2): frame-repeat slow motion and ramps, with static/constant controls."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import numpy as np

from tests.fixtures import make_motion_video
from vrec.analyze.shots import build_shots
from vrec.analyze.speed import estimate_from_motion, estimate_speeds, measure_motion


def test_speed_estimates_on_known_motion(tmp_path: Path) -> None:
    video, cuts, names = make_motion_video(tmp_path / "motion.mp4")
    total = 30 + 45 + 60 + 60 + 60
    shots = build_shots(cuts, total, Fraction(30))
    out, notes = estimate_speeds(shots, video, 320, 180, total)
    est = {n: s.speed_estimate for n, s in zip(names, out, strict=True)}
    assert notes == []
    assert est["static"].confidence == "none" and est["static"].note == "static shot"
    assert est["constant"].value == 1.0 and est["constant"].ramp == "none"
    assert 0.4 <= est["slowmo"].value <= 0.6 and est["slowmo"].confidence == "medium"
    assert est["slowmo"].ramp == "none"
    assert est["ramp_up"].ramp == "up" and est["ramp_up"].value == 1.0
    assert est["ramp_down"].ramp == "down"
    assert all(e.confidence != "high" for e in est.values())  # never claims certainty


def test_solid_colour_and_short_shots_give_none() -> None:
    diffs = np.zeros(100)
    flows = np.zeros(100)
    shots = build_shots([50, 55], 100, Fraction(30))
    out, notes = estimate_from_motion(shots, diffs, flows)
    assert [s.speed_estimate.note for s in out] == ["static shot", "too short to estimate",
                                                    "static shot"]
    assert all(s.speed_estimate.value == 1.0 for s in out) and notes == []


def test_framerate_converted_source_is_baseline() -> None:
    # every shot repeats every 5th frame (24 -> 30 fps): not slow motion
    n = 300
    diffs = np.array([0.0 if i % 5 == 0 else 0.05 for i in range(n)])
    flows = np.where(diffs > 0, 2.0, 0.0)
    shots = build_shots([60, 120, 180, 240], n, Fraction(30))
    out, notes = estimate_from_motion(shots, diffs, flows)
    assert notes and "frame-rate converted" in notes[0]
    assert all(s.speed_estimate.value == 1.0 for s in out)


def test_measure_motion_lengths(tmp_path: Path) -> None:
    video, _, _ = make_motion_video(tmp_path / "m.mp4")
    diffs, flows = measure_motion(video, 320, 180, 255)
    assert diffs.size == flows.size == 255
    # flow is NaN exactly on repeated (unchanged) frames, measured everywhere else
    repeated = diffs[1:] < 0.0025
    assert np.array_equal(np.isnan(flows[1:]), repeated)


def test_mostly_slowmo_edit_is_not_called_framerate_converted() -> None:
    n = 400
    diffs = np.array([0.0 if i % 2 == 0 else 0.05 for i in range(n)])  # every shot 0.5x
    flows = np.where(diffs > 0, 2.0, np.nan)
    shots = build_shots([100, 200, 300], n, Fraction(30))
    out, notes = estimate_from_motion(shots, diffs, flows, fps=30.0)
    assert len(notes) == 1 and "could also be a frame-rate conversion" in notes[0]
    assert all(0.4 <= s.speed_estimate.value <= 0.6 for s in out)
    # the same pattern in a 60 fps video is a 30 -> 60 conversion: normal speed
    out60, notes60 = estimate_from_motion(shots, diffs, flows, fps=60.0)
    assert "frame-rate converted" in notes60[0]
    assert all(s.speed_estimate.value == 1.0 for s in out60)


def test_near_static_shot_stays_static() -> None:
    n = 200
    rng = np.random.default_rng(0)
    still = rng.random(n) < 0.75  # 75% of pairs barely change, the rest move a little
    diffs = np.where(still, 0.001, 0.01)
    flows = np.where(still, np.nan, 0.35)  # what measure_motion now produces
    out, _ = estimate_from_motion(build_shots([], n, Fraction(30)), diffs, flows)
    assert out[0].speed_estimate.note == "static shot" and out[0].speed_estimate.value == 1.0


def test_freeze_only_shot_is_reported() -> None:
    n = 100
    diffs = np.array([0.05] * 30 + [0.0] * 70)
    flows = np.where(diffs > 0, 2.0, np.nan)
    out, _ = estimate_from_motion(build_shots([], n, Fraction(30)), diffs, flows)
    e = out[0].speed_estimate
    assert e.value == 1.0 and e.confidence == "low" and e.freeze_pct and e.freeze_pct > 60


def test_long_video_flow_stride_does_not_alias_with_repeats(tmp_path: Path,
                                                            monkeypatch) -> None:
    from vrec import config

    video, cuts, names = make_motion_video(tmp_path / "m.mp4")
    monkeypatch.setattr(config, "SPEED_MAX_FLOW_PAIRS", 100)  # forces stride 3 on 255 frames
    total = 255
    out, _ = estimate_speeds(build_shots(cuts, total, Fraction(30)), video, 320, 180, total)
    est = {n: s.speed_estimate for n, s in zip(names, out, strict=True)}
    assert 0.4 <= est["slowmo"].value <= 0.6
    assert est["constant"].note != "static shot"


def test_static_gate_does_not_depend_on_flow_stride() -> None:
    n = 300
    diffs = np.array([0.0 if i % 2 == 0 else 0.02 for i in range(n)])
    moving = np.flatnonzero(diffs > 0)
    for stride in (1, 2, 5):
        flows = np.full(n, np.nan)
        flows[moving[::stride]] = 0.4
        out, _ = estimate_from_motion(build_shots([], n, Fraction(30)), diffs, flows)
        assert out[0].speed_estimate.value == 0.5, stride
