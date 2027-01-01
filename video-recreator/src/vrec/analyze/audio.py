"""Audio: wav extraction, BPM, beat grid, estimated downbeats, onsets, energy curve.

Beat tracking sits behind a small backend interface so madmom (or anything else) can be swapped in.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Protocol

import numpy as np
import numpy.typing as npt

from vrec import config
from vrec.errors import NormalizeError
from vrec.models import AudioAnalysis, Energy
from vrec.timeutil import seconds_to_frames
from vrec.tools import require_tool, run

FloatArray = npt.NDArray[np.float64]


def extract_wav(source: Path, dst: Path, sr: int = config.ANALYSIS_SR) -> Path:
    ffmpeg = require_tool("ffmpeg")
    tmp = dst.with_name(dst.stem + ".partial.wav")
    proc = run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
                "-map", "0:a:0", "-ac", "1", "-ar", str(sr), "-c:a", "pcm_s16le", str(tmp)])
    if proc.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise NormalizeError(f"Could not extract audio: {proc.stderr.strip()[-300:]}")
    tmp.replace(dst)
    return dst


@dataclass(frozen=True)
class BeatResult:
    bpm: float
    beats_s: FloatArray
    onset_env: FloatArray
    onset_times: FloatArray
    beat_frames_hop: npt.NDArray[np.int64]


class BeatBackend(Protocol):
    name: str

    def track(self, y: FloatArray, sr: int) -> BeatResult: ...


class LibrosaBackend:
    name = "librosa"

    def track(self, y: FloatArray, sr: int) -> BeatResult:
        import librosa

        hop = config.BEAT_HOP
        onset_env = chunked_onset_env(y, sr, hop)
        tempo, beat_frames = librosa.beat.beat_track(
            onset_envelope=onset_env, sr=sr, hop_length=hop, units="frames"
        )
        bpm = float(np.atleast_1d(tempo)[0])
        beats_s = librosa.frames_to_time(beat_frames, sr=sr, hop_length=hop)
        onset_times = librosa.onset.onset_detect(
            onset_envelope=onset_env, sr=sr, hop_length=hop, units="time"
        )
        return BeatResult(
            bpm=bpm,
            beats_s=np.asarray(beats_s, dtype=np.float64),
            onset_env=np.asarray(onset_env, dtype=np.float64),
            onset_times=np.asarray(onset_times, dtype=np.float64),
            beat_frames_hop=np.asarray(beat_frames, dtype=np.int64),
        )


def chunked_onset_env(y: FloatArray, sr: int, hop: int,
                      chunk_s: float | None = None, overlap_s: float | None = None) -> FloatArray:
    """Onset strength envelope, computed in chunks for long audio so the spectrogram never
    holds the whole file (an hour at 22 kHz would need >1 GB). Beat tracking then runs once
    over the full envelope, so there is no beat merging at chunk seams. Each chunk is padded
    by the overlap on both sides and only its middle is kept, so edge effects are dropped.
    Chunk starts are hop-aligned, so the frames line up with a single-pass envelope."""
    import librosa

    chunk_s = config.AUDIO_CHUNK_S if chunk_s is None else chunk_s
    overlap_s = config.AUDIO_CHUNK_OVERLAP_S if overlap_s is None else overlap_s
    n = len(y)
    chunk = max(hop, int(chunk_s * sr) // hop * hop)
    if n <= chunk + hop:
        return np.asarray(librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop),
                          dtype=np.float64)
    pad = max(hop, int(overlap_s * sr) // hop * hop)
    total = 1 + n // hop  # frame count of a centred single pass
    out = np.zeros(total, dtype=np.float64)
    for start in range(0, n, chunk):
        a = max(0, start - pad)
        b = min(n, start + chunk + pad)
        env = librosa.onset.onset_strength(y=y[a:b], sr=sr, hop_length=hop)
        f0 = start // hop
        f1 = total if start + chunk >= n else (start + chunk) // hop
        off = a // hop
        piece = env[f0 - off:f1 - off]
        out[f0:f0 + len(piece)] = piece
    return out


def refine_bpm(beats_s: FloatArray, fallback: float) -> float:
    """Least-squares slope of beat time vs beat index = average beat period.
    Steadier than librosa's tempo bins or the median gap (beats are quantized to the hop grid)."""
    if len(beats_s) < 4:
        return fallback
    slope = float(np.polyfit(np.arange(len(beats_s), dtype=np.float64), beats_s, 1)[0])
    return 60.0 / slope if slope > 0 else fallback


def estimate_downbeats(beats_s: FloatArray, beat_strengths: FloatArray,
                       per_bar: int = config.BEATS_PER_BAR) -> FloatArray:
    """Pick the bar phase whose beats carry the most onset energy (assumes constant meter)."""
    if len(beats_s) < per_bar:
        return beats_s[:1]
    scores = [float(beat_strengths[phase::per_bar].mean()) for phase in range(per_bar)]
    best = int(np.argmax(scores))
    return beats_s[best::per_bar]


def energy_curve(y: FloatArray, sr: int, hop_s: float = config.ENERGY_HOP_S) -> Energy:
    import librosa

    hop = max(1, int(round(sr * hop_s)))
    rms = librosa.feature.rms(y=y, frame_length=hop * 2, hop_length=hop)[0]
    peak = float(rms.max()) if rms.size else 0.0
    values = (rms / peak) if peak > 0 else rms
    return Energy(hop_s=hop / sr, values=[round(float(v), 4) for v in values])


def analyze_audio(wav: Path, fps: Fraction, backend: BeatBackend | None = None) -> AudioAnalysis:
    import librosa

    backend = backend or LibrosaBackend()
    loaded, _ = librosa.load(str(wav), sr=config.ANALYSIS_SR, mono=True)
    y = np.asarray(loaded, dtype=np.float64)
    sr = config.ANALYSIS_SR
    result = backend.track(y, sr)

    beats = result.beats_s
    env = result.onset_env
    if len(beats) and env.size:
        idx = np.clip(result.beat_frames_hop, 0, env.size - 1)
        beat_strengths = env[idx]
        mean_env = float(env.mean())
        beat_strength = float(beat_strengths.mean() / mean_env) if mean_env > 0 else 0.0
    else:
        beat_strengths = np.zeros(0)
        beat_strength = 0.0

    return AudioAnalysis(
        bpm=round(refine_bpm(beats, result.bpm), 2),
        beats_s=[round(float(b), 4) for b in beats],
        beats_frame=[seconds_to_frames(float(b), fps) for b in beats],
        downbeats_s=[round(float(b), 4) for b in estimate_downbeats(beats, beat_strengths)],
        onsets_s=[round(float(t), 4) for t in result.onset_times],
        energy=energy_curve(y, sr),
        beat_strength=round(beat_strength, 3),
        backend=backend.name,
    )
