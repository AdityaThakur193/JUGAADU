"""What made a real edit come out wrong: cuts hidden by black bars, ugly clip moments,
repeated scenery, invented captions, and a preview without the style."""

from __future__ import annotations

import json
import subprocess
from fractions import Fraction
from pathlib import Path

import cv2
import numpy as np

from tests.helpers import make_bp, make_clipinfo
from vrec.analyze.picture import area_from_frames, detect_picture
from vrec.analyze.shots import detect_cut_frames, same_scene
from vrec.analyze.speech import drop_unsure
from vrec.assemble.clip_index import build_index, list_clips
from vrec.assemble.mapper import best_moment, map_clips
from vrec.assemble.moments import quality_from, scan_clip
from vrec.export.effects import bar_boxes, styled_segments
from vrec.export.render import render_segments
from vrec.export.timeline import Fade
from vrec.models import (
    ClipInfo,
    PictureArea,
    Speech,
    StyleClip,
    StylePlan,
    StyleTransition,
    Word,
)
from vrec.style.plan import classify_transition, side_fade, step_scale


def _write(path: Path, frames: list[np.ndarray], fps: int = 30) -> Path:
    h, w = frames[0].shape[:2]
    raw = b"".join(f.astype(np.uint8).tobytes() for f in frames)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24",
                    "-s", f"{w}x{h}", "-r", str(fps), "-i", "-", "-crf", "12", "-pix_fmt",
                    "yuv420p", str(path)], input=raw, check=True)
    return path


def _scene(seed: int, h: int = 180, w: int = 180, low: int = 60, high: int = 190) -> np.ndarray:
    rng = np.random.default_rng(seed)
    img = cv2.GaussianBlur(rng.integers(0, 256, (h, w, 3), dtype=np.uint8), (0, 0), 4)
    return cv2.normalize(img, None, low, high, cv2.NORM_MINMAX)


def _barred(picture: np.ndarray, top: int = 70, bottom: int = 70) -> np.ndarray:
    return cv2.copyMakeBorder(picture, top, bottom, 0, 0, cv2.BORDER_CONSTANT, value=(4, 2, 4))


# --- cuts ---------------------------------------------------------------------------------


def test_quick_cuts_inside_black_bars_are_all_found(tmp_path: Path) -> None:
    lengths = [6, 4, 5, 4, 4, 5, 20, 5, 30]
    frames: list[np.ndarray] = []
    for k, n in enumerate(lengths):  # soft, similar scenes, like one foggy road after another
        frames += [_barred(_scene(k, low=70, high=170))] * n
    video = _write(tmp_path / "bars.mp4", frames)
    area = detect_picture(video, 180, 320, len(frames))
    assert area is not None and area.width == 180
    assert abs(area.y - 70) <= 2 and abs(area.height - 180) <= 4
    cuts, _ = detect_cut_frames(video, len(frames), area)
    assert cuts == np.cumsum(lengths)[:-1].tolist()


def test_no_bars_means_no_area() -> None:
    frames = np.stack([cv2.cvtColor(_scene(k), cv2.COLOR_BGR2GRAY) for k in range(6)])
    assert area_from_frames(frames) == (0, 0, 180, 180)
    assert area_from_frames(np.zeros((6, 90, 90), np.uint8)) == (0, 0, 90, 90)  # all black


def _place(seed: int, h: int = 260, w: int = 700) -> np.ndarray:
    """A bigger picture with shapes of many sizes, like buildings, trees and people."""
    rng = np.random.default_rng(seed)
    img = np.full((h, w, 3), rng.integers(60, 180, 3), np.uint8)
    for _ in range(150):
        x, y, r = int(rng.integers(0, w)), int(rng.integers(0, h)), int(rng.integers(4, 32))
        colour = tuple(int(v) for v in rng.integers(20, 200, 3))
        if rng.random() < 0.5:
            cv2.circle(img, (x, y), r, colour, -1)
        else:
            cv2.rectangle(img, (x, y), (x + r * 2, y + r), colour, -1)
    return cv2.GaussianBlur(img, (0, 0), 1.0)


def _wander(scene: np.ndarray, n: int, step: float = 2.0) -> list[np.ndarray]:
    """n frames of a camera moving over a bigger picture."""
    return [scene[40:220, round(k * step):round(k * step) + 180] for k in range(n)]


