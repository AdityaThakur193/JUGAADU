"""Listening for lyrics on the vocal stem: a bonus step that must never break the analysis."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.fixtures import Truth
from vrec.analyze import speech, stems
from vrec.errors import VrecError
from vrec.jobs.runner import run_analyze, run_fetch
from vrec.models import Speech, VideoMode, Word


def _speech(n: int) -> Speech:
    return Speech(model="fake", language="en", words=[
        Word(text="la", start_s=0.5 * k, end_s=0.5 * k + 0.45) for k in range(n)])


@pytest.fixture()
def job(tmp_path: Path, music_edit: Truth) -> Path:
    return run_fetch(tmp_path / "w", input_file=music_edit.path)[1]


def test_lyrics_come_from_the_vocal_stem(job: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vocals = job / "analysis" / "vocals.wav"
    monkeypatch.setattr(stems, "demucs_available", lambda: True)
    monkeypatch.setattr(stems, "separate", lambda *a, **k: (vocals, vocals))
    monkeypatch.setattr(speech, "transcribe",
                        lambda wav, *a: _speech(30 if wav == vocals else 0))
    bp, _ = run_analyze(job)
    assert len(bp.words) == 30 and bp.mode.value == VideoMode.MUSIC_EDIT
    # once transcribed, the result no longer depends on Demucs being installed
    monkeypatch.setattr(stems, "demucs_available", lambda: False)
    again, _ = run_analyze(job)
    assert len(again.words) == 30


def test_demucs_failure_is_a_warning(job: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_a: object, **_k: object) -> None:
        raise VrecError("Demucs failed to separate the audio.")

    monkeypatch.setattr(stems, "demucs_available", lambda: True)
    monkeypatch.setattr(stems, "separate", broken)
    monkeypatch.setattr(speech, "transcribe", lambda *a: _speech(0))
    bp, warnings = run_analyze(job)
    assert bp.words == [] and any("lyrics" in w for w in warnings)


def test_voice_over_with_stems_is_still_speech(job: Path,
                                               monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stems, "separate",
                        lambda *a, **k: (job / "audio.wav", job / "audio.wav"))
    monkeypatch.setattr(speech, "transcribe", lambda *a: _speech(30))  # heard in the mix too
    bp, _ = run_analyze(job, stems=True)
    assert "lyrics" not in bp.mode.reason and bp.mode.speech_share > 0.5
