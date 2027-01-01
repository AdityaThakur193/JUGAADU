"""ffmpeg rendering for the preview: one exact-length file per segment."""

from __future__ import annotations

import re
import shutil
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path

from vrec import config
from vrec.errors import ExportError
from vrec.export.timeline import Segment
from vrec.models import FitMode
from vrec.tools import require_tool, run

_DECODER_NOISE = re.compile(r"\bPOC\b|\bRPS\b|last message repeated")


def even(n: float) -> int:
    return max(2, int(round(n / 2)) * 2)


def fit_filter(fit: FitMode, w: int, h: int) -> str:
    if fit == FitMode.CROP_CENTER:
        return f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"
    if fit == FitMode.FIT:
        return (f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
                f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black")
    return f"scale={w}:{h}"


def _zoom(seg: Segment) -> list[str]:
    """A smooth scale ramp around the centre that never shows the frame's edge (like the
    Resolve script's): push-ins end enlarged, pull-outs start enlarged."""
    if seg.zoom_to == 1.0 or seg.total < 2:
        return []
    first, last = (1.0, seg.zoom_to) if seg.zoom_to > 1 else (1 / seg.zoom_to, 1.0)
    z = (f"({first:.5f}+{last - first:.5f}*"
         f"clip((in+{seg.offset})/{seg.total - 1}\\,0\\,1))")
    lo, hi = f"(0.5-0.5/{z})", f"(0.5+0.5/{z})"
    return [f"perspective=x0=W*{lo}:y0=H*{lo}:x1=W*{hi}:y1=H*{lo}:x2=W*{lo}:y2=H*{hi}"
            f":x3=W*{hi}:y3=H*{hi}:sense=source:eval=frame"]


def _picture(seg: Segment, k: int, fps: Fraction, size: tuple[int, int],
             luts: dict[str, str]) -> str:
    """One input, trimmed to its slot, scaled, zoomed and coloured."""
    w, h = size
    return f"[{k}:v:0]" + ",".join([
        f"setpts=(PTS-STARTPTS)/{seg.speed:.6f}",
        f"fps={fps.numerator}/{fps.denominator}",
        fit_filter(seg.fit, w, h),
        "setsar=1",
        *_zoom(seg),
        *([f"lut3d=file={luts[seg.lut]}"] if seg.lut else []),
        # Clone the last frame if the source runs out a frame early (rounding at clip ends).
        "tpad=stop_mode=clone:stop_duration=1",
        "format=yuv420p",
    ])


def _chain(seg: Segment, k: int, out: int, fps: Fraction, size: tuple[int, int],
           luts: dict[str, str]) -> str:
    """Filters for output `out`, reading input k (and k + 1, the outgoing clip, in a
    dissolve)."""
    fades = "".join(f",fade=t={f.kind}:s={max(0, f.start)}:n={f.frames}:c={f.colour}"
                    for f in seg.fades)
    if seg.mix_from is None:
        return f"{_picture(seg, k, fps, size, luts)}{fades}[o{out}]"
    mix = f"xfade=transition=fade:duration={float(seg.frames / fps):.6f}:offset=0"
    return (f"{_picture(seg, k, fps, size, luts)}[b{out}];\n"
            f"{_picture(seg.mix_from, k + 1, fps, size, luts)}[a{out}];\n"
            f"[a{out}][b{out}]{mix}{fades}[o{out}]")


def batch_cmd(segments: Sequence[Segment], outputs: Sequence[Path], fps: Fraction,
              size: tuple[int, int], preset: str, crf: int, script: Path,
              luts: dict[str, str] | None = None) -> list[str]:
    """One ffmpeg process renders a whole batch (each launch is expensive on Windows).
    Each input is seeked and length-limited, so only the needed part is decoded."""
    ffmpeg = require_tool("ffmpeg")
    rate = f"{fps.numerator}/{fps.denominator}"
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
    chains: list[str] = []
    k = 0
    for n, seg in enumerate(segments):
        chains.append(_chain(seg, k, n, fps, size, luts or {}))
        for src in (seg, seg.mix_from):
            if src is None:
                continue
            start_s = float(Fraction(src.source_in) / src.clip_fps)
            need_s = float(Fraction(src.frames) / fps) * src.speed + 0.5
            cmd += ["-threads", str(config.RENDER_DECODE_THREADS), "-ss", f"{start_s:.6f}",
                    "-t", f"{need_s:.6f}", "-i", src.clip_path]
            k += 1
    script.write_text(";\n".join(chains), encoding="utf-8")
    cmd += ["-/filter_complex", str(script.resolve())]
    for n, (seg, out) in enumerate(zip(segments, outputs, strict=True)):
        cmd += ["-map", f"[o{n}]", "-an", "-frames:v", str(seg.frames), "-r", rate,
                "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-threads", "2",
                "-movflags", "+faststart", str(out.resolve())]
    return cmd


def render_segments(
    segments: Sequence[Segment],
    outputs: Sequence[Path],
    fps: Fraction,
    size: tuple[int, int],
    preset: str,
    crf: int,
    progress: Callable[[str], None] = lambda _m: None,
) -> None:
    if not segments:
        return
    n = config.RENDER_BATCH
    batches = [(segments[i:i + n], outputs[i:i + n], i // n) for i in range(0, len(segments), n)]
    done = 0
    # ffmpeg filters can't take Windows paths (the drive colon), so LUTs are copied next to
    # the output and named relative to it.
    folder = outputs[0].parent
    luts: dict[str, str] = {}
    for seg in segments:
        for part in (seg, seg.mix_from):
            if part is not None and part.lut and part.lut not in luts:
                luts[part.lut] = f"_lut{len(luts)}.cube"
                shutil.copyfile(part.lut, folder / luts[part.lut])

    def render(segs: Sequence[Segment], outs: Sequence[Path], name: str) -> str | None:
        """Render these segments in one ffmpeg process. Returns the error, or None."""
        script = folder / f"_filters_{name}.txt"
        try:
            proc = run(batch_cmd(segs, outs, fps, size, preset, crf, script, luts), cwd=folder)
        finally:
            script.unlink(missing_ok=True)
        if proc.returncode == 0 and all(o.is_file() and o.stat().st_size for o in outs):
            return None
        # seeking into phone clips makes the decoder complain harmlessly; skip those lines
        lines = [ln for ln in proc.stderr.splitlines() if not _DECODER_NOISE.search(ln)]
        return "\n".join(lines).strip()[-400:] or f"exit code {proc.returncode}"

    def one(batch: tuple[Sequence[Segment], Sequence[Path], int]) -> int:
        segs, outs, b = batch
        if render(segs, outs, str(b)) is not None:
            # usually a PC short of memory: try again one clip at a time
            for k, (seg, out) in enumerate(zip(segs, outs, strict=True)):
                error = render([seg], [out], f"{b}_{k}")
                if error is not None:
                    raise ExportError(f"ffmpeg failed rendering {seg.label} "
                                      f"({Path(seg.clip_path).name}): {error}")
        return len(segs)

    with ThreadPoolExecutor(max_workers=config.RENDER_WORKERS) as pool:
        for k in pool.map(one, batches):
            done += k
            progress(f"rendered {done}/{len(segments)}")


def count_frames(path: Path) -> int:
    """Frame count from the MP4 index, read in-process with PyAV (installed with
    faster-whisper). Falls back to ffprobe packet counting."""
    try:
        import av

        with av.open(str(path)) as container:
            frames = int(container.streams.video[0].frames)
        if frames > 0:
            return frames
    except Exception:  # PyAV missing or can't read the file: use ffprobe below
        pass
    ffprobe = require_tool("ffprobe")
    proc = run([ffprobe, "-v", "error", "-select_streams", "v:0", "-count_packets",
                "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", str(path)])
    try:
        return int(proc.stdout.strip().splitlines()[0])
    except (ValueError, IndexError) as exc:
        raise ExportError(f"Could not count frames in {path.name}") from exc


def media_duration(path: Path) -> float:
    try:
        import av

        with av.open(str(path)) as container:
            if container.duration:
                return float(container.duration) / 1_000_000
    except Exception:  # fall back to ffprobe
        pass
    ffprobe = require_tool("ffprobe")
    proc = run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                str(path)])
    try:
        return float(proc.stdout.strip())
    except ValueError as exc:
        raise ExportError(f"Could not read the duration of {path.name}") from exc
