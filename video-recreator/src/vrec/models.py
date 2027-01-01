"""Typed data models. Frames + rational fps are the source of truth; seconds are display-only."""

from __future__ import annotations

from enum import StrEnum
from fractions import Fraction
from typing import Literal

from pydantic import BaseModel, Field


class Platform(StrEnum):
    YOUTUBE = "youtube"
    INSTAGRAM = "instagram"
    X = "x"
    FACEBOOK = "facebook"
    VIMEO = "vimeo"
    TIKTOK = "tiktok"
    LOCAL = "local"
    OTHER = "other"


class ProbeResult(BaseModel):
    """What ffprobe tells us about one media file."""

    path: str
    container: str
    duration_s: float
    video_codec: str
    pix_fmt: str | None
    coded_width: int
    coded_height: int
    rotation: int = Field(description="Display rotation in degrees, one of 0/90/180/270")
    width: int = Field(description="Display width after rotation")
    height: int = Field(description="Display height after rotation")
    fps_rational: tuple[int, int] = Field(description="r_frame_rate (num, den)")
    avg_fps_rational: tuple[int, int]
    is_vfr: bool
    frame_count: int
    has_audio: bool
    audio_codec: str | None
    audio_sample_rate: int | None
    chapters: list[Chapter] = Field(default_factory=list)

    @property
    def fps(self) -> Fraction:
        return Fraction(*self.fps_rational)


class NormalizeReport(BaseModel):
    action: Literal["copy", "audio-only", "transcode"]
    reasons: list[str]
    target_fps_rational: tuple[int, int]
    original: ProbeResult


class Chapter(BaseModel):
    """A chapter from the platform (YouTube) or the file's own chapter list."""

    start_s: float
    end_s: float
    title: str


class SourceInfo(BaseModel):
    """Matches the `source` block of blueprint.json."""

    platform: Platform
    url: str | None
    title: str | None
    uploader: str | None
    path: str = "source.mp4"
    fps_rational: tuple[int, int]
    width: int
    height: int
    aspect: str
    duration_s: float
    frame_count: int
    has_audio: bool
    section: str | None = None
    normalization: NormalizeReport
    chapters: list[Chapter] = Field(default_factory=list,
                                    description="In source.mp4 time (shifted for --section)")


class VideoMode(StrEnum):
    MUSIC_EDIT = "music-edit"
    TALKING_HEAD = "talking-head"
    LONG_FORM = "long-form"


class Energy(BaseModel):
    hop_s: float
    values: list[float]


class AudioAnalysis(BaseModel):
    bpm: float
    beats_s: list[float]
    beats_frame: list[int]
    downbeats_s: list[float]
    onsets_s: list[float]
    energy: Energy
    beat_strength: float = Field(description="onset strength on beats / mean onset strength")
    backend: str = "librosa"


class SpeedEstimate(BaseModel):
    """ESTIMATE of how the reference shot was retimed. Never exact; never used for mapping."""

    value: float = Field(default=1.0, description="Estimated playback speed (1.0 = normal or "
                         "unknown). Below 1 = slow motion made by repeating frames.")
    confidence: Literal["none", "low", "medium", "high"] = "none"
    ramp: Literal["none", "up", "down"] = Field(
        default="none", description="Motion gets faster (up) or slower (down) through the shot")
    ramp_ratio: float | None = Field(default=None, description="Motion at the end / at the start")
    duplicate_frames_pct: float | None = None
    freeze_pct: float | None = Field(default=None, description="Share of the shot that is a "
                                     "held (frozen) frame, when notable")
    note: str | None = None


class Shot(BaseModel):
    index: int
    start_frame: int
    end_frame: int = Field(description="Exclusive end frame")
    duration_s: float
    nearest_beat_s: float | None = None
    beat_offset_ms: float | None = None
    on_beat: bool = False
    motion_energy: float = 0.0
    speed_estimate: SpeedEstimate = Field(default_factory=SpeedEstimate)

    @property
    def frames(self) -> int:
        return self.end_frame - self.start_frame


class Word(BaseModel):
    text: str
    start_s: float
    end_s: float
    probability: float | None = None


class CaptionLine(BaseModel):
    text: str
    start_s: float
    end_s: float


class Speech(BaseModel):
    model: str
    language: str | None
    language_probability: float | None = None
    words: list[Word]


class Section(BaseModel):
    start_s: float
    end_s: float
    label: str
    title: str | None = Field(default=None, description="Chapter title, when from chapters")
    source: Literal["detected", "chapters"] = "detected"
    avg_shot_s: float
    avg_energy: float


class ModeInfo(BaseModel):
    value: VideoMode
    detected: VideoMode
    speech_share: float
    reason: str


class Stats(BaseModel):
    shot_count: int
    avg_shot_s: float
    cuts_per_min: float
    cuts_on_beat_pct: float | None


class CaptionStyle(BaseModel):
    """ESTIMATE of where on-screen text (burned-in captions) sits in the reference."""

    position: Literal["top", "middle", "bottom"]
    y_center_frac: float = Field(description="Text band centre, 0 = top edge, 1 = bottom edge")
    line_height_frac: float = Field(description="One text line's height / frame height")
    tone: Literal["light", "dark"] = Field(description="Text lighter or darker than its "
                                           "surroundings")
    coverage: float = Field(description="Share of sampled frames with text in that band")
    samples: int
    confidence: Literal["low", "medium", "high"]
    note: str = "estimate from sampled frames; static logos and watermarks are ignored"