def test_light_changes_and_jolts_are_not_cuts(tmp_path: Path) -> None:
    a, b = _place(1), _place(2)
    frames = _wander(a, 40)
    frames += [f * 1.2 + 14 for f in _wander(a, 80)[40:60]]  # sun comes out
    frames += [f for f in _wander(a, 90)[64:86]]  # the camera jolts 4 frames ahead
    frames[20] = np.full_like(frames[20], 250)  # one flash frame
    frames += _wander(b, 40)
    video = _write(tmp_path / "light.mp4", frames)
    assert detect_cut_frames(video, len(frames))[0] == [82]


def test_same_scene_ignores_light_and_small_moves() -> None:
    a, b = (cv2.cvtColor(_scene(s, 120, 120), cv2.COLOR_BGR2GRAY) for s in (1, 2))
    brighter = np.clip(np.roll(a, 6, axis=1) * 0.5 + 100, 0, 255).astype(np.uint8)
    black = np.zeros_like(a)
    assert same_scene(a, brighter) > 0.7 and same_scene(a, b) < 0.4
    assert same_scene(a, black) == 0.0 and same_scene(black, black) == 1.0


def test_cuts_between_fast_moving_shots(tmp_path: Path) -> None:
    frames = [f for s in range(4) for f in _wander(_place(s), 25, step=6)]
    video = _write(tmp_path / "fast.mp4", frames)
    assert detect_cut_frames(video, 100)[0] == [25, 50, 75]


def test_repeated_frames_do_not_make_cuts(tmp_path: Path) -> None:
    # 30 fps hand-held footage inside a 60 fps video: every other frame is a repeat
    frames = [f for f in _wander(_place(5), 60, step=6) for _ in range(2)]
    frames += [f for f in _wander(_place(6), 30, step=6) for _ in range(2)]
    video = _write(tmp_path / "60.mp4", frames, fps=60)
    assert detect_cut_frames(video, 180)[0] == [120]


def test_colour_cards_are_cuts_but_a_light_going_on_is_not(tmp_path: Path) -> None:
    cards = [np.full((180, 180, 3), c, np.uint8) for c in ((200, 60, 60), (60, 60, 200),
                                                           (60, 190, 60))]
    video = _write(tmp_path / "cards.mp4", [f for c in cards for f in [c] * 15])
    assert detect_cut_frames(video, 45)[0] == [15, 30]
    room = _place(3)[40:220, 100:280]
    video = _write(tmp_path / "lamp.mp4", [room * 0.45] * 20 + [room * 1.1] * 20)
    assert detect_cut_frames(video, 40)[0] == []


def test_dissolves_and_wipes_are_found(tmp_path: Path) -> None:
    a, b, c = (_wander(_place(s), 70) for s in (1, 2, 3))
    mix = [a[50 + k] * (1 - k / 13) + b[k] * (k / 13) for k in range(14)]
    wipe = []
    for k in range(10):
        edge = round(180 * (k + 1) / 11)
        wipe.append(np.hstack([c[k][:, :edge], b[50 + k][:, edge:]]))
    frames = [*a[:50], *mix, *b[14:50], *wipe, *c[10:60]]  # middles at 57 and 105
    video = _write(tmp_path / "soft.mp4", frames)
    cuts, _ = detect_cut_frames(video, len(frames))
    assert len(cuts) == 2 and abs(cuts[0] - 57) <= 6 and abs(cuts[1] - 105) <= 6, cuts


def test_one_clip_failing_in_a_batch_is_retried_alone(tmp_path: Path, monkeypatch) -> None:
    from vrec.export import render

    clips = [_flat(tmp_path / f"{k}.mp4", (40 * k + 40, 90, 90)) for k in range(3)]
    m = map_clips(make_bp([20, 40], 60, size=(180, 320)), clips, "j", "x", snap=False)
    real, sizes = render.run, []

    def short_of_memory(cmd, cwd=None):  # type: ignore[no-untyped-def]
        sizes.append(cmd.count("-i"))
        if cmd.count("-i") > 1:
            return subprocess.CompletedProcess(cmd, 1, "", "Cannot allocate memory")
        return real(cmd, cwd=cwd)

    monkeypatch.setattr(render, "run", short_of_memory)
    outs = [tmp_path / f"o{k}.mp4" for k in range(3)]
    render_segments(styled_segments(m, None), outs, Fraction(30), (90, 160), "ultrafast", 28)
    assert sizes == [3, 1, 1, 1] and all(o.stat().st_size for o in outs)


# --- clip moments -------------------------------------------------------------------------


