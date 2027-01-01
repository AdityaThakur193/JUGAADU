"""DaVinci Resolve: FCP7 XML (xmeml) via the OTIO fcp_xml adapter.

The adapter output is post-processed in three places, each because the adapter leaves it out:
1. `<format>` gets `<samplecharacteristics>` (width/height/rate) so the sequence opens at the
   reference's size instead of the editor's default.
2. `<pathurl>` is percent-encoded (`file://localhost/E%3a/my%20clips/...`), so
   folders with spaces relink in Resolve.
3. Clips slowed down by the mapper get FCP7's standard "Time Remap" filter (the adapter has no
   speed support).
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from fractions import Fraction
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

import opentimelineio as otio

from vrec.config import state_dir
from vrec.errors import ExportError
from vrec.export.base import ExportOptions, ExportResult, register
from vrec.export.otio_build import clip_display_name, file_rate, to_otio
from vrec.export.timeline import (
    Timeline,
    build_timeline,
    reference_hints,
    write_beats_csv,
    write_srt,
)
from vrec.models import Blueprint, Mapping, Placement, StyleTransition
from vrec.tools import require_tool, run


def fcp_pathurl(path: Path) -> str:
    return "file://localhost/" + quote(path.as_posix(), safe="/")


def _sub(parent: ET.Element, tag: str, text: str | None = None) -> ET.Element:
    el = ET.SubElement(parent, tag)
    if text is not None:
        el.text = text
    return el


def _rate_el(parent: ET.Element, fps: Fraction) -> None:
    rate = _sub(parent, "rate")
    ntsc = fps.denominator == 1001
    _sub(rate, "timebase", str(round(fps)))
    _sub(rate, "ntsc", "TRUE" if ntsc else "FALSE")


def _time_remap(speed: float) -> ET.Element:
    flt = ET.Element("filter")
    eff = _sub(flt, "effect")
    _sub(eff, "name", "Time Remap")
    _sub(eff, "effectid", "timeremap")
    _sub(eff, "effectcategory", "motion")
    _sub(eff, "effecttype", "motion")
    _sub(eff, "mediatype", "video")
    for pid, val in (("variablespeed", "0"), ("speed", f"{speed * 100:.2f}"),
                     ("reverse", "FALSE"), ("frameblending", "FALSE")):
        par = _sub(eff, "parameter")
        _sub(par, "parameterid", pid)
        _sub(par, "name", pid)
        _sub(par, "value", val)
    return flt


def handle_frames(p: Placement, fps: Fraction) -> tuple[int, int]:
    """Spare source frames before the in point and after the out point, in timeline frames
    (a centred transition borrows half its length from each side)."""
    ratio = fps / Fraction(*p.clip_fps_rational) / Fraction(p.speed).limit_denominator(1000)
    before = int(p.source_in * ratio)
    after = int(max(0, p.clip_frame_count - p.source_out) * ratio)
    return before, after


def transition_half(t: StyleTransition, v1: Sequence[Placement], fps: Fraction) -> int:
    """Half the length a transition can have here: the wanted length, limited by the spare
    footage and the length of the clips on both sides. 0 when there's no cut there."""
    b = next((p for p in v1 if p.timeline_start == t.at_frame), None)
    a = next((p for p in v1 if p.timeline_end == t.at_frame), None)
    if a is None or b is None:
        return 0
    spare_b, _ = handle_frames(b, fps)
    _, spare_a = handle_frames(a, fps)
    return min(t.frames // 2, spare_a, spare_b, a.frames // 2, b.frames // 2)


def postprocess(xml_text: str, tl: Timeline) -> str:
    """Fix up the adapter's XML. Scale, zoom and transitions aren't written here: the Resolve
    script adds those through Resolve's own API."""
    root = ET.fromstring(xml_text)
    seq = root.find(".//sequence")
    if seq is None:
        raise ExportError("FCP7 XML has no <sequence>.")
    fmt = seq.find("./media/video/format")
    if fmt is None:
        video = seq.find("./media/video")
        if video is None:
            raise ExportError("FCP7 XML has no <video> block.")
        fmt = _sub(video, "format")
    for child in list(fmt):
        fmt.remove(child)
    sc = _sub(fmt, "samplecharacteristics")
    _rate_el(sc, tl.fps)
    _sub(sc, "width", str(tl.width))
    _sub(sc, "height", str(tl.height))
    _sub(sc, "anamorphic", "FALSE")
    _sub(sc, "pixelaspectratio", "square")
    _sub(sc, "fielddominance", "none")

    for el in root.iter("pathurl"):
        if el.text and el.text.startswith("file:"):
            parsed = urlparse(el.text)
            path = unquote(parsed.path).lstrip("/")
            el.text = fcp_pathurl(Path(path))

    by_name: dict[str, Placement] = {clip_display_name(p): p for p in tl.v1}
    by_name.update({"B-roll " + clip_display_name(p): p for p in tl.v2})
    for item in root.iter("clipitem"):
        name = item.findtext("name") or ""
        p = by_name.get(name)
        if p is None:
            continue
        own = Fraction(*p.clip_fps_rational)
        media = item.find("file")
        if media is not None and own.denominator == 1 and own != file_rate(own):
            # e.g. 120 fps slow motion: timecode can't say it, but the file's rate can
            base, length = media.find("rate/timebase"), media.find("duration")
            if base is not None and length is not None:
                base.text, length.text = str(own.numerator), str(p.clip_frame_count)
        if p.speed == 1.0:
            continue
        in_el, out_el = item.find("in"), item.find("out")
        if in_el is not None and out_el is not None and in_el.text:
            # With a time remap, in/out are the source frames consumed (sequence rate).
            out_el.text = str(int(in_el.text) + round(p.frames * p.speed))
        item.append(_time_remap(p.speed))

    ET.indent(root, space="    ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n' + ET.tostring(
        root, encoding="unicode")


def write_bars(mapping: Mapping, path: Path) -> Path:
    """The reference's black bars as a video with a transparent middle (ProRes 4444), so they
    sit on their own track and can be switched off in the editor."""
    import cv2
    import numpy as np

    assert mapping.bars is not None
    b = mapping.bars
    img = np.zeros((mapping.height, mapping.width, 4), dtype=np.uint8)
    img[:, :, 3] = 255
    img[b.y:b.y + b.height, b.x:b.x + b.width, 3] = 0
    ok, png = cv2.imencode(".png", img)
    if not ok:
        raise ExportError("Could not draw the black bars.")
    still = path.with_suffix(".png")
    still.write_bytes(png.tobytes())
    rate = f"{mapping.fps.numerator}/{mapping.fps.denominator}"
    proc = run([require_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-loop", "1",
                "-framerate", rate, "-i", str(still), "-frames:v", str(mapping.frame_count),
                "-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le",
                "-alpha_bits", "16", "-vendor", "apl0", str(path)])
    still.unlink(missing_ok=True)
    if proc.returncode != 0:
        raise ExportError(f"Could not write the black bars: {proc.stderr.strip()[-300:]}")
    return path


def validate(path: Path, tl: Timeline) -> dict[str, str]:
    """Re-read the file with OTIO and compare against what we meant to write."""
    checks: dict[str, str] = {}
    try:
        back = otio.adapters.read_from_file(str(path), adapter_name="fcp_xml")
    except Exception as exc:  # the adapter raises many types
        return {"reparse": f"FAIL: OTIO could not read it back: {exc}"}
    checks["reparse"] = "ok: OTIO reads it back"
    video = [t for t in back.tracks if t.kind == otio.schema.TrackKind.Video]
    clips = list(video[0].find_clips()) if video else []
    checks["V1 clips"] = (f"ok: {len(clips)}" if len(clips) == len(tl.v1)
                          else f"FAIL: {len(clips)} clips, expected {len(tl.v1)}")
    dur = back.duration().rescaled_to(float(tl.fps)).value
    checks["duration"] = (f"ok: {dur:.0f} frames" if abs(dur - tl.frame_count) <= 1
                          else f"FAIL: {dur:.0f} frames, expected {tl.frame_count}")
    n_markers = len(back.tracks.markers)
    checks["markers"] = (f"ok: {n_markers}" if n_markers == len(tl.markers)
                         else f"FAIL: {n_markers} markers, expected {len(tl.markers)}")
    root = ET.parse(path).getroot()
    width = root.findtext(".//sequence/media/video/format/samplecharacteristics/width")
    checks["sequence size"] = (f"ok: {width}x{tl.height}" if width == str(tl.width)
                               else f"FAIL: width {width}, expected {tl.width}")
    return checks


HOW_TO = """# How to import timeline.xml

Timeline: {w}x{h} at {fps} fps, {dur:.2f} s. V1 = {n} clips, {extra}{titles} = empty track for
titles, A1 = reference audio. {m} markers: B = beat, DB = downbeat, S = section start.
Captions are in `captions.srt` (import separately). Beat list: `beats.csv`.

## DaVinci Resolve

1. Create a new project (any settings; the timeline brings its own size and frame rate).
2. **File > Import > Timeline...** and pick `timeline.xml`.
3. In the dialog, keep **Automatically import source clips into media pool** ticked and leave
   "Use sizing information" ticked. Click OK.
4. If clips show as offline (red), right-click them in the Media Pool > **Relink Selected
   Clips** and point to your clips folder.
5. Clips whose shape differs from the timeline ({crop} of them) are meant to fill the frame:
   **File > Project Settings > Image Scaling > Mismatched resolution files: Scale full frame
   with crop**.
6. Captions: **File > Import > Subtitle...**, pick `captions.srt`, then drag it onto the timeline
   at 00:00:00:00.
7. Optional one-click check: **Workspace > Scripts > vrec_import_latest** (installed by
   `vrec resolve-script`) imports the newest export and writes `resolve_import_report.json`
   next to it; then run `vrec check-resolve <job>`.

{speed}"""


@register
class Fcp7XmlExporter:
    name = "fcp7xml"
    aliases = ("resolve", "davinci", "fcp7", "xml")
    file_types = (".xml",)
    description = "Timeline for DaVinci Resolve (FCP7 XML)"

    def export(self, blueprint: Blueprint, mapping: Mapping, out_dir: Path,
               opts: ExportOptions) -> ExportResult:
        # a new name per shape: Resolve may still have an older job's file open
        bars = (write_bars(mapping, out_dir / f"black_bars_{mapping.bars.width}x"
                                              f"{mapping.bars.height}.mov").resolve()
                if mapping.bars else None)
        tl = build_timeline(blueprint, mapping, opts.job_dir, bars)
        timeline = to_otio(tl)
        raw = otio.adapters.write_to_string(timeline, adapter_name="fcp_xml")
        out = out_dir / "timeline.xml"
        out.write_text(postprocess(raw, tl), encoding="utf-8")
        srt = write_srt(blueprint.caption_lines, out_dir / "captions.srt")
        beats = write_beats_csv(blueprint, out_dir / "beats.csv")
        slowed = [p for p in [*tl.v1, *tl.v2] if p.speed != 1.0]
        crop = sum(1 for p in [*tl.v1, *tl.v2] if p.fit.value != "fill")
        speed_note = (
            f"\n**Speed changes:** {len(slowed)} clip(s) are slowed down (Time Remap filter). "
            "If one looks wrong after import, set its speed by hand: "
            + ", ".join(f"{clip_display_name(p)} = {p.speed * 100:.0f}%" for p in slowed[:10])
            + "\n" if slowed else "")
        how = out_dir / "HOW_TO_IMPORT.md"
        how.write_text(HOW_TO.format(
            w=tl.width, h=tl.height, fps=f"{float(tl.fps):.3f}",
            dur=float(tl.frame_count / tl.fps), n=len(tl.v1),
            extra=(f"V2 = {len(tl.v2)} B-roll inserts, " if tl.v2 else "")
            + (f"V{3 if tl.v2 else 2} = the reference's black bars (disable the track for full "
               "screen), " if bars else ""),
            titles=tl.titles_track, m=len(tl.markers), crop=crop, speed=speed_note,
        ) + reference_hints(blueprint, mapping), encoding="utf-8")
        checks = validate(out, tl)
        notes = []
        if slowed:
            notes.append(f"{len(slowed)} slowed clip(s) use FCP7 Time Remap; check them after "
                         "import")
        last_export = state_dir() / "last_export.json"
        try:
            last_export.parent.mkdir(parents=True, exist_ok=True)
            last_export.write_text(json.dumps({
                "xml": str(out.resolve()), "job_dir": str(opts.job_dir.resolve()),
                "expected": {"v1_clips": len(tl.v1), "frames": tl.frame_count,
                             "markers": len(tl.markers), "width": tl.width,
                             "height": tl.height, "fps": float(tl.fps)},
            }, indent=2), encoding="utf-8")
        except OSError:
            notes.append(f"could not write {last_export} (only needed for the Resolve check)")
        files = [out, srt, beats, how, *([bars] if bars else [])]
        return ExportResult(self.name, out_dir, files, checks, notes)
