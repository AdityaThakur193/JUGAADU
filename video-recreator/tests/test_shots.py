from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest

from tests.fixtures import Truth
from vrec.analyze.shots import build_shots, detect_cut_frames, frame_diffs


@pytest.mark.parametrize("name", ["music_edit", "music_2997", "v_25"])
def test_cuts_detected_on_exact_frames(name: str, request: pytest.FixtureRequest) -> None:
    truth: Truth = request.getfixturevalue(name)
    cuts, detector = detect_cut_frames(truth.path, truth.frames)
    assert cuts == truth.cut_frames
    assert detector == "jumps"


def test_frame_diffs_one_per_frame_and_spike_at_cuts(music_2997: Truth) -> None:
    d = frame_diffs(music_2997.path)
    assert d.size == music_2997.frames
    spikes = sorted(int(i) for i in np.nonzero(d > 0.05)[0])
    assert spikes == music_2997.cut_frames


def test_build_shots_covers_every_frame() -> None:
    fps = Fraction(30000, 1001)
    diffs = np.zeros(100)
    diffs[41:60] = 0.2  # motion inside shot 1 only; diffs[40] is the cut itself
    diffs[40] = 0.9
    shots = build_shots([40, 60], 100, fps, diffs)
    assert [(s.start_frame, s.end_frame) for s in shots] == [(0, 40), (40, 60), (60, 100)]
    assert sum(s.frames for s in shots) == 100
    assert shots[0].motion_energy == 0.0
    assert shots[1].motion_energy == pytest.approx(0.2)
    assert shots[1].duration_s == pytest.approx(20 * 1001 / 30000, abs=1e-4)


def test_build_shots_no_cuts() -> None:
    shots = build_shots([], 50, Fraction(25))
    assert len(shots) == 1 and shots[0].frames == 50


def test_quick_dissolve_is_one_cut(tmp_path: Path) -> None:
    import subprocess

    import cv2
    import numpy as np

    from vrec.analyze.shots import detect_cut_frames

    w, h = 320, 180
    rng = np.random.default_rng(3)

    def texture(seed_shift: int, tint: int) -> np.ndarray:
        t = cv2.GaussianBlur(np.roll(rng.integers(0, 256, (h, w), dtype=np.uint8),
                                     seed_shift, axis=1), (0, 0), 4)
        img = cv2.cvtColor(cv2.normalize(t, None, 30, 220, cv2.NORM_MINMAX), cv2.COLOR_GRAY2BGR)
        img[:, :, tint] = 255 - img[:, :, tint]
        return img

    a, b = texture(0, 0), texture(97, 2)
    frames = [a] * 40
    frames += [cv2.addWeighted(a, 1 - k / 8, b, k / 8, 0) for k in range(1, 9)]  # 0.27 s
    frames += [b] * 60
    path = tmp_path / "dissolve.mp4"
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo",
           "-pix_fmt", "bgr24", "-s", f"{w}x{h}", "-r", "30", "-i", "-", "-c:v", "libx264",
           "-crf", "14", "-pix_fmt", "yuv420p", str(path)]
    subprocess.run(cmd, input=b"".join(f.tobytes() for f in frames), check=True)
    cuts, _name = detect_cut_frames(path, len(frames))
    assert len([c for c in cuts if 38 <= c <= 50]) == 1, cuts  # one cut for the dissolve
    assert len(cuts) == 1, cuts
    # Known limit: a white flash inside one shot still counts as a hard cut, and a slow
    # dissolve (20+ frames) changes too little per frame to be proposed at all.