def test_blur_dark_and_shake_score_low() -> None:
    n, fps = 90, 30.0
    good = {"light": np.full(n, 110.0), "dark": np.zeros(n), "blown": np.zeros(n),
            "sharp": np.full(n, 0.3), "detail": np.ones(n), "shift": np.zeros((n, 2))}
    assert quality_from(**good, fps=fps).min() > 0.95
    shaky = np.zeros((n, 2))
    shaky[30:60, 0] = np.where(np.arange(30) % 2, 0.05, -0.05)
    whip = np.zeros((n, 2))
    whip[30:60, 0] = 0.08
    sharp = np.full(n, 0.3)
    sharp[30:60] = 0.02
    light, dark = np.full(n, 110.0), np.zeros(n)
    light[30:60], dark[30:60] = 5.0, 1.0
    detail = np.ones(n)
    detail[30:60] = 0.02  # a ceiling, a wall, a thumb
    for bad in ({"shift": shaky}, {"shift": whip}, {"sharp": sharp},
                {"light": light, "dark": dark}, {"detail": detail}):
        q = quality_from(**{**good, **bad}, fps=fps)
        assert q[45] < 0.4 and q[5] > 0.9 and q[85] > 0.9, bad.keys()


def test_scan_finds_the_clean_part_of_a_real_file(tmp_path: Path) -> None:
    sharp = np.random.default_rng(1).integers(0, 255, (180, 320, 3), dtype=np.uint8)
    sharp = cv2.GaussianBlur(sharp, (0, 0), 1.2)
    frames = [cv2.GaussianBlur(np.roll(sharp, 40 * k, axis=1), (0, 0), 25) for k in range(30)]
    frames += [np.roll(sharp, k // 3, axis=1) for k in range(60)]
    path = _write(tmp_path / "c.mp4", frames)
    scan = scan_clip(path, 320, 180, 30.0, 90)
    assert len(scan.motion) == len(scan.quality) == 90 and len(scan.looks) == 6
    assert scan.quality[:25].max() < 0.4 < 0.8 < scan.quality[45:].min()


def _clip(name: str, quality: list[float], look: int, motion: float = 0.01) -> ClipInfo:
    grid = np.random.default_rng(look).integers(0, 255, 108).tolist()
    return make_clipinfo(name, len(quality), motion=motion).model_copy(
        update={"quality": quality, "looks": [grid] * 20})


def test_best_moment_avoids_the_bad_stretch() -> None:
    clip = _clip("a.mp4", [0.1] * 150 + [0.9] * 90 + [0.1] * 60, 1)
    start, quality = best_moment(clip, 30, 0.5)
    assert 150 <= start <= 210 and quality > 0.85
    other, _ = best_moment(clip, 30, 0.5, avoid=[(start, start + 30)])
    assert 150 <= other <= 210 and abs(other - start) >= 30  # still clean, not the same part


def test_bad_clips_are_left_out_and_reported() -> None:
    bp = make_bp([30, 60], 90)
    clips = [_clip(f"ok{k}.mp4", [0.9] * 300, k) for k in range(3)]
    clips.append(_clip("awful.mp4", [0.1] * 300, 9, motion=0.5))
    m = map_clips(bp, clips, "j", "x")
    assert "awful.mp4" not in {p.clip_name for p in m.placements}
    assert any("awful.mp4" in w for w in m.warnings)


def test_same_scenery_in_another_file_is_not_repeated() -> None:
    bp = make_bp([30], 60)
    clips = [_clip("view1.mp4", [1.0] * 300, 1), _clip("view2.mp4", [1.0] * 300, 1),
             _clip("other.mp4", [0.8] * 300, 2)]
    for seed in range(5):
        names = {p.clip_name for p in map_clips(bp, clips, "j", "x", seed=seed).placements}
        assert "other.mp4" in names


def test_too_few_clips_is_said_out_loud() -> None:
    bp = make_bp([30, 60, 90, 120], 150)
    m = map_clips(bp, [_clip(f"c{k}.mp4", [0.9] * 300, k) for k in range(2)], "j", "x")
    names = [p.clip_name for p in m.placements]
    assert all(a != b for a, b in zip(names, names[1:], strict=False))
    assert any("2 usable clips for 5 shots" in w for w in m.warnings)
    spans = sorted((p.clip_name, p.source_in, p.source_out) for p in m.placements)
    assert all(a[0] != b[0] or a[2] <= b[1] for a, b in zip(spans, spans[1:], strict=False))


def test_long_slots_get_the_best_moments() -> None:
    bp = make_bp([30, 34, 38], 158)
    clips = [_clip("great.mp4", [1.0] * 300, 1), _clip("fine1.mp4", [0.7] * 300, 2),
             _clip("fine2.mp4", [0.7] * 300, 3), _clip("best.mp4", [1.0] * 300, 4)]
    m = map_clips(bp, clips, "j", "x")
    assert {m.placements[0].clip_name, m.placements[3].clip_name} == {"great.mp4", "best.mp4"}


def test_index_covers_subfolders_and_redoes_old_entries(tmp_path: Path) -> None:
    folder = tmp_path / "clips"
    (folder / "day 1").mkdir(parents=True)
    _write(folder / "day 1" / "a.mp4", [_scene(1)] * 20)
    _write(folder / "b.mp4", [_scene(2)] * 20)
    assert [p.name for p in list_clips(folder)] == ["a.mp4", "b.mp4"]
    cache = tmp_path / "clip_index.json"
    clips, _ = build_index(folder, cache)
    assert all(c.quality and c.looks for c in clips)
    old = json.loads(cache.read_text())
    for entry in old.values():  # as an older vrec wrote it
        entry.update(quality=[], looks=[], index_version=1)
    cache.write_text(json.dumps(old))
    assert all(c.quality for c in build_index(folder, cache)[0])


# --- captions -----------------------------------------------------------------------------


def _speech(*probabilities: float, gap: float = 0.0) -> Speech:
    return Speech(model="small", language="de", words=[
        Word(text=f"w{k}", start_s=k * (0.3 + gap), end_s=k * (0.3 + gap) + 0.3, probability=p)
        for k, p in enumerate(probabilities)])


def test_invented_words_are_dropped() -> None:
    kept, note = drop_unsure(_speech(0.045, 0.09, 0.404, 0.162))  # a real case
    assert kept.words == [] and note and "no captions" in note
    sure = _speech(0.9, 0.5, 0.7)
    assert drop_unsure(sure) == (sure, None)
    mixed, note = drop_unsure(_speech(0.9, 0.9, 0.9, 0.1, gap=1.0))
    assert len(mixed.words) == 3 and note and "1 unclear" in note


# --- style --------------------------------------------------------------------------------


def test_black_moment_belongs_to_one_cut_only() -> None:
    # quick cuts at 20, 24, 28, 32; the shot at 32 comes up from black
    levels = np.array([90.0] * 32 + [3.0, 5.0] + list(np.linspace(8, 90, 12)) + [90.0] * 40)
    thumbs = [np.full((8, 8), v, np.uint8) for v in levels]
    for start, cut, end in ((0, 20, 24), (20, 24, 28), (24, 28, 32)):
        assert classify_transition(cut, levels, thumbs, 30.0, start, end) is None
    assert 8 <= side_fade(levels[32:]) <= 14
    assert side_fade(levels[:32]) == 0 and side_fade(np.full(40, 90.0)) == 0


def test_even_scaling_is_a_zoom_but_moving_forward_is_not() -> None:
    img = cv2.cvtColor(_scene(3, 340, 400), cv2.COLOR_BGR2GRAY)

    def view(scale: np.ndarray) -> np.ndarray:
        ys, xs = np.mgrid[0:340, 0:400].astype(np.float32)
        return cv2.remap(img, (xs - 200) / scale + 200, (ys - 170) / scale + 170,
                         cv2.INTER_CUBIC)[70:270, 100:300]

    ones = np.ones((340, 400), np.float32)
    got = step_scale(view(ones), view(ones * 1.03))
    assert got is not None and abs(got - 1.03) < 0.01
    near_grows_faster = 1 + np.linspace(0, 0.16, 340, dtype=np.float32)[:, None] * ones
    assert step_scale(view(ones), view(near_grows_faster)) is None


def _flat(path: Path, bgr: tuple[int, int, int], n: int = 90) -> ClipInfo:
    _write(path, [np.full((320, 180, 3), bgr, np.uint8)] * n)
    return make_clipinfo(path.name, n, size=(180, 320)).model_copy(update={"path": str(path)})


def _frames(path: Path) -> list[np.ndarray]:
    cap, out = cv2.VideoCapture(str(path)), []
    while (got := cap.read())[0]:
        out.append(got[1].reshape(-1, 3).mean(axis=0))
    return out


def test_preview_draws_fades_dissolves_luts_and_bars(tmp_path: Path) -> None:
    clips = [_flat(tmp_path / "blue.mp4", (200, 40, 40)), _flat(tmp_path / "red.mp4",
                                                                (40, 40, 200))]
    bp = make_bp([30], 60, size=(180, 320))
    m = map_clips(bp, clips, "j", "x", snap=False)
    lut = tmp_path / "it's a lut.cube"  # swaps red and blue
    axis = (0.0, 1.0)
    lut.write_text("LUT_3D_SIZE 2\n" + "".join(
        f"{b} {g} {r}\n" for b in axis for g in axis for r in axis))
    plan = StylePlan(
        transitions=[StyleTransition(at_frame=30, kind="dissolve", frames=10)],
        clips=[StyleClip(index=0, fade_in=10, zoom_to=1.1),
               StyleClip(index=1, fade_out=10, lut=str(lut))])
    segments = styled_segments(m, plan)
    assert [s.frames for s in segments] == [25, 10, 25] and segments[1].mix_from is not None
    assert segments[0].fades == (Fade("in", 0, 10),)
    assert segments[2].fades == (Fade("out", 15, 10),)
    outs = [tmp_path / "out" / f"{k}.mp4" for k in range(3)]
    outs[0].parent.mkdir()
    render_segments(segments, outs, Fraction(30), (180, 320), "ultrafast", 12)
    a, mix, b = (_frames(o) for o in outs)
    assert [len(x) for x in (a, mix, b)] == [25, 10, 25]
    assert a[0].max() < 30 and a[20].max() > 150  # up from black
    assert b[5].max() > 150 and b[-1].max() < 45  # and back to black
    first, second = m.placements[0].clip_name, m.placements[1].clip_name
    assert first != second
    # both clips look the same colour now: the LUT swapped the second one's channels
    assert int(np.argmax(a[20])) == int(np.argmax(b[5])) and mix[5].max() > 120
    boxes = bar_boxes(m.model_copy(update={"bars": PictureArea(x=0, y=70, width=180,
                                                               height=180)}), (90, 160))
    assert boxes == ("drawbox=x=0:y=0:w=90:h=35:color=black:t=fill,"
                     "drawbox=x=0:y=125:w=90:h=35:color=black:t=fill")


def test_dips_fade_both_sides_and_plain_mapping_stays_plain() -> None:
    bp = make_bp([30], 60)
    m = map_clips(bp, [make_clipinfo(f"c{k}.mp4", 300) for k in range(2)], "j", "x")
    plan = StylePlan(transitions=[StyleTransition(at_frame=30, kind="dip-white", frames=8)],
                     clips=[StyleClip(index=0), StyleClip(index=1)])
    a, b = styled_segments(m, plan)
    assert a.fades == (Fade("out", 26, 4, "white"),) and b.fades == (Fade("in", 0, 4, "white"),)
    assert all(not s.fades and s.lut is None for s in styled_segments(m, None))


def test_black_bars_track_for_resolve(tmp_path: Path) -> None:
    import xml.etree.ElementTree as ET

    from vrec.export.base import ExportOptions
    from vrec.export.xml_fcp7 import Fcp7XmlExporter

    bp = make_bp([30], 60, beats=[0, 30], size=(180, 320))
    m = map_clips(bp, [make_clipinfo(f"c{k}.mp4", 300) for k in range(2)], "j", "x")
    m.bars = PictureArea(x=0, y=70, width=180, height=180)
    res = Fcp7XmlExporter().export(bp, m, tmp_path, ExportOptions(job_dir=tmp_path))
    assert res.ok, res.checks
    tracks = ET.parse(tmp_path / "timeline.xml").getroot().findall(
        ".//sequence/media/video/track")
    assert [len(t.findall("clipitem")) for t in tracks] == [2, 1, 0]  # clips, bars, titles
    bars = next(tmp_path.glob("black_bars_*.mov"))
    got = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(bars), "-frames:v", "1",
                          "-vf", "alphaextract,format=gray", "-f", "rawvideo", "-"],
                         capture_output=True, check=True).stdout
    alpha = np.frombuffer(got, np.uint8).reshape(320, 180)
    assert alpha[10].min() > 250 and alpha[160].max() < 5 and alpha[310].min() > 250


def test_odd_phone_frame_rates_export(tmp_path: Path) -> None:
    from vrec.export.base import ExportOptions
    from vrec.export.xml_fcp7 import Fcp7XmlExporter

    bp = make_bp([30, 60, 90], 120, beats=[0, 30])
    rates = [Fraction(289, 12), Fraction(59), Fraction(120), Fraction(60)]  # from WhatsApp
    m = map_clips(bp, [make_clipinfo(f"c{k}.mp4", 900, fps=r) for k, r in enumerate(rates)],
                  "j", "x")
    res = Fcp7XmlExporter().export(bp, m, tmp_path, ExportOptions(job_dir=tmp_path))
    assert res.ok, res.checks
    text = (tmp_path / "timeline.xml").read_text(encoding="utf-8")
    assert "<timebase>120</timebase>" in text and "<timebase>60</timebase>" in text
