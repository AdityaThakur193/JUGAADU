"""The Resolve menu script, run in Resolve's own Lua interpreter against a stand-in API."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from vrec.api.main import RESOLVE_EXE
from vrec.resolve.check import (
    ScriptStyle,
    clean_title,
    install_script,
    lua_long_string,
    report_from_text,
)

FUSCRIPT = RESOLVE_EXE.with_name("fuscript.exe")


def test_clean_title_keeps_other_scripts_whole() -> None:
    assert clean_title("परफेक्ट गाना | Ed #1") == "परफेक्ट गाना Ed 1"
    assert clean_title("Song [4K] - a_b (x)") == "Song 4K - a_b (x)"
    assert len(clean_title("word " * 30)) <= 40


def test_luts_are_kept_per_job(tmp_path: Path) -> None:
    lut = tmp_path / "x.cube"
    for job, text in (("job-a", "A"), ("job-b", "B")):
        lut.write_text(text, encoding="ascii")
        install_script(tmp_path / "s", xml=tmp_path / "t.xml", lut_dir=tmp_path / "LUT",
                       style=ScriptStyle(job=job, clips={1: {"fit": "fill", "lut": lut}}))
    files = {p.parent.name: p.read_text() for p in (tmp_path / "LUT").rglob("*.cube")}
    assert files == {"job-a": "A", "job-b": "B"}  # job A's timeline still finds its own


@pytest.mark.skipif(not FUSCRIPT.is_file(), reason="needs DaVinci Resolve's fuscript")
def test_script_applies_and_verifies_the_style(tmp_path: Path) -> None:
    lut = tmp_path / "x.cube"
    lut.write_text("LUT", encoding="ascii")
    style = ScriptStyle(
        job="job-1",
        clips={1: {"fit": "fill", "zoom": 0.8, "lut": lut}, 2: {"fit": "fit", "lut": lut},
               3: {"fit": "fill", "zoom": 1.25, "fade_in": 10, "fade_out": 20}},
        transitions=[(2, "dip-black", 20), (3, "dip-white", 12)],
        srt=tmp_path / "captions.srt", srt_first_frame=15, srt_lines=2,
        proof_dir=tmp_path, proof_frames=[10, 70])
    script = install_script(tmp_path / "s", xml=tmp_path / "timeline.xml", style=style,
                            title="हिन्दी | x", lut_dir=tmp_path / "LUT")
    run = tmp_path / "run.lua"
    mock = (Path(__file__).with_name("resolve_mock.lua")).read_text(encoding="utf-8")
    run.write_text(f"SCRIPT = {lua_long_string(str(script))}\n{mock}", encoding="utf-8")
    proc = subprocess.run([str(FUSCRIPT), "-l", "lua", str(run)], capture_output=True,
                          timeout=60, check=False)
    out = proc.stdout.decode("utf-8", errors="replace")
    log = [ln.strip()[4:] for ln in out.splitlines() if ln.startswith("LOG ")]
    report = report_from_text(out)
    assert report is not None and report["ok"], out
    # the number entry and the transition in the track aren't clips
    assert report["v1_clips"] == 3 and report["v1_total_frames"] == 180
    assert any(ln.startswith("name vrec हिन्दी x ") for ln in log), log
    assert {"scaling a 3", "scaling b 2", "scaling c 3"} <= set(log)
    # zoom-outs start enlarged and end at 1; push-ins the other way: never below 1
    assert {"zoom a 0 1.250", "zoom a 59 1.000", "zoom c 0 1.000", "zoom c 59 1.250"} <= set(log)
    # fades drive a gain from 0 to 1 and back
    assert {"tool c BrightnessContrast", "zoom c 0 0.000", "zoom c 10 1.000", "zoom c 39 1.000",
            "zoom c 59 0.000"} <= set(log)
    assert "tool a BrightnessContrast" not in log and report["fades"] == 1
    # a refused transition falls back to a plain dissolve
    assert "transition b Dip To Color Dissolve 20 start" in log
    assert "transition c Cross Dissolve 12 start" in log
    # subtitles that landed after the last clip are moved to where they belong
    assert "moved subtitles to 115" in log and report["subtitle_offset"] == 0
    # the refused LUT is reported, not counted
    assert report["luts"] == 1 and "LUT 2 refused" in str(report["style_errors"])
    marker = next(ln for ln in log if ln.startswith("marker"))
    assert "2/2 zooms, 1/1 fades, 1/2 colour LUTs, 2/2 transitions, 2/2 subtitle lines" in marker
    assert report["proof_frames"] == 2 and "exported" in log
    assert "frame 0 result_zooms2_luts1_transitions2_subtitles2_offset0_errors1.jpg" in log
