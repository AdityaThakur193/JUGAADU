"""Exporter pieces that don't need ffmpeg: registry, markers, SRT, flatten, XML post-processing."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path

import pytest

from tests.helpers import make_bp, make_clipinfo
from vrec.assemble.mapper import map_clips
from vrec.errors import InputError
from vrec.export.base import all_exporters, parse_targets
from vrec.export.timeline import (
    build_markers,
    build_timeline,
    flatten,
    timecode,
    write_srt,
)
from vrec.export.xml_fcp7 import fcp_pathurl
from vrec.models import CaptionLine, Section, VideoMode
from vrec.resolve.check import compare


def test_registry_aliases() -> None:
    names = [e.name for e in parse_targets("resolve, davinci,preview")]
    assert names == ["fcp7xml", "preview"]
    assert {e.name for e in all_exporters()} == {"fcp7xml", "preview"}
    for other in ("premiere", "clippack", "fcpxml", "otio", "capcut"):
        with pytest.raises(InputError, match="Unknown exporter"):
            parse_targets(other)


def test_markers_merge_same_frame() -> None:
    bp = make_bp([30], 90, beats=[0, 15, 30, 45, 60, 75])
    bp.sections.append(Section(start_s=1.0, end_s=3.0, label="loud", avg_shot_s=1,
                               avg_energy=1))
    markers = build_markers(bp, 90)
    names = [(m.frame, m.name) for m in markers]
    assert (0, "DB") in names and (15, "B") in names
    assert (30, "B / S1: loud") in names  # beat + section start share frame 30
    assert len({m.frame for m in markers}) == len(markers)


def test_srt_and_timecode(tmp_path: Path) -> None:
    out = write_srt([CaptionLine(text="नमस्ते दोस्तों", start_s=1.25, end_s=3661.5)],
                    tmp_path / "c.srt")
    text = out.read_text(encoding="utf-8-sig")
    assert "00:00:01,250 --> 01:01:01,500" in text and "नमस्ते" in text
    assert timecode(30 * 61 + 7, Fraction(30)) == "00:01:01:07"
    assert timecode(30, Fraction(30000, 1001)) == "00:00:01:00"


def test_fcp_pathurl_encodes_spaces_and_drive() -> None:
    url = fcp_pathurl(Path("E:/my clips/a b#1.mp4"))
    assert url == "file://localhost/E%3A/my%20clips/a%20b%231.mp4"


def test_flatten_inserts_replace_slot_start() -> None:
    bp = make_bp([60, 120], 180, mode=VideoMode.TALKING_HEAD)
    clips = [make_clipinfo("speaker.mp4", 400), make_clipinfo("b.mp4", 300)]
    m = map_clips(bp, clips, "j", "x")
    segs = flatten(m)
    assert sum(s.frames for s in segs) == 180
    # the 2 s insert fills its whole 2 s slot, so no speaker remainder follows it
    assert [Path(s.clip_path).name for s in segs] == ["speaker.mp4", "b.mp4", "speaker.mp4"]
    assert segs[1].frames == 60 and segs[2].source_in == 120
    bp2 = make_bp([60, 150], 180, mode=VideoMode.TALKING_HEAD)  # 3 s slot: insert + rest
    segs2 = flatten(map_clips(bp2, clips, "j", "x"))
    assert [s.frames for s in segs2] == [60, 60, 30, 30]
    assert segs2[2].source_in == 60 + 60


def test_resolve_xml_at_2997_with_mixed_clip_rates(tmp_path: Path) -> None:
    import opentimelineio as otio

    from vrec.export.otio_build import to_otio
    from vrec.export.xml_fcp7 import postprocess, validate

    bp = make_bp([30, 61], 100, fps=Fraction(30000, 1001), beats=[0, 30, 60, 90])
    clips = [make_clipinfo("a b.mp4", 200, fps=Fraction(25)), make_clipinfo("c.mp4", 200)]
    tl = build_timeline(bp, map_clips(bp, clips, "j", "x"), tmp_path)
    raw = otio.adapters.write_to_string(to_otio(tl), adapter_name="fcp_xml")
    path = tmp_path / "t.xml"
    path.write_text(postprocess(raw, tl), encoding="utf-8")
    checks = validate(path, tl)
    assert all(v.startswith("ok") for v in checks.values()), checks
    seq = ET.parse(path).getroot().find(".//sequence")
    assert seq is not None and seq.findtext("rate/ntsc") == "TRUE"


def test_resolve_compare(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from vrec.resolve import check

    monkeypatch.setattr(check, "read_clipboard", lambda: "")  # never touch the real clipboard
    monkeypatch.setenv("VREC_STATE_DIR", str(tmp_path / "state"))
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "last_export.json").write_text(json.dumps({"expected": {
        "v1_clips": 3, "frames": 90, "markers": 4, "width": 720, "height": 1280, "fps": 30.0}}))
    xml_dir = tmp_path / "job" / "exports" / "fcp7xml"
    xml_dir.mkdir(parents=True)
    report = {"ok": True, "timeline": "vrec check", "v1_clips": 3, "v1_total_frames": 90,
              "markers": 4, "width": "720", "height": "1280", "fps": "30",
              "offline_clips": []}
    (xml_dir / "resolve_import_report.json").write_text(json.dumps(report))
    ok, checks = compare(tmp_path / "job")
    assert ok, checks
    report.update(v1_clips=2, offline_clips=["x"])
    (xml_dir / "resolve_import_report.json").write_text(json.dumps(report))
    ok, checks = compare(tmp_path / "job")
    assert not ok and checks["V1 clips"].startswith("FAIL") and checks["media"].startswith("FAIL")
    (xml_dir / "resolve_import_report.json").write_text(json.dumps({"ok": False,
                                                                    "error": "refused"}))
    ok, checks = compare(tmp_path / "job")
    assert not ok and "refused" in checks["import"]


def test_preview_caption_style_follows_high_confidence_estimate() -> None:
    from vrec.export.preview import caption_force_style
    from vrec.models import CaptionStyle

    bp = make_bp([30], 60)
    assert "Alignment=2" in caption_force_style(bp, (540, 960)) and "MarginV=40" in \
        caption_force_style(bp, (540, 960))
    bp.caption_style = CaptionStyle(position="top", y_center_frac=0.1, line_height_frac=0.05,
                                    tone="light", coverage=0.9, samples=30, confidence="high")
    style = caption_force_style(bp, (540, 960))
    assert "Alignment=8" in style and "MarginV=22" in style and "FontSize=13" in style
    bp.caption_style = bp.caption_style.model_copy(update={"confidence": "medium"})
    assert "Alignment=2" in caption_force_style(bp, (540, 960))


def test_marker_names_with_xml_special_characters(tmp_path: Path) -> None:
    import opentimelineio as otio

    from vrec.export.otio_build import to_otio
    from vrec.export.xml_fcp7 import postprocess

    title = 'Q&A "live" <1>'
    bp = make_bp([30], 90, beats=[0, 45])
    bp.sections = [Section(start_s=0.0, end_s=1.0, label="calm", avg_shot_s=1, avg_energy=0.2),
                   Section(start_s=1.0, end_s=3.0, label=f"{title} (loud)", title=title,
                           source="chapters", avg_shot_s=1, avg_energy=0.8)]
    m = map_clips(bp, [make_clipinfo("a.mp4", 200), make_clipinfo("b.mp4", 200)], "j", "x")
    tl = build_timeline(bp, m, tmp_path)
    raw = otio.adapters.write_to_string(to_otio(tl), adapter_name="fcp_xml")
    root = ET.fromstring(postprocess(raw, tl))
    fcp7_names = [e.findtext("name") for e in root.iter("marker")]
    assert any(n and title in n for n in fcp7_names)


def test_preview_middle_caption_keeps_its_height() -> None:
    from vrec.export.preview import caption_force_style
    from vrec.models import CaptionStyle

    bp = make_bp([30], 60)
    bp.caption_style = CaptionStyle(position="middle", y_center_frac=0.6,
                                    line_height_frac=0.05, tone="light", coverage=0.9,
                                    samples=30, confidence="high")
    style = caption_force_style(bp, (540, 960))
    assert "Alignment=8" in style and f"MarginV={round((0.6 - 0.025) * 288)}" in style


def test_resolve_script_install_copies_lua_and_python(tmp_path: Path) -> None:
    from vrec.resolve.check import install_script

    dst = install_script(tmp_path / "Utility")
    assert dst.name == "vrec_import_latest.lua" and dst.is_file()
    assert (tmp_path / "Utility" / "vrec_check_import.py").is_file()
    assert "ImportTimelineFromFile" in dst.read_text(encoding="utf-8")


def test_resolve_report_from_clipboard_and_paste(tmp_path: Path,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    from vrec.resolve import check

    monkeypatch.setenv("VREC_STATE_DIR", str(tmp_path / "state"))
    (tmp_path / "state").mkdir()
    xml = tmp_path / "job" / "exports" / "fcp7xml" / "timeline.xml"
    xml.parent.mkdir(parents=True)
    (tmp_path / "state" / "last_export.json").write_text(json.dumps({
        "xml": str(xml), "expected": {"v1_clips": 3, "frames": 90, "markers": 4,
                                      "width": 720, "height": 1280, "fps": 30.0}}))
    report = {"ok": True, "timeline": "vrec check", "v1_clips": 3, "v1_total_frames": 90,
              "markers": 4, "width": "720", "height": "1280", "fps": "30",
              "offline_clips": {}, "xml": str(xml)}
    line = "vrec: copied\nVREC_REPORT " + json.dumps(report) + "\n"
    monkeypatch.setattr(check, "read_clipboard", lambda: line)
    ok, checks = check.compare(tmp_path / "job")
    assert ok, checks
    # a report for another export is caught
    other = dict(report, xml=str(tmp_path / "old" / "timeline.xml"))
    ok, checks = check.compare(tmp_path / "job",
                               report_text="VREC_REPORT " + json.dumps(other))
    assert not ok and checks["export"].startswith("FAIL")
    monkeypatch.setattr(check, "read_clipboard", lambda: "nothing here")
    with pytest.raises(InputError, match="No Resolve report"):
        check.compare(tmp_path / "job")


def test_installed_lua_has_the_xml_path(tmp_path: Path) -> None:
    from vrec.resolve.check import install_script, lua_long_string

    xml = Path("E:/my clips/a]]b/timeline.xml")
    dst = install_script(tmp_path / "Utility", xml=xml)
    text = dst.read_text(encoding="utf-8")
    assert f"local XML_PATH = {lua_long_string(str(xml))}" in text
    assert lua_long_string("a]]b") == "[=[a]]b]=]"
    assert lua_long_string("Song [4K]") == "[=[Song [4K]]=]"  # trailing ] can't close early
    assert lua_long_string("x]=") == "[[x]=]]"
