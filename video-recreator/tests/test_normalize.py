from __future__ import annotations

from fractions import Fraction
from pathlib import Path

from tests.fixtures import Truth
from vrec.ingest.normalize import normalize, plan
from vrec.ingest.probe import probe


def test_clean_file_is_stream_copied(h_2997: Truth, tmp_path: Path) -> None:
    src = probe(h_2997.path)
    report = normalize(h_2997.path, tmp_path / "out.mp4", src)
    assert report.action == "copy"
    assert report.reasons == []
    out = probe(tmp_path / "out.mp4")
    assert out.fps == src.fps
    assert out.frame_count == h_2997.frames


def test_vfr_becomes_cfr(vfr_file: Path, tmp_path: Path) -> None:
    report = normalize(vfr_file, tmp_path / "out.mp4", probe(vfr_file))
    assert report.action == "transcode"
    assert any("variable frame rate" in r for r in report.reasons)
    out = probe(tmp_path / "out.mp4")
    assert not out.is_vfr
    assert out.fps == Fraction(*report.target_fps_rational)


def test_rotation_is_baked_in(rotated_file: Path, tmp_path: Path) -> None:
    report = normalize(rotated_file, tmp_path / "out.mp4", probe(rotated_file))
    assert report.action == "transcode"
    out = probe(tmp_path / "out.mp4")
    assert out.rotation == 0
    assert (out.coded_width, out.coded_height) == (180, 320)


def test_other_codec_and_container_to_h264_mp4(mpeg4_mkv: Truth, tmp_path: Path) -> None:
    report = normalize(mpeg4_mkv.path, tmp_path / "out.mp4", probe(mpeg4_mkv.path))
    assert report.action == "transcode"
    out = probe(tmp_path / "out.mp4")
    assert out.video_codec == "h264"
    assert out.pix_fmt == "yuv420p"
    assert out.fps == mpeg4_mkv.fps
    assert abs(out.frame_count - mpeg4_mkv.frames) <= 1


def test_section_trim_is_frame_accurate(h_2997: Truth, tmp_path: Path) -> None:
    # 2.0s..4.0s at 29.97 = 59.94 frames -> expect 60 +/- 1
    report = normalize(h_2997.path, tmp_path / "out.mp4", probe(h_2997.path), (2.0, 4.0))
    assert report.action == "transcode"
    out = probe(tmp_path / "out.mp4")
    assert abs(out.frame_count - 60) <= 1


def test_no_audio_still_normalizes(silent: Truth, tmp_path: Path) -> None:
    report = normalize(silent.path, tmp_path / "out.mp4", probe(silent.path))
    assert report.action == "copy"
    assert not probe(tmp_path / "out.mp4").has_audio


def test_plan_snaps_vfr_target_to_standard_rate(h_2997: Truth) -> None:
    p = probe(h_2997.path).model_copy(
        update={"is_vfr": True, "avg_fps_rational": (2997, 100), "fps_rational": (60, 1)}
    )
    assert plan(p).target_fps_rational == (30000, 1001)
