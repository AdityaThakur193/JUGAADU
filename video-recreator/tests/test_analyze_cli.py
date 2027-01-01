from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.fixtures import Truth
from vrec.analyze.blueprint import load_blueprint
from vrec.cli import app
from vrec.models import VideoMode

runner = CliRunner()


def _fetch_and_analyze(workdir: Path, video: Path, *analyze_args: str) -> tuple[Path, str]:
    res = runner.invoke(app, ["fetch", "--input", str(video), "--workdir", str(workdir)])
    assert res.exit_code == 0, res.output
    job_dir = next(p for p in workdir.iterdir() if p.is_dir())
    res = runner.invoke(app, ["analyze", job_dir.name, "--workdir", str(workdir),
                              *analyze_args])
    assert res.exit_code == 0, res.output
    return job_dir, res.output


def test_music_edit_blueprint(music_edit: Truth, tmp_path: Path) -> None:
    job_dir, out = _fetch_and_analyze(tmp_path, music_edit.path, "--no-speech", "--debug-plot")
    bp = load_blueprint(job_dir / "blueprint.json")
    assert bp.mode.value == VideoMode.MUSIC_EDIT
    assert bp.audio is not None and abs(bp.audio.bpm - 120) <= 1
    assert bp.stats.shot_count == 40
    assert [s.start_frame for s in bp.shots[1:]] == music_edit.cut_frames
    assert bp.stats.cuts_on_beat_pct is not None and bp.stats.cuts_on_beat_pct >= 90
    assert sum(s.frames for s in bp.shots) == music_edit.frames
    assert (job_dir / "debug_plot.png").stat().st_size > 10_000
    assert (job_dir / "audio.wav").is_file()
    assert "music-edit" in out


def test_rerun_uses_cache_and_mode_override(music_edit: Truth, tmp_path: Path) -> None:
    job_dir, _ = _fetch_and_analyze(tmp_path, music_edit.path, "--no-speech")
    res = runner.invoke(app, ["analyze", job_dir.name, "--workdir", str(tmp_path), "--no-speech",
                              "--mode", "talking-head"])
    assert res.exit_code == 0, res.output
    bp = load_blueprint(job_dir / "blueprint.json")
    assert bp.mode.value == VideoMode.TALKING_HEAD
    assert bp.mode.detected == VideoMode.MUSIC_EDIT
    events = [json.loads(line)["event"] for line in
              (job_dir / "log.jsonl").read_text().splitlines()]
    assert "beats:cached" in events and "shots:cached" in events


def test_silent_video_still_gets_shots(silent: Truth, tmp_path: Path) -> None:
    job_dir, out = _fetch_and_analyze(tmp_path, silent.path)
    bp = load_blueprint(job_dir / "blueprint.json")
    assert bp.audio is None
    assert bp.stats.cuts_on_beat_pct is None
    assert [s.start_frame for s in bp.shots[1:]] == silent.cut_frames
    assert "no audio" in out


def test_analyze_unknown_job(tmp_path: Path) -> None:
    res = runner.invoke(app, ["analyze", "nope", "--workdir", str(tmp_path)])
    assert res.exit_code == 1
    assert "No job found" in res.output


def _windows_tts(text: str, wav: Path) -> bool:
    ps = shutil.which("powershell")
    if ps is None:
        return False
    script = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$s.SetOutputToWaveFile('{wav}'); $s.Speak('{text}'); $s.Dispose()"
    )
    proc = subprocess.run([ps, "-NoProfile", "-Command", script], capture_output=True)
    return proc.returncode == 0 and wav.is_file()


@pytest.mark.slow
def test_whisper_words_from_tts(music_2997: Truth, tmp_path: Path) -> None:
    """Real faster-whisper run on Windows TTS speech. Run with: pytest -m slow"""
    wav = tmp_path / "speech.wav"
    sentence = "This is a test of the video recreator. The captions should match these words."
    if not _windows_tts(sentence, wav):
        pytest.skip("Windows speech synthesis not available")
    video = tmp_path / "talk.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(music_2997.path), "-i",
                    str(wav), "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac",
                    "-shortest", str(video)], check=True)
    job_dir, out = _fetch_and_analyze(tmp_path / "w", video, "--whisper-model", "base",
                                      "--language", "en")
    bp = load_blueprint(job_dir / "blueprint.json")
    text = " ".join(w.text.lower().strip(".,") for w in bp.words)
    assert "video" in text and "captions" in text
    assert all(w.end_s >= w.start_s for w in bp.words)
    # 16:9 source -> wide caption lines (up to 8 words)
    assert bp.caption_lines and all(len(line.text.split()) <= 8 for line in bp.caption_lines)
    assert " ".join(line.text for line in bp.caption_lines) == " ".join(w.text for w in bp.words)


def test_file_chapters_become_sections(tmp_path: Path, music_2997: Truth) -> None:
    from tests.fixtures import add_chapters

    src = add_chapters(music_2997.path, tmp_path / "chap.mp4",
                       [(0, 12, "Intro"), (12, 28, "Build & drop"), (28, 41, "Outro")])
    workdir = tmp_path / "w"
    res = runner.invoke(app, ["fetch", "--input", str(src), "--workdir", str(workdir)])
    assert res.exit_code == 0, res.output
    job_dir = next(p for p in workdir.iterdir() if p.is_dir())
    res = runner.invoke(app, ["analyze", job_dir.name, "--workdir", str(workdir), "--no-speech"])
    assert res.exit_code == 0, res.output
    job = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
    assert [c["title"] for c in job["source"]["chapters"]] == ["Intro", "Build & drop", "Outro"]
    bp = json.loads((job_dir / "blueprint.json").read_text(encoding="utf-8"))
    assert [s["title"] for s in bp["sections"]] == ["Intro", "Build & drop", "Outro"]
    assert bp["sections"][1]["start_s"] == 12.0
    assert bp["sections"][-1]["end_s"] == pytest.approx(bp["source"]["duration_s"])
