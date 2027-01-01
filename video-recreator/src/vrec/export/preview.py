"""Low-res MP4 preview of the mapped edit, with the reference audio and burned-in captions."""

from __future__ import annotations

import shutil
from pathlib import Path

from vrec import config
from vrec.errors import ExportError
from vrec.export.base import ExportOptions, ExportResult, register
from vrec.export.effects import bar_boxes, styled_segments
from vrec.export.render import count_frames, even, media_duration, render_segments
from vrec.export.timeline import write_srt
from vrec.models import Blueprint, Mapping
from vrec.tools import require_tool, run


def preview_size(width: int, height: int, short_side: int = config.PREVIEW_SHORT_SIDE
                 ) -> tuple[int, int]:
    scale = short_side / min(width, height)
    if scale >= 1:
        return even(width), even(height)
    return even(width * scale), even(height * scale)


ASS_CANVAS = 288  # libass sizes SRT subtitles against a 288-line canvas, not pixels


def caption_force_style(bp: Blueprint, size: tuple[int, int]) -> str:
    """libass force_style for the preview's captions. Follows the reference's caption
    position and size only when that estimate has high confidence."""
    base = f"FontName={config.PREVIEW_FONT},Outline=2"
    st = bp.caption_style
    if st is None or st.confidence != "high":
        font_size = 18 if size[0] > size[1] else 16
        return f"{base},FontSize={font_size},MarginV=40,Alignment=2"
    font_size = max(8, min(60, round(st.line_height_frac * ASS_CANVAS * 0.9)))
    half = st.line_height_frac / 2
    if st.position in ("top", "middle"):  # anchored from the top edge at its estimated y
        alignment, margin = 8, (st.y_center_frac - half) * ASS_CANVAS
    else:
        alignment, margin = 2, (1 - st.y_center_frac - half) * ASS_CANVAS
    return f"{base},FontSize={font_size},MarginV={max(0, round(margin))},Alignment={alignment}"


@register
class PreviewExporter:
    name = "preview"
    aliases = ("mp4",)
    file_types = (".mp4",)
    description = "540p MP4 render of the edit: style, bars and captions drawn in"

    def export(self, blueprint: Blueprint, mapping: Mapping, out_dir: Path,
               opts: ExportOptions) -> ExportResult:
        fps = mapping.fps
        size = preview_size(mapping.width, mapping.height)
        work = out_dir / "_segments"
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir()
        from vrec.jobs.runner import load_style

        segments = styled_segments(mapping, load_style(opts.job_dir))
        outs = [work / f"{i:04d}.mp4" for i in range(len(segments))]
        opts.progress("rendering preview segments...")
        render_segments(segments, outs, fps, size, config.PREVIEW_PRESET, config.PREVIEW_CRF,
                        opts.progress)
        (work / "list.txt").write_text("".join(f"file '{o.name}'\n" for o in outs),
                                       encoding="utf-8")
        ffmpeg = require_tool("ffmpeg")
        proc = run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "concat",
                    "-safe", "0", "-i", str(work / "list.txt"), "-c", "copy",
                    str(work / "video.mp4")])
        if proc.returncode != 0:
            raise ExportError(f"Could not join preview segments: {proc.stderr.strip()[-300:]}")

        notes: list[str] = []
        srt = out_dir / "captions.srt"
        captions = opts.burn_captions and bool(blueprint.caption_lines)
        srt.unlink(missing_ok=True)  # from an earlier export of this job
        if captions:
            write_srt(blueprint.caption_lines, srt)
        out = out_dir / "preview.mp4"
        duration = float(mapping.frame_count / fps)
        cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", "_segments/video.mp4"]
        source = (opts.job_dir / blueprint.source.path).resolve()
        if blueprint.source.has_audio:
            cmd += ["-i", str(source), "-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac",
                    "-b:a", "128k"]
        else:
            notes.append("source has no audio: the preview is silent")
        filters = [f] if (f := bar_boxes(mapping, size)) else []
        if captions:
            style = caption_force_style(blueprint, size)
            cs = blueprint.caption_style
            if cs is not None and cs.confidence == "high":
                notes.append(f"captions placed like the reference ({cs.position}, "
                             "estimated from its frames)")
            # Relative path + cwd: ffmpeg's subtitles filter can't parse Windows drive letters.
            filters.append(f"subtitles=captions.srt:charenc=UTF-8:force_style='{style}'")
        if filters:
            cmd += ["-vf", ",".join(filters)]
        cmd += ["-c:v", "libx264", "-preset", config.PREVIEW_PRESET, "-crf",
                str(config.PREVIEW_CRF), "-pix_fmt", "yuv420p", "-frames:v",
                str(mapping.frame_count), "-t", f"{duration:.6f}", "-movflags", "+faststart",
                "preview.mp4"]
        proc = run(cmd, cwd=out_dir)
        if proc.returncode != 0:
            raise ExportError(f"Preview render failed: {proc.stderr.strip()[-400:]}")
        shutil.rmtree(work, ignore_errors=True)

        frames = count_frames(out)
        got = media_duration(out)
        one_frame = float(1 / fps)
        checks = {
            "duration": (f"ok: {got:.3f}s vs {duration:.3f}s" if abs(got - duration) <= one_frame
                         * 2 else f"FAIL: {got:.3f}s vs {duration:.3f}s"),
            "frames": (f"ok: {frames} frames" if abs(frames - mapping.frame_count) <= 1
                       else f"FAIL: {frames} frames vs {mapping.frame_count}"),
        }
        files = [out] + ([srt] if captions else [])
        return ExportResult(self.name, out_dir, files, checks, notes)
