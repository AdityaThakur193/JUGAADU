from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path

from typer.testing import CliRunner

from tests.fixtures import Truth
from vrec.cli import app
from vrec.jobs.runner import load_job

runner = CliRunner()


def _fetch(workdir: Path, *args: str) -> tuple[int, str]:
    result = runner.invoke(app, ["fetch", *args, "--workdir", str(workdir)])
    return result.exit_code, result.output


def _only_job(workdir: Path) -> Path:
    jobs = [p for p in workdir.iterdir() if p.is_dir()]
    assert len(jobs) == 1
    return jobs[0]


def test_fetch_local_file_end_to_end(h_2997: Truth, tmp_path: Path) -> None:
    code, out = _fetch(tmp_path, "--input", str(h_2997.path))
    assert code == 0, out
    job_dir = _only_job(tmp_path)
    assert job_dir.name.startswith("local-")
    assert (job_dir / "source.mp4").is_file()
    job = load_job(job_dir)
    assert job is not None and job.source is not None
    assert job.stages["fetch"] == "done"
    assert Fraction(*job.source.fps_rational) == Fraction(30000, 1001)
    assert job.source.frame_count == h_2997.frames
    assert job.source.aspect == "16:9"
    events = [json.loads(line)["event"] for line in
              (job_dir / "log.jsonl").read_text().splitlines()]
    assert events[0] == "start" and events[-1] == "done"
    assert not (job_dir / "_download").exists()


def test_rerun_skips_then_force_redoes(v_25: Truth, tmp_path: Path) -> None:
    assert _fetch(tmp_path, "--input", str(v_25.path))[0] == 0
    code, out = _fetch(tmp_path, "--input", str(v_25.path))
    assert code == 0 and "skipping" in out
    assert _fetch(tmp_path, "--input", str(v_25.path), "--force")[0] == 0
    events = [json.loads(line)["event"] for line in
              (_only_job(tmp_path) / "log.jsonl").read_text().splitlines()]
    assert events.count("done") == 2 and events.count("skipped") == 1


def test_vertical_aspect_label(v_25: Truth, tmp_path: Path) -> None:
    _fetch(tmp_path, "--input", str(v_25.path))
    job = load_job(_only_job(tmp_path))
    assert job is not None and job.source is not None
    assert job.source.aspect == "9:16"


def test_no_audio_warns(silent: Truth, tmp_path: Path) -> None:
    code, out = _fetch(tmp_path, "--input", str(silent.path))
    assert code == 0
    assert "no audio" in out


def test_section_on_local_file(h_2997: Truth, tmp_path: Path) -> None:
    code, out = _fetch(tmp_path, "--input", str(h_2997.path), "--section", "00:01-00:03")
    assert code == 0, out
    job = load_job(_only_job(tmp_path))
    assert job is not None and job.source is not None
    assert abs(job.source.frame_count - 60) <= 1


def test_missing_input_fails_cleanly(tmp_path: Path) -> None:
    code, out = _fetch(tmp_path, "--input", str(tmp_path / "missing.mp4"))
    assert code == 1
    assert "not found" in out


def test_both_url_and_input_rejected(h_2997: Truth, tmp_path: Path) -> None:
    code, out = _fetch(tmp_path, "https://youtu.be/x", "--input", str(h_2997.path))
    assert code == 1
    assert "exactly one" in out


def test_drm_url_fails_before_download(tmp_path: Path) -> None:
    code, out = _fetch(tmp_path, "https://www.netflix.com/watch/1")
    assert code == 1
    assert "DRM" in out


def test_bad_section(h_2997: Truth, tmp_path: Path) -> None:
    code, out = _fetch(tmp_path, "--input", str(h_2997.path), "--section", "10-5")
    assert code == 1


def test_show_command(h_2997: Truth, tmp_path: Path) -> None:
    _fetch(tmp_path, "--input", str(h_2997.path))
    job_id = _only_job(tmp_path).name
    result = runner.invoke(app, ["show", job_id, "--workdir", str(tmp_path)])
    assert result.exit_code == 0
    assert job_id in result.output
