"""Optional music / voice separation with Demucs (v2, `--stems`).

Beats are tracked on the music stem and speech is transcribed from the vocal stem, which
helps when a voice-over sits on top of the music (or loud music under speech). Demucs is
an optional extra because it pulls in PyTorch:  python -m uv sync --extra stems
It downloads its model weights (~80 MB) on first use.
"""

from __future__ import annotations

import importlib.util
import shutil
import sys
from pathlib import Path

from vrec.errors import InputError, VrecError
from vrec.tools import require_tool, run

MODEL = "htdemucs"


def demucs_available() -> bool:
    return importlib.util.find_spec("demucs") is not None


def _demucs_cmd() -> list[str]:
    return [sys.executable, "-m", "demucs"]


def separate(media: Path, out_dir: Path, force: bool = False) -> tuple[Path, Path]:
    """Split the audio of `media` into (music, vocals) WAVs in out_dir. Cached: reuses
    existing stems. Demucs gets 44.1 kHz stereo (its training format), not the 22 kHz mono
    analysis WAV, which would cost separation quality."""
    music, vocals = out_dir / "music.wav", out_dir / "vocals.wav"
    if not force and music.is_file() and vocals.is_file():
        return music, vocals
    if not demucs_available() and _demucs_cmd()[1:] == ["-m", "demucs"]:
        raise InputError("--stems needs Demucs, which isn't installed.",
                         hint="Install it with:  python -m uv sync --extra stems")
    tmp = out_dir / "_demucs"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    wav = tmp / "input.wav"
    proc = run([require_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(media), "-map", "0:a:0", "-ac", "2", "-ar", "44100",
                "-c:a", "pcm_s16le", str(wav)])
    if proc.returncode != 0:
        raise VrecError("Could not extract audio for Demucs.", hint=proc.stderr.strip()[-300:])
    cmd = [*_demucs_cmd(), "--two-stems", "vocals", "-n", MODEL, "-o", str(tmp / "out"),
           str(wav)]
    proc = run(cmd)
    if proc.returncode != 0:
        raise VrecError("Demucs failed to separate the audio.",
                        hint=(proc.stderr or proc.stdout).strip()[-500:])
    found_vocals = next((tmp / "out").rglob("vocals.wav"), None)
    found_music = next((tmp / "out").rglob("no_vocals.wav"), None)
    if found_vocals is None or found_music is None:
        raise VrecError("Demucs ran but wrote no stems.", hint=f"Looked in {tmp}")
    out_dir.mkdir(parents=True, exist_ok=True)
    shutil.move(str(found_music), music)
    shutil.move(str(found_vocals), vocals)
    shutil.rmtree(tmp, ignore_errors=True)
    return music, vocals