class PictureArea(BaseModel):
    """Where the picture sits when the reference has bars around it (source pixels)."""

    x: int
    y: int
    width: int
    height: int


class Blueprint(BaseModel):
    version: int = 1
    source: SourceInfo
    mode: ModeInfo
    audio: AudioAnalysis | None
    shots: list[Shot]
    words: list[Word]
    caption_lines: list[CaptionLine]
    sections: list[Section]
    stats: Stats
    speech_language: str | None = None
    caption_style: CaptionStyle | None = None
    picture: PictureArea | None = Field(default=None, description="Set when the reference "
                                        "has black (or flat) bars around the picture")
    notes: list[str] = Field(default_factory=list)


class StageStatus(StrEnum):
    PENDING = "pending"
    DONE = "done"
    FAILED = "failed"


class JobInput(BaseModel):
    url: str | None = None
    file: str | None = None
    section: str | None = None


class Job(BaseModel):
    version: int = 1
    job_id: str
    created_at: str
    input: JobInput
    source: SourceInfo | None = None
    stages: dict[str, StageStatus] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


# --- clip mapping ----------------------------------------------------------------------


class FitMode(StrEnum):
    FILL = "fill"  # same aspect: scale to the frame
    FIT = "fit"  # different aspect: scale to fit inside, letterbox/pillarbox
    CROP_CENTER = "crop-center"  # different aspect: scale to cover, crop the middle


class ClipInfo(BaseModel):
    """One of my clips, probed once and cached in clip_index.json."""

    path: str = Field(description="Absolute path")
    name: str
    size_bytes: int
    mtime_ns: int
    fps_rational: tuple[int, int]
    frame_count: int
    duration_s: float
    width: int
    height: int
    aspect: str
    has_audio: bool
    motion_energy: float = Field(description="Mean frame difference over the whole clip, 0..1")
    motion: list[float] = Field(
        description="Per-frame motion (diff vs previous frame), sampled every `motion_step` frames"
    )
    motion_step: int = 1
    quality: list[float] = Field(default_factory=list, description="0 (blurry, dark, shaky or "
                                 "empty) to 1 (clean), on the same grid as `motion`")
    looks: list[list[int]] = Field(default_factory=list, description="A tiny Lab picture every "
                                   "LOOK_EVERY_S seconds, to recognise repeated scenery")
    index_version: int = 1

    @property
    def fps(self) -> Fraction:
        return Fraction(*self.fps_rational)


class Placement(BaseModel):
    """One clip on the timeline. Timeline frames use the sequence fps; in/out use the clip's."""

    index: int
    track: Literal["V1", "V2"] = "V1"
    role: Literal["slot", "a-roll", "b-roll", "reference"] = "slot"
    shot_index: int | None = None
    timeline_start: int
    timeline_end: int = Field(description="Exclusive")
    clip_path: str
    clip_name: str
    clip_fps_rational: tuple[int, int]
    clip_frame_count: int = Field(description="Total frames in the clip file")
    source_in: int = Field(description="First clip frame used (clip fps)")
    source_out: int = Field(description="Exclusive end clip frame (clip fps)")
    speed: float = Field(description="1.0 = normal; 0.8 = played at 80% (a 1.25x slow-down)")
    fit: FitMode
    clip_width: int = 0  # 0 = unknown (mapping from an older vrec)
    clip_height: int = 0
    slot_motion: float
    clip_motion: float
    reason: str

    @property
    def frames(self) -> int:
        return self.timeline_end - self.timeline_start


class SnapChange(BaseModel):
    cut_index: int
    from_frame: int
    to_frame: int


class StyleTransition(BaseModel):
    """A transition into the slot that starts at `at_frame` (timeline frames)."""

    at_frame: int
    kind: Literal["dissolve", "dip-white", "dip-black"]
    frames: int


class StyleClip(BaseModel):
    """Per V1 slot (by placement index): estimated zoom, speed and colour match."""

    index: int
    zoom_to: float = Field(default=1.0, description="Scale at the end vs the start of the slot")
    speed: float = 1.0
    lut: str | None = Field(default=None, description="Colour-match .cube for this slot")
    fade_in: int = Field(default=0, description="Frames the slot takes to come up from black")
    fade_out: int = Field(default=0, description="Frames the slot takes to go to black")


class StylePlan(BaseModel):
    """style.json: the reference's style, estimated, for the exporters and Resolve script."""

    version: int = 1
    transitions: list[StyleTransition] = Field(default_factory=list)
    clips: list[StyleClip] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class Mapping(BaseModel):
    version: int = 1
    job_id: str
    mode: VideoMode
    fps_rational: tuple[int, int]
    width: int
    height: int
    frame_count: int
    seed: int
    clips_dir: str | None
    snap: bool
    snaps: list[SnapChange] = Field(default_factory=list)
    bars: PictureArea | None = Field(default=None, description="Cover everything outside this "
                                     "area with black, like the reference")
    placements: list[Placement] = Field(description="V1, tiling [0, frame_count) exactly")
    inserts: list[Placement] = Field(default_factory=list, description="V2 B-roll inserts")
    warnings: list[str] = Field(default_factory=list)

    @property
    def fps(self) -> Fraction:
        return Fraction(*self.fps_rational)
