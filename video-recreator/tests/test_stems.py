"""--stems: Demucs is optional; tested here with a stand-in that mimics its CLI output."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.fixtures import Truth
from vrec.analyze import stems
from vrec.cli import app
from vrec.errors import InputError

FAKE = '''
import shutil, sys
from pathlib import Path
args = sys.argv[1:]
out = Path(args[args.index("-o") + 1]); wav = Path(args[-1]); model = args[args.index("-n") + 1]
d = out / model / wav.stem
d.mkdir(parents=True)
shutil.copy(wav, d / "vocals.wav")
shutil.copy(wav, d / "no_vocals.wav")
'''


def test_missing_demucs_explains_how_to_install(tmp_path: Path,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stems, "demucs_available", lambda: False)
    with pytest.raises(InputError, match="Demucs") as err:
        stems.separate(tmp_path / "a.wav", tmp_path / "out")
    assert "--extra stems" in (err.value.hint or "")


def test_analyze_with_stems(tmp_path: Path, music_edit: Truth,
                            monkeypatch: pytest.MonkeyPatch) -> None:
    fake = tmp_path / "fake_demucs.py"
    fake.write_text(FAKE, encoding="utf-8")
    monkeypatch.setattr(stems, "_demucs_cmd", lambda: [sys.executable, str(fake)])
    runner = CliRunner()
    workdir = tmp_path / "w"
    res = runner.invoke(app, ["fetch", "--input", str(music_edit.path), "--workdir",
                              str(workdir)])
    assert res.exit_code == 0, res.output
    job = next(p for p in workdir.iterdir() if p.is_dir())
    for extra in ([], ["--stems"]):
        res = runner.invoke(app, ["analyze", job.name, "--workdir", str(workdir),
                                  "--no-speech", *extra])
        assert res.exit_code == 0, res.output
    adir = job / "analysis"
    assert (adir / "stems" / "music.wav").is_file() and (adir / "stems" / "vocals.wav").is_file()
    plain = json.loads((adir / "audio.json").read_text(encoding="utf-8"))
    stemmed = json.loads((adir / "audio-stems.json").read_text(encoding="utf-8"))
    assert stemmed["beats_frame"] == plain["beats_frame"]  # the stand-in returns the mix
    bp = json.loads((job / "blueprint.json").read_text(encoding="utf-8"))
    assert any("Demucs" in n for n in bp["notes"])
