"""--debug-plot: waveform + beats + cuts + energy in one PNG."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import numpy as np

from vrec.models import Blueprint
from vrec.timeutil import frames_to_seconds


def debug_plot(bp: Blueprint, wav: Path | None, out: Path) -> Path:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fps = Fraction(*bp.source.fps_rational)
    duration = bp.source.duration_s
    cuts = [frames_to_seconds(s.start_frame, fps) for s in bp.shots[1:]]
    on_beat = [s.on_beat for s in bp.shots[:-1]]

    fig, (ax_wave, ax_energy) = plt.subplots(2, 1, figsize=(16, 6), sharex=True,
                                             gridspec_kw={"height_ratios": [2, 1]})
    if wav is not None and wav.is_file():
        import librosa

        y, sr = librosa.load(str(wav), sr=8000, mono=True)
        t = np.arange(len(y)) / sr
        ax_wave.plot(t, y, color="#9aa4b2", linewidth=0.4)
    if bp.audio is not None:
        for b in bp.audio.beats_s:
            ax_wave.axvline(b, color="#3b82f6", alpha=0.35, linewidth=0.6)
        for b in bp.audio.downbeats_s:
            ax_wave.axvline(b, color="#1d4ed8", alpha=0.8, linewidth=1.0)
        e = bp.audio.energy
        ax_energy.plot(np.arange(len(e.values)) * e.hop_s, e.values, color="#16a34a")
    for c, ok in zip(cuts, on_beat, strict=False):
        color = "#ef4444" if not ok else "#f59e0b"
        ax_wave.axvline(c, color=color, linewidth=1.4)
        ax_energy.axvline(c, color=color, linewidth=0.8, alpha=0.6)
    for sec in bp.sections:
        ax_energy.axvspan(sec.start_s, sec.end_s, alpha=0.06,
                          color="#6366f1" if bp.sections.index(sec) % 2 else "#a855f7")
        ax_energy.text(sec.start_s, 1.02, sec.label, fontsize=7, va="bottom")

    bpm = f"{bp.audio.bpm:.1f} BPM" if bp.audio else "no audio"
    on = bp.stats.cuts_on_beat_pct
    ax_wave.set_title(
        f"{bp.source.title or bp.source.path} | {bp.mode.value} | {bpm} | "
        f"{bp.stats.shot_count} shots | on-beat cuts: {'n/a' if on is None else f'{on}%'}"
        "   (blue = beats, dark blue = downbeats, orange = cut on beat, red = cut off beat)",
        fontsize=9,
    )
    ax_wave.set_ylabel("waveform")
    ax_energy.set_ylabel("energy")
    ax_energy.set_ylim(0, 1.1)
    ax_energy.set_xlabel("seconds")
    ax_energy.set_xlim(0, duration)
    fig.tight_layout()
    fig.savefig(out, dpi=110)
    plt.close(fig)
    return out
