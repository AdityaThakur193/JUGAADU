"""End to end through the CLI: fetch -> analyze -> map -> export, on generated media."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.fixtures import Truth
from vrec.cli import app
from vrec.config import state_dir
from vrec.export.render import count_frames, media_duration
from vrec.export.timeline import build_markers
from vrec.models import Blueprint

runner = CliRunner()


def _invoke(*args: str) -> str:
    res = runner.invoke(app, list(args))
    assert res.exit_code == 0, res.output
    return res.output


def _job(workdir: Path, video: Path, *analyze: str) -> Path:
    _invoke("fetch", "--input", str(video), "--workdir", str(workdir))
    job_dir = next(p for p in workdir.iterdir() if p.is_dir())
    _invoke("analyze", job_dir.name, "--workdir", str(workdir), "--no-speech", *analyze)
    return job_dir


def _expected_markers(job_dir: Path) -> int:
    """One marker per detected beat; beat tracking may miss one at the edge of the fixture."""
    bp = Blueprint.model_validate_json((job_dir / "blueprint.json").read_text(encoding="utf-8"))
    assert bp.audio is not None and len(bp.audio.beats_frame) >= 38  # ~40 beats in 20 s
    return len(build_markers(bp, bp.source.frame_count))


@pytest.fixture(scope="module")
def music_job(tmp_path_factory: pytest.TempPathFactory, music_edit: Truth,
              clips_dir: Path) -> Path:
    workdir = tmp_path_factory.mktemp("w")
    job_dir = _job(workdir, music_edit.path)
    _invoke("map", job_dir.name, "--workdir", str(workdir), "--clips", str(clips_dir))
    _invoke("export", job_dir.name, "--workdir", str(workdir), "--to",
            "resolve,preview")
    return job_dir


def test_mapping_written(music_job: Path, music_edit: Truth) -> None:
    m = json.loads((music_job / "mapping.json").read_text(encoding="utf-8"))
    assert len(m["placements"]) == 40
    assert m["placements"][-1]["timeline_end"] == music_edit.frames
    names = [p["clip_name"] for p in m["placements"]]
    assert all(a != b for a, b in zip(names, names[1:], strict=False))
    assert m["snap"] is True


def test_fcp7_xml(music_job: Path) -> None:
    xml = music_job / "exports" / "fcp7xml" / "timeline.xml"
    root = ET.parse(xml).getroot()
    seq = root.find(".//sequence")
    assert seq is not None
    assert seq.findtext("rate/timebase") == "30" and seq.findtext("rate/ntsc") == "FALSE"
    assert seq.findtext("media/video/format/samplecharacteristics/width") == "320"
    urls = {e.text for e in root.iter("pathurl")}
    assert any(u and "my%20clips" in u and u.startswith("file://localhost/") for u in urls)
    assert len(root.findall(".//sequence/media/video/track")) == 2  # V1 + empty titles
    assert len(root.findall(".//sequence/marker")) == _expected_markers(music_job)
    for name in ("captions.srt", "beats.csv", "HOW_TO_IMPORT.md"):
        assert (xml.parent / name).is_file()
    last = json.loads((state_dir() / "last_export.json").read_text(encoding="utf-8"))
    assert last["expected"]["v1_clips"] == 40


def test_preview(music_job: Path) -> None:
    out = music_job / "exports" / "preview" / "preview.mp4"
    assert abs(media_duration(out) - 20.0) < 0.07
    assert count_frames(out) == 600


def test_reference_mapping_ntsc(tmp_path: Path, music_2997: Truth) -> None:
    job_dir = _job(tmp_path, music_2997.path)
    out = _invoke("map", job_dir.name, "--workdir", str(tmp_path))
    assert "reference video itself" in out
    _invoke("export", job_dir.name, "--workdir", str(tmp_path), "--to", "resolve")
    root = ET.parse(job_dir / "exports" / "fcp7xml" / "timeline.xml").getroot()
    seq = root.find(".//sequence")
    assert seq is not None and seq.findtext("rate/ntsc") == "TRUE"
    assert seq.findtext("duration") == str(music_2997.frames)
    clips = root.findall(".//sequence/media/video/track")[0].findall("clipitem")
    assert len(clips) == 40


def test_talking_head_broll(tmp_path: Path, music_edit: Truth, clips_dir: Path) -> None:
    job_dir = _job(tmp_path, music_edit.path, "--mode", "talking-head")
    _invoke("map", job_dir.name, "--workdir", str(tmp_path), "--clips", str(clips_dir))
    m = json.loads((job_dir / "mapping.json").read_text(encoding="utf-8"))
    assert {p["clip_name"] for p in m["placements"]} == {"07 long calm.mov"}  # longest = A-roll
    assert len(m["inserts"]) == 20 and m["snap"] is False
    _invoke("export", job_dir.name, "--workdir", str(tmp_path), "--to", "resolve")
    root = ET.parse(job_dir / "exports" / "fcp7xml" / "timeline.xml").getroot()
    tracks = root.findall(".//sequence/media/video/track")
    assert len(tracks) == 3 and len(tracks[1].findall("clipitem")) == 20


def test_run_one_shot_silent(tmp_path: Path, silent: Truth, clips_dir: Path) -> None:
    out = _invoke("run", "--input", str(silent.path), "--clips", str(clips_dir), "--to",
                  "resolve,preview", "--no-speech", "--workdir", str(tmp_path))
    assert "fcp7xml OK" in out and "preview OK" in out
    assert "the preview is silent" in out


def test_map_errors(tmp_path: Path, music_edit: Truth) -> None:
    job_dir = _job(tmp_path, music_edit.path)
    empty = tmp_path / "empty"
    empty.mkdir()
    res = runner.invoke(app, ["map", job_dir.name, "--workdir", str(tmp_path), "--clips",
                              str(empty)])
    assert res.exit_code == 1 and "No video clips" in res.output
    res = runner.invoke(app, ["export", job_dir.name, "--workdir", str(tmp_path)])
    assert res.exit_code == 1 and "no mapping" in res.output
