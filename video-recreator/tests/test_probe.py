from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import pytest

from tests.fixtures import Truth
from vrec.errors import ProbeError
from vrec.ingest.probe import probe


def test_exact_ntsc_rate_and_frames(h_2997: Truth) -> None:
    p = probe(h_2997.path)
    assert p.fps == Fraction(30000, 1001)
    assert p.frame_count == h_2997.frames
    assert (p.width, p.height) == (320, 180)
    assert not p.is_vfr
    assert p.has_audio and p.audio_codec == "aac"
    assert p.rotation == 0


def test_vertical_25(v_25: Truth) -> None:
    p = probe(v_25.path)
    assert p.fps == Fraction(25)
    assert (p.width, p.height) == (180, 320)
    assert p.frame_count == v_25.frames


def test_no_audio(silent: Truth) -> None:
    p = probe(silent.path)
    assert not p.has_audio
    assert p.audio_codec is None


def test_rotation_swaps_display_size(rotated_file: Path) -> None:
    p = probe(rotated_file)
    assert p.rotation in (90, 270)
    assert (p.coded_width, p.coded_height) == (320, 180)
    assert (p.width, p.height) == (180, 320)


def test_vfr_detected(vfr_file: Path) -> None:
    assert probe(vfr_file).is_vfr


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ProbeError):
        probe(tmp_path / "nope.mp4")


def test_not_a_video(tmp_path: Path) -> None:
    junk = tmp_path / "junk.mp4"
    junk.write_bytes(b"not a video")
    with pytest.raises(ProbeError):
        probe(junk)
