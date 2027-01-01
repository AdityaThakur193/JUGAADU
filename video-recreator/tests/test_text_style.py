"""Caption style estimate (v2): finds the caption band, ignores a static watermark."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import pytest

from tests.fixtures import make_text_video
from vrec.analyze.text_style import estimate_caption_style, sample_frames
from vrec.models import CaptionLine


def test_caption_band_found(tmp_path: Path) -> None:
    video, y_true, h_true = make_text_video(tmp_path / "t.mp4")
    style = estimate_caption_style(video, 360, 640, 300, Fraction(30), [])
    assert style is not None, "no caption band found"
    assert style.position == "bottom" and style.tone == "light"
    assert style.y_center_frac == pytest.approx(y_true, abs=0.03)
    # boxes include the outline, so allow up to ~2x the bare glyph height
    assert h_true * 0.8 <= style.line_height_frac <= h_true * 2.2
    assert style.confidence == "high" and style.coverage >= 0.8


def test_watermark_only_gives_no_style(tmp_path: Path) -> None:
    video, _, _ = make_text_video(tmp_path / "n.mp4", captions=False)
    assert estimate_caption_style(video, 360, 640, 300, Fraction(30), []) is None


def test_sample_frames_prefers_caption_midpoints() -> None:
    lines = [CaptionLine(text=str(i), start_s=i, end_s=i + 1) for i in range(40)]
    frames = sample_frames(30 * 41, Fraction(30), lines, n=10)
    assert len(frames) == 10 and frames[0] == 15 and frames[-1] == 39 * 30 + 15
    few = sample_frames(300, Fraction(30), [], n=8)
    assert len(few) == 8 and min(few) >= 0 and max(few) < 300


def test_scattered_boxes_are_not_captions() -> None:
    from vrec.analyze.text_style import TextBox, summarise

    # texture: boxes all over the frame in every sample
    boxes = [TextBox(k, 10, y, 60, 12, True) for k in range(10) for y in (50, 200, 350, 500)]
    assert summarise(boxes, 10, 640) is None
    band = [TextBox(k, 100, 500, 160, 20, True) for k in range(10)]
    style = summarise(band + boxes[:4], 10, 640)
    assert style is not None and style.position == "bottom"


def test_two_line_caption_anchors_on_bottom_line() -> None:
    from vrec.analyze.text_style import TextBox, summarise

    # two lines: 470..490 and 500..520 in a 640-high frame, every sample
    boxes = [b for k in range(10) for b in (TextBox(k, 100, 470, 160, 20, True),
                                             TextBox(k, 100, 500, 160, 20, True))]
    style = summarise(boxes, 10, 640)
    assert style is not None and style.position == "bottom"
    assert abs(style.y_center_frac - 510 / 640) < 0.005  # centre of the bottom line


def test_two_equal_bands_are_ambiguous() -> None:
    from vrec.analyze.text_style import TextBox, summarise

    boxes = [b for k in range(10) for b in (TextBox(k, 100, 60, 160, 20, True),
                                             TextBox(k, 100, 560, 160, 20, True))]
    assert summarise(boxes, 10, 640) is None


def test_sample_frames_small_n_and_empty() -> None:
    assert sample_frames(0, Fraction(30), []) == []
    assert len(sample_frames(300, Fraction(30), [], n=1)) == 1
    assert len(sample_frames(300, Fraction(30), [], n=3)) == 3


def test_widely_spaced_two_lines_and_shifting_caption() -> None:
    from vrec.analyze.text_style import TextBox, summarise

    spaced = [b for k in range(10) for b in (TextBox(k, 100, 440, 160, 20, True),
                                              TextBox(k, 100, 485, 160, 20, True))]
    style = summarise(spaced, 10, 640)
    assert style is not None and style.position == "bottom"
    assert abs(style.y_center_frac - 495 / 640) < 0.005
    shifting = [TextBox(k, 100, 470 if k < 5 else 520, 160, 20, True) for k in range(10)]
    style = summarise(shifting, 10, 640)
    assert style is not None and style.position == "bottom"


def test_tall_chained_band_is_texture() -> None:
    from vrec.analyze.text_style import TextBox, summarise

    # boxes every 30 px from 150 to 450 in most samples chain into one tall band
    boxes = [TextBox(k, 50, y, 100, 17, True) for k in range(20) for y in range(150, 451, 30)
             if (k + y) % 3]
    assert summarise(boxes, 20, 640) is None
