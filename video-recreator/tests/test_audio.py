from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest

from tests.fixtures import Truth
from vrec.analyze.audio import (
    analyze_audio,
    chunked_onset_env,
    estimate_downbeats,
    extract_wav,
    refine_bpm,
)
from vrec.timeutil import seconds_to_frames


@pytest.mark.parametrize("name", ["music_edit", "music_2997"])
def test_bpm_and_beat_grid_match_click_track(name: str, request: pytest.FixtureRequest,
                                             tmp_path: Path) -> None:
    truth: Truth = request.getfixturevalue(name)
    assert truth.bpm is not None
    a = analyze_audio(extract_wav(truth.path, tmp_path / "a.wav"), truth.fps)
    assert abs(a.bpm - truth.bpm) <= 1.0
    period = 60.0 / truth.bpm
    # every detected beat lies within ~1 frame of a real click
    for b in a.beats_s:
        assert abs(b / period - round(b / period)) * period < float(1 / truth.fps) + 0.025
    assert a.beats_frame == [seconds_to_frames(b, truth.fps) for b in a.beats_s]
    assert a.beat_strength > 1.5
    assert max(a.energy.values) == pytest.approx(1.0)
    assert set(a.downbeats_s) <= set(a.beats_s)


def test_refine_bpm_uses_average_period() -> None:
    # quantized beats alternating 0.51 / 0.49 s -> exactly 120 BPM on average
    beats = np.cumsum([0.0] + [0.51, 0.49] * 10)
    assert refine_bpm(beats, fallback=117.0) == pytest.approx(120.0, abs=0.01)
    assert refine_bpm(np.array([0.0, 0.5]), fallback=99.0) == 99.0


def test_downbeats_pick_strongest_phase() -> None:
    beats = np.arange(16, dtype=np.float64) * 0.5
    strengths = np.ones(16)
    strengths[1::4] = 5.0  # accents on beats 1, 5, 9, 13
    assert list(estimate_downbeats(beats, strengths)) == [0.5, 2.5, 4.5, 6.5]


def test_fps_conversion_is_exact_for_ntsc() -> None:
    assert seconds_to_frames(1001 / 30000 * 300, Fraction(30000, 1001)) == 300


def test_chunked_onset_env_matches_single_pass() -> None:
    import librosa

    sr, hop = 22050, 512
    rng = np.random.default_rng(0)
    y = rng.normal(0, 0.01, sr * 20)
    for t in np.arange(0.25, 20, 0.5):  # 120 BPM clicks
        i = int(t * sr)
        y[i:i + 200] += np.hanning(200)
    full = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop)
    chunked = chunked_onset_env(y, sr, hop, chunk_s=4.0, overlap_s=1.0)
    assert chunked.shape == full.shape
    # identical away from the start/end of the file (seams are inside chunk padding)
    assert np.allclose(chunked[20:-20], full[20:-20], rtol=0.05, atol=0.05 * full.max())
    single = chunked_onset_env(y, sr, hop, chunk_s=60.0)
    assert np.array_equal(single, full)


def test_chunked_beats_match_unchunked(music_2997: Truth, tmp_path: Path,
                                       monkeypatch: pytest.MonkeyPatch) -> None:
    from vrec import config

    wav = extract_wav(music_2997.path, tmp_path / "a.wav")
    whole = analyze_audio(wav, music_2997.fps)
    monkeypatch.setattr(config, "AUDIO_CHUNK_S", 10.0)
    monkeypatch.setattr(config, "AUDIO_CHUNK_OVERLAP_S", 2.0)
    chunked = analyze_audio(wav, music_2997.fps)
    assert chunked.beats_frame == whole.beats_frame
    assert abs(chunked.bpm - whole.bpm) < 0.1
