"""Generate small test videos with known truth (cut frames, BPM, fps) using ffmpeg."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path


@dataclass(frozen=True)
class Truth:
    path: Path
    fps: Fraction
    width: int
    height: int
    frames: int
    cut_every: int
    bpm: float | None
    rotation: int = 0
    cut_frames: list[int] = field(default_factory=list)


# Neighbours differ strongly in hue AND brightness, so every cut is unambiguous.
PALETTE = ("red", "blue", "yellow", "black", "green", "white", "magenta", "navy", "orange",
           "teal", "pink", "darkgreen")


def _ffmpeg(*args: str) -> None:
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"fixture ffmpeg failed: {proc.stderr}")


def make_cut_video(
    path: Path,
    fps: Fraction = Fraction(30000, 1001),
    size: tuple[int, int] = (320, 180),
    cut_every: int = 30,
    shots: int = 6,
    bpm: float | None = 120.0,
    vcodec: str = "libx264",
) -> Truth:
    """Solid colours from a high-contrast palette that hard-cut every `cut_every` frames,
    with a 1 kHz click track at `bpm` (or no audio when bpm is None)."""
    frames = cut_every * shots
    w, h = size
    rate = f"{fps.numerator}/{fps.denominator}"
    parts = [
        f"color=c={PALETTE[i % len(PALETTE)]}:s={w}x{h}:r={rate},"
        f"trim=end_frame={cut_every},setpts=PTS-STARTPTS[v{i}]"
        for i in range(shots)
    ]
    graph = ";".join(parts) + ";" + "".join(f"[v{i}]" for i in range(shots)) + \
        f"concat=n={shots}:v=1:a=0[vout]"
    args: list[str] = []
    if bpm is not None:
        period = 60.0 / bpm
        args += ["-f", "lavfi", "-i",
                 f"aevalsrc=0.8*sin(2*PI*1000*t)*lt(mod(t\\,{period})\\,0.03):s=48000"]
    args += ["-filter_complex", graph, "-map", "[vout]"]
    if bpm is not None:
        args += ["-map", "0:a"]
    args += ["-frames:v", str(frames), "-c:v", vcodec]
    if vcodec == "libx264":
        args += ["-pix_fmt", "yuv420p"]
    if bpm is not None:
        args += ["-c:a", "aac", "-shortest"]
    args.append(str(path))
    _ffmpeg(*args)
    return Truth(path=path, fps=fps, width=w, height=h, frames=frames, cut_every=cut_every,
                 bpm=bpm, cut_frames=[i * cut_every for i in range(1, shots)])


def make_vfr(src: Truth, path: Path) -> Path:
    """Keep the first 60 frames, then every 2nd frame, preserving timestamps -> VFR."""
    _ffmpeg("-i", str(src.path), "-vf", "select='if(lt(n\\,60)\\,1\\,not(mod(n\\,2)))'",
            "-fps_mode", "vfr", "-c:v", "libx264", "-c:a", "copy", str(path))
    return path


def make_rotated(src: Truth, path: Path, degrees: int = 90) -> Path:
    _ffmpeg("-display_rotation:v:0", str(degrees), "-i", str(src.path), "-c", "copy", str(path))
    return path


# Generated "my clips": different motion levels, frame rates and shapes.
CLIP_SOURCES: dict[str, str] = {
    "calm": "gradients=s={w}x{h}:r={r}:speed=0.002",
    "pattern": "testsrc2=s={w}x{h}:r={r}",
    "busy": "life=s={w}x{h}:r={r}:mold=10:ratio=0.5:death_color=#203040:life_color=#f0c000",
    "zoom": "mandelbrot=s={w}x{h}:r={r}",
    "noise": "color=c=gray:s={w}x{h}:r={r},noise=alls=80:allf=t",
}


def make_clip(path: Path, kind: str, size: tuple[int, int], fps: Fraction,
              seconds: float, audio: bool = False) -> Path:
    w, h = size
    rate = f"{fps.numerator}/{fps.denominator}"
    src = CLIP_SOURCES[kind].format(w=w, h=h, r=rate)
    frames = round(Fraction(seconds).limit_denominator(1000) * fps)
    args = ["-f", "lavfi", "-i", src]
    if audio:
        args += ["-f", "lavfi", "-i", "sine=f=440:r=48000"]
    args += ["-frames:v", str(frames), "-c:v", "libx264", "-preset", "ultrafast",
             "-pix_fmt", "yuv420p"]
    args += ["-c:a", "aac", "-shortest"] if audio else ["-an"]
    args.append(str(path))
    _ffmpeg(*args)
    return path


def make_clip_folder(folder: Path) -> Path:
    """Seven clips with spaces in the names; one is too short for long slots."""
    folder.mkdir(parents=True, exist_ok=True)
    specs = [
        ("01 calm sky.mp4", "calm", (640, 360), Fraction(30), 6.0),
        ("02 test pattern.mp4", "pattern", (640, 360), Fraction(25), 5.0),
        ("03 busy vertical.mp4", "busy", (360, 640), Fraction(30), 8.0),
        ("04 slow zoom square.mp4", "zoom", (480, 480), Fraction(24), 4.0),
        ("05 static noise.mp4", "noise", (640, 360), Fraction(30000, 1001), 5.0),
        ("06 short pattern.mp4", "pattern", (640, 360), Fraction(30), 0.6),
        ("07 long calm.mov", "calm", (640, 360), Fraction(30), 12.0),
    ]
    for name, kind, size, fps, secs in specs:
        if not (folder / name).is_file():
            make_clip(folder / name, kind, size, fps, secs)
    return folder


MOTION_SHOTS = (
    # (name, frames, per-frame velocity in px of the 320-wide source; None = repeat frame)
    ("static", 30),
    ("constant", 45),
    ("slowmo", 60),
    ("ramp_up", 60),
    ("ramp_down", 60),
)


def _velocities(name: str, frames: int) -> list[float]:
    import numpy as np

    if name == "static":
        return [0.0] * frames
    if name == "constant":
        return [4.0] * frames
    if name == "slowmo":  # 6 px every other frame, repeated frames in between = 0.5x of 6 px
        return [6.0 if i % 2 == 0 else 0.0 for i in range(frames)]
    ramp = list(np.linspace(1.0, 9.0, frames))
    return ramp if name == "ramp_up" else ramp[::-1]


def make_motion_video(path: Path, fps: int = 30, size: tuple[int, int] = (320, 180)
                      ) -> tuple[Path, list[int], list[str]]:
    """A panning textured image per shot with known speed behaviour. Each shot uses a
    different texture so the cuts are clear. Returns (path, cut frames, shot names)."""
    import cv2
    import numpy as np

    w, h = size
    frames: list[bytes] = []
    cuts: list[int] = []
    names: list[str] = []
    for k, (name, n) in enumerate(MOTION_SHOTS):
        rng = np.random.default_rng(k + 1)
        tex = rng.integers(0, 256, (h + 40, w * 4), dtype=np.uint8)
        tex = cv2.GaussianBlur(tex, (0, 0), 3)
        tex = cv2.normalize(tex, None, 0, 255, cv2.NORM_MINMAX)
        tex = cv2.cvtColor(tex, cv2.COLOR_GRAY2BGR)
        tex[:, :, k % 3] = 255 - tex[:, :, k % 3]  # tint so neighbours differ in colour
        if frames:
            cuts.append(len(frames))
        names.append(name)
        x = 0.0
        for v in _velocities(name, n):
            x += v
            xi = int(round(x))
            frames.append(np.ascontiguousarray(tex[20:20 + h, xi:xi + w]).tobytes())
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo",
           "-pix_fmt", "bgr24", "-s", f"{w}x{h}", "-r", str(fps), "-i", "-",
           "-c:v", "libx264", "-crf", "12", "-pix_fmt", "yuv420p", str(path)]
    proc = subprocess.run(cmd, input=b"".join(frames), capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError(f"fixture ffmpeg failed: {proc.stderr.decode(errors='replace')}")
    return path, cuts, names


CAPTION_WORDS = ("HELLO there", "this is", "A TEST", "of captions", "moving BG", "SIX words",
                 "seven here", "eight now", "nine done", "TEN last")


def make_text_video(path: Path, captions: bool = True, size: tuple[int, int] = (360, 640),
                    seconds: int = 10, fps: int = 30) -> tuple[Path, float, float]:
    """Panning texture with a static 'LOGO' watermark top-left and (optionally) white
    outlined captions that change every second, centred at 80% of the height.
    Returns (path, caption centre y fraction, caption text height fraction)."""
    import cv2
    import numpy as np

    w, h = size
    rng = np.random.default_rng(5)
    tex = cv2.GaussianBlur(rng.integers(0, 256, (h, w * 6), dtype=np.uint8), (0, 0), 6)
    tex = cv2.normalize(tex, None, 40, 200, cv2.NORM_MINMAX)
    font, scale, thick = cv2.FONT_HERSHEY_DUPLEX, 1.1, 2
    (_, text_h), _ = cv2.getTextSize("HELLO", font, scale, thick)
    base_y = int(0.8 * h + text_h / 2)
    frames: list[bytes] = []
    for n in range(seconds * fps):
        x0 = (n * 7) % (w * 5)
        img = cv2.cvtColor(np.ascontiguousarray(tex[:, x0:x0 + w]), cv2.COLOR_GRAY2BGR)
        cv2.putText(img, "LOGO", (10, 40), font, 0.9, (255, 255, 255), 2, cv2.LINE_AA)
        if captions:
            word = CAPTION_WORDS[(n // fps) % len(CAPTION_WORDS)]
            (tw, _), _ = cv2.getTextSize(word, font, scale, thick)
            org = ((w - tw) // 2, base_y)
            cv2.putText(img, word, org, font, scale, (0, 0, 0), thick + 4, cv2.LINE_AA)
            cv2.putText(img, word, org, font, scale, (255, 255, 255), thick, cv2.LINE_AA)
        frames.append(img.tobytes())
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo",
           "-pix_fmt", "bgr24", "-s", f"{w}x{h}", "-r", str(fps), "-i", "-",
           "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p", str(path)]
    proc = subprocess.run(cmd, input=b"".join(frames), capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError(f"fixture ffmpeg failed: {proc.stderr.decode(errors='replace')}")
    return path, (base_y - text_h / 2) / h, text_h / h


def add_chapters(src: Path, dst: Path, chapters: list[tuple[float, float, str]]) -> Path:
    """Copy src with an MP4 chapter list (start_s, end_s, title)."""
    meta = dst.with_suffix(".ffmeta")
    lines = [";FFMETADATA1"]
    for start, end, title in chapters:
        lines += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={int(start * 1000)}",
                  f"END={int(end * 1000)}", f"title={title}"]
    meta.write_text("\n".join(lines) + "\n", encoding="utf-8")
    _ffmpeg("-i", str(src), "-i", str(meta), "-map_metadata", "1", "-map_chapters", "1",
            "-c", "copy", str(dst))
    return dst
