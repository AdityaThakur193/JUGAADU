"""Thresholds and defaults. Every value is commented so it can be tuned without reading code."""

from __future__ import annotations

import os
from fractions import Fraction
from pathlib import Path

# Where jobs live. Override with --workdir or the VREC_WORKDIR env var.
DEFAULT_WORKDIR = Path(os.environ.get("VREC_WORKDIR", "workdir"))


def state_dir() -> Path:
    """Per-user state (last export info for the Resolve check). Override with VREC_STATE_DIR.

    The in-Resolve script always reads ~/.vrec, so only override this for tests.
    """
    return Path(os.environ.get("VREC_STATE_DIR") or Path.home() / ".vrec")

# --- ingest / download -------------------------------------------------------

# yt-dlp format selector: prefer H.264 video + AAC audio in MP4 (best editor compatibility),
# fall back to anything mergeable.
YTDLP_FORMAT = (
    "bv*[vcodec^=avc1]+ba[ext=m4a]/b[ext=mp4][vcodec^=avc1]/bv*[ext=mp4]+ba[ext=m4a]/bv*+ba/b"
)

# Streaming services that use DRM. We refuse these outright (no copy-protection bypass).
DRM_HOST_SUFFIXES = (
    "netflix.com",
    "primevideo.com",
    "hotstar.com",
    "jiocinema.com",
    "disneyplus.com",
    "hulu.com",
    "max.com",
    "hbomax.com",
    "sonyliv.com",
    "zee5.com",
    "tv.apple.com",
    "peacocktv.com",
    "paramountplus.com",
    "crunchyroll.com",
    "open.spotify.com",
)
# amazon.com hosts both shop pages and Prime Video; only refuse the video paths.
DRM_AMAZON_PATH_MARKERS = ("/gp/video", "/video/detail")

# --- ingest / normalize ------------------------------------------------------

# If avg_frame_rate differs from r_frame_rate by more than this fraction, treat as VFR.
VFR_TOLERANCE = 0.01

# Standard frame rates we snap to when converting VFR -> CFR.
STANDARD_FPS: tuple[Fraction, ...] = (
    Fraction(24000, 1001),
    Fraction(24),
    Fraction(25),
    Fraction(30000, 1001),
    Fraction(30),
    Fraction(50),
    Fraction(60000, 1001),
    Fraction(60),
)
# Snap to a standard rate only if within this fraction of it; otherwise round to integer fps.
FPS_SNAP_TOLERANCE = 0.03

# Codecs / pixel formats we can stream-copy; anything else is re-encoded for editor safety.
COPY_VIDEO_CODECS = ("h264",)
COPY_PIX_FMTS = ("yuv420p", "yuvj420p")
COPY_AUDIO_CODECS = ("aac",)

# Re-encode settings for normalization (visually lossless, fast).
X264_PRESET = "veryfast"
X264_CRF = 18
AUDIO_BITRATE = "192k"
AUDIO_SAMPLE_RATE = 48000

# Common aspect ratios; a measured ratio within this tolerance is labelled with the nice name.
ASPECT_NAMES: tuple[tuple[str, Fraction], ...] = (
    ("9:16", Fraction(9, 16)),
    ("16:9", Fraction(16, 9)),
    ("1:1", Fraction(1, 1)),
    ("4:5", Fraction(4, 5)),
    ("5:4", Fraction(5, 4)),
    ("4:3", Fraction(4, 3)),
    ("3:4", Fraction(3, 4)),
    ("21:9", Fraction(21, 9)),
    ("2:1", Fraction(2, 1)),
)
ASPECT_TOLERANCE = 0.02

# --- analyze / audio ---------------------------------------------------------

# Sample rate for audio.wav (mono). librosa works at this rate; whisper resamples itself.
ANALYSIS_SR = 22050
# librosa hop length (samples) for onset/beat analysis. 512 @ 22050 Hz = 23 ms resolution.
BEAT_HOP = 512
# Energy curve resolution in seconds (RMS window hop).
ENERGY_HOP_S = 0.05
# Beats per bar assumed when estimating downbeats (most pop/edit music is 4/4).
BEATS_PER_BAR = 4
# "Strong beat" if onset strength on beats is this many times the average onset strength.
STRONG_BEAT_RATIO = 1.5

# --- analyze / picture area (bars around the picture) -------------------------

# Frames sampled across the video, and the width they are scaled to.
BAR_SAMPLES = 40
BAR_SAMPLE_WIDTH = 360
# A line of pixels is bar when all but this share of them stay within this many grey levels
# (0-255) of one colour for the whole video.
BAR_TOLERANCE = 10.0
BAR_MAX_NOISE = 0.01
# Bars that take less than 1 - this of the frame aren't worth handling.
BAR_MIN_SHARE = 0.92

# --- analyze / shots ---------------------------------------------------------

# Bump when shot detection changes, so older cached results are measured again.
SHOTS_VERSION = 5
# A cut is a one-frame jump to another scene. The change into the frame (mean colour
# difference, 0-1) is the biggest nearby, at least this big...
JUMP_MIN = 0.02
# ...this many times the typical change in the frames around it...
JUMP_RATIO = 2.3
# (frames that change less than this only repeat the one before and don't count)...
REPEATED_FRAME = 0.002
# ...and the outlines of the picture no longer match (1 = same scene, moved a little; about 0 =
# unrelated). Comparing outlines ignores light: a flash, a shadow or the exposure shifting is
# not a cut. Measured on 12 reels: cuts stay under 0.5 apart from a few with text on top, while
# light changes and jolts score above it.
SAME_SCENE = 0.5
# A very clean jump (this ratio) may keep more in common: text or a frame that stays on screen.
JUMP_RATIO_CLEAN = 3.0
SAME_SCENE_CLEAN = 0.7
# Between two fast-moving shots the jump stands out less, but nothing matches at all.
JUMP_RATIO_BUSY = 1.6
SAME_SCENE_BUSY = 0.22
# Plain colour cards and graphics share outlines, so a very clean jump (this ratio) is also a cut
# when the tint (Lab a/b, 0-255) changes by CARD_TINT over at least CARD_SHARE of the picture.
# Brightness alone never counts: that is a light going on.
CARD_RATIO = 8.0
CARD_TINT = 18.0
CARD_SHARE = 0.4
# A picture whose pixels vary less than this (0-255) is a blank card.
CARD_PLAIN = 4.0
# Long side of the frames compared, and how far (share of the frame) the camera may move.
JUMP_FRAME_SIZE = 160
SAME_SCENE_REACH = 0.14
# Shortest shot we accept, in frames. Fast edits can have 4-6 frame shots.
MIN_SHOT_FRAMES = 4
# Soft transitions (see analyze/soft_cuts.py): pictures this far apart (seconds) are compared...
SOFT_SPANS_S = (0.27, 0.5)
# ...on frames with this long side.
SOFT_FRAME_SIZE = 200
# A followed point still counts when its surroundings match this well (1 = identical).
SOFT_POINT_MATCH = 0.55
# A flash of up to this many frames (at 30 fps) is skipped while following points.
SOFT_FLASH_FRAMES = 3
# Across a transition fewer than this share of the points survive, and points, outlines and
# colours together drop by at least SOFT_DROP compared with the shots on both sides. On reels
# with ten kinds of known transitions this finds 17 in 20.
SOFT_POINTS_LEFT = 0.15
# Simple pictures keep a few points by chance: up to this share is fine when the shots on both
# sides keep far more of theirs.
SOFT_POINTS_CHANCE = 0.25
SOFT_CLEAR_DROP = 0.55
SOFT_DROP = 0.25
# Transitions closer than this (seconds) are one; the clearest wins. None this close to a hard
# cut either: that is the new shot's own opening move or fade-in.
SOFT_CUT_MERGE_S = 0.5
# Videos longer than this many frames are checked at fewer points, to stay fast.
SOFT_LONG_FRAMES = 5400
# A soft cut that is a fade through black moves to the darkest moment within this reach, if
# that moment is at most this bright (0-255).
FADE_CENTRE_REACH_S = 0.7
FADE_BLACK_LEVEL = 14.0
# Frame size for motion-energy sampling (tiny = fast; we only need relative motion).
MOTION_SAMPLE_SIZE = (64, 36)

# --- analyze / speed estimate (v2, always labelled an estimate) ---------------

# Width of the grayscale frames used for optical flow (height keeps the aspect ratio).
SPEED_FLOW_WIDTH = 160
# Above this many frames, optical flow runs on every Nth frame pair only (duplicate-frame
# detection still looks at every pair).
SPEED_MAX_FLOW_PAIRS = 12000
# Shots shorter than this (frames) get no estimate.
SPEED_MIN_FRAMES = 12
# Mean flow (pixels per frame at SPEED_FLOW_WIDTH) below this = static shot, no estimate.
SPEED_STATIC_FLOW = 0.15
# A frame pair whose mean absolute difference is below this (0..1) is a repeated frame.
SPEED_DUP_DIFF = 0.0025
# Share of repeated frames in a moving shot that suggests frame-repeat slow motion.
SPEED_DUP_MIN_SHARE = 0.2
# Longest run of repeated frames that still counts as slow motion (3 = 0.25x); longer runs
# are a held / frozen frame.
SPEED_MAX_REPEAT_RUN = 3
# A ramp needs at least this many moving frames (shorter shots are too noisy)...
SPEED_RAMP_MIN_FRAMES = 20
# ...and motion that changes steadily: |rank correlation with time| at least this.
SPEED_RAMP_MIN_RHO = 0.75
# Motion at the end vs the start of a shot (ratio) that counts as a speed ramp...
SPEED_RAMP_RATIO = 2.0
# ...and the ratio that makes it a medium-confidence ramp.
SPEED_RAMP_RATIO_STRONG = 3.0
# If at least this share of moving shots repeat frames, the whole source looks frame-rate
# converted (e.g. 24 -> 30 fps) and repeats are treated as the baseline, not slow motion.
SPEED_GLOBAL_DUP_SHARE = 0.6
# A shot "repeats frames" for that check when at least this share of its pairs repeat
# (24 -> 30 fps repeats 1 frame in 5 = 20%; 25 -> 30 is 1 in 6).
SPEED_GLOBAL_DUP_MIN = 0.1
# ...and only if their median share looks like a conversion, not slow motion (0.5x = 50%).
SPEED_FPS_CONV_MAX = 0.25  # used only when the video's fps is unknown
# With a known fps, a repeat share within SPEED_FPS_CONV_TOL of 1 - src/fps for one of these
# source rates counts as a conversion (30 -> 60 fps repeats 50%).
SPEED_COMMON_SOURCE_FPS = (23.976, 24.0, 25.0, 29.97, 30.0)
SPEED_FPS_CONV_TOL = 0.05

# Lyrics: with a strong beat and less than this share of the video covered by words,
# Whisper is retried on the Demucs vocal stem (when Demucs is installed).
LYRICS_RETRY_MAX_SHARE = 0.1

# --- analyze / caption style estimate (v2) ---------------------------------------

# Frames sampled to find on-screen text (spread over caption lines, else the whole video).
TEXT_SAMPLES = 32
# Width the sampled frames are scaled to.
TEXT_SAMPLE_WIDTH = 360
# A text line is between these shares of the frame height.
TEXT_MIN_LINE_FRAC = 0.015
TEXT_MAX_LINE_FRAC = 0.12
# Pixels whose grey level varies less than this across samples are static overlays (logos,
# watermarks) and are ignored.
TEXT_STATIC_STD = 6.0
# Share of sampled frames that need text in the band for low / medium / high confidence.
TEXT_COVERAGE_LOW = 0.25
TEXT_COVERAGE_MEDIUM = 0.4
TEXT_COVERAGE_HIGH = 0.6
# Share of all text-like boxes that must fall in the caption band (busy texture scatters
# boxes everywhere: 21% on a real music edit without captions vs 100% with captions)...
TEXT_MIN_BAND_SHARE = 0.5
# ...and the share needed for high confidence.
TEXT_HIGH_BAND_SHARE = 0.75
# A second band at least this far away (share of frame height) and nearly as busy makes the
# estimate ambiguous (no result).
TEXT_AMBIGUOUS_GAP = 0.25
# A caption band taller than this many text lines is texture, not captions (a real music
# edit without captions chained into a 15-line "band").
TEXT_MAX_BAND_LINES = 4

# --- style (transitions, zoom, slow motion, colour match) -----------------------

# Reading on is faster than seeking for gaps up to this many frames.
STYLE_MAX_STEP = 60
# Width of the reference frames measured for style (small is fast; it's statistics).
STYLE_FRAME_WIDTH = 192
# Style reads at most this many reference frames (about 9 minutes at 30 fps).
STYLE_MAX_FRAMES = 16000
# Look this far (seconds) either side of a cut for a transition.
STYLE_TRANSITION_WINDOW_S = 0.6
# Brightness jump (0-255) that makes a flash (dip to white) or a dip to black.
STYLE_FLASH_DELTA = 45.0
# Fade through black: the scene around the cut is at least this bright (0-255), and the
# darkest frame near the cut is below STYLE_DIP_DARK and below this share of the scene.
STYLE_DIP_MIN_SCENE = 18.0
STYLE_DIP_DARK = 12.0
STYLE_DIP_RATIO = 0.35
# A fade passes through at least this many in-between frames (a cut to a dark shot doesn't).
STYLE_FADE_MIN_FRAMES = 3
# A fade-in or fade-out covers at most this share of a slot.
STYLE_MAX_FADE_SHARE = 0.5
# Dissolve test: compare frames this far (seconds) either side of the cut; every frame between
# must be a mix of the two within this error (share of their difference), and the two sides
# must differ by at least this much (0-255 rms) for there to be anything to dissolve.
STYLE_BLEND_REACH_S = (0.15, 0.3, 0.5)
STYLE_BLEND_MAX_ERROR = 0.12
STYLE_BLEND_MIN_CHANGE = 12.0
# Width of the tiny frames kept in memory for that test (about 4 KB each).
STYLE_THUMB_WIDTH = 48
# Transition length limits.
STYLE_MIN_TRANSITION_FRAMES = 4
STYLE_MAX_TRANSITION_S = 1.0
# A shot zooms if its scale changes by at least this share; zoom is clamped to this range.
STYLE_MIN_ZOOM = 0.03
STYLE_ZOOM_RANGE = (0.85, 1.18)
# A zoom added in the edit scales the whole picture evenly. Driving or walking forward doesn't:
# near things grow faster. At least this share of the tracked points must agree.
STYLE_ZOOM_MIN_AGREE = 0.85
# Zoom steps whose brightness changes by more than this share are inside a fade and ignored;
# at least STYLE_ZOOM_MIN_STEPS of a shot's steps must be usable.
STYLE_ZOOM_MAX_FADE = 0.12
STYLE_ZOOM_MIN_STEPS = 0.4
# Slowest speed copied from the reference's slow motion.
STYLE_MIN_SPEED = 0.4
# Colour match: on/off, LUT strength (0 = none, 1 = full statistical match), LUT size.
STYLE_COLOUR_MATCH = True
STYLE_LUT_STRENGTH = 0.5
STYLE_LUT_SIZE = 17
# The Resolve script exports check frames for at most this many clips and transitions.
PROOF_MAX_CLIPS = 12
# Frames sampled per reference shot, and the darkest / flattest shot (Lab L mean and spread,
# 0-255) that still has a look worth copying. The match moves brightness at most this far.
STYLE_COLOUR_SAMPLES = 6
STYLE_LUT_MIN_REF_L = 20.0
STYLE_LUT_MIN_REF_SPREAD = 6.0
STYLE_LUT_MAX_SHIFT_L = 45.0

# --- analyze / speech --------------------------------------------------------

# faster-whisper model: tiny / base / small / medium / large-v3. small handles Hindi/Hinglish
# reasonably on CPU; use medium or large-v3 for better accuracy if you have time / a GPU.
WHISPER_MODEL = "small"
# "cpu" works everywhere. Set VREC_WHISPER_DEVICE=cuda once NVIDIA's CUDA 12 cuBLAS + cuDNN 9
# libraries are installed (pip install nvidia-cublas-cu12 nvidia-cudnn-cu12) for a big speedup.
WHISPER_DEVICE = os.environ.get("VREC_WHISPER_DEVICE", "cpu")
# int8 is fast on CPU; float16 is the usual choice on GPU.
WHISPER_COMPUTE_TYPE = "int8" if WHISPER_DEVICE == "cpu" else "float16"
# Caption line limits for vertical / square video.
CAPTION_MAX_WORDS = 5
CAPTION_MAX_S = 1.8
# Wider lines for 16:9 and wider.
CAPTION_MAX_WORDS_WIDE = 8
CAPTION_MAX_S_WIDE = 2.6
# Whisper invents words when it can't make out singing. Nothing is captioned when the average
# word confidence is under the first value; single lines need the second. (Real lyrics
# measured 0.60 and 0.66 here, invented ones 0.18.)
CAPTION_MIN_CONFIDENCE = 0.45
CAPTION_MIN_LINE_CONFIDENCE = 0.3
# A pause longer than this always starts a new caption line.
CAPTION_PAUSE_MS = 250

# --- analyze / timing --------------------------------------------------------

# A cut counts as on the beat if within this many frames of a beat.
ON_BEAT_FRAMES = 2

# --- analyze / mode detection ------------------------------------------------

# Longer than this (seconds) -> long-form.
LONG_FORM_MIN_S = 180.0
# Speech share at or above this -> speech-driven (talking-head candidate).
TALKING_HEAD_MIN_SPEECH = 0.35
# Talking heads have few scene changes: at most this many cuts per minute.
TALKING_HEAD_MAX_CUTS_PER_MIN = 20.0
# Music edits: speech share below this.
MUSIC_EDIT_MAX_SPEECH = 0.35

# --- analyze / sections ------------------------------------------------------

# Window size (s) for pacing/energy analysis when splitting into sections.
SECTION_WINDOW_S = 5.0
# Minimum section length (s).
SECTION_MIN_S = 15.0
# Start a new section when window energy or cut rate changes by more than this fraction.
SECTION_CHANGE = 0.35
# ...and only if the absolute change is at least this big (avoids splitting on noise near 0).
SECTION_MIN_ENERGY_DELTA = 0.15
SECTION_MIN_CUT_RATE_DELTA = 0.25  # cuts per second
# A detected section boundary may move this far (seconds) to land on a cut or speech pause.
SECTION_SNAP_S = 2.5
# Chapter-based sections shorter than this (seconds) merge into a neighbour.
CHAPTER_MIN_S = 1.0
# Silence between two words (seconds) that counts as a pause.
SECTION_PAUSE_S = 0.35
# Labels: energy (normalized 0..1) and pacing (average shot length, seconds).
ENERGY_LOW_MAX = 0.33
ENERGY_HIGH_MIN = 0.66
PACING_FAST_MAX_S = 1.0
PACING_SLOW_MIN_S = 3.0

# --- assemble / clip index + mapping -------------------------------------------

# File types picked up from --clips (case-insensitive).
CLIP_EXTENSIONS = (".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm", ".mts", ".mxf")
# Clips longer than this many frames get their motion curve sampled every Nth frame
# (keeps clip_index.json small and indexing fast for long recordings).
CLIP_MOTION_MAX_SAMPLES = 3000
# Bump when the clip measurements change, so older clip_index.json entries are redone.
CLIP_INDEX_VERSION = 2
# Moment scoring: long side of the frames measured, decoder threads per clip, clips at once.
MOMENT_FRAME_SIZE = 320
MOMENT_THREADS = 3
MOMENT_WORKERS = 4
# Measurements are averaged over this long (seconds).
MOMENT_SMOOTH_S = 0.3
# Each property as (good, bad): full marks up to `good`, none from `bad`.
MOMENT_SPEED = (0.25, 1.1)  # steady camera movement, frame widths per second
MOMENT_WOBBLE = (0.08, 0.45)  # jerky movement on top of it, frame widths per second
MOMENT_SHARP = (0.04, 0.01)  # edge strength / contrast (misty and dawn scenes sit at 0.04)
MOMENT_SHARP_REL = (0.6, 0.25)  # the same, against the clip's own sharpest frames
MOMENT_LIGHT = (35.0, 10.0)  # mean brightness, 0-255
MOMENT_DARK = (0.6, 0.92)  # share of near-black pixels
MOMENT_BLOWN = (0.12, 0.45)  # share of pure white pixels
MOMENT_DETAIL = (0.3, 0.08)  # share of the picture with any texture
MOMENT_TEXTURE = 1.5
# A tiny picture (LOOK_GRID x LOOK_GRID) is kept every LOOK_EVERY_S to recognise scenery.
LOOK_GRID = 6
LOOK_EVERY_S = 0.5
# Slowest allowed playback when a clip is shorter than its slot: 0.8 = a 1.25x slow-down.
MIN_CLIP_SPEED = 0.8
# Spare footage (seconds) the mapper leaves before and after each chosen window when the
# clip is long enough (transitions borrow frames from it).
MAP_HANDLE_S = 0.5
# Beat snapping: move a cut to the nearest beat if it is within this many frames...
SNAP_MAX_FRAMES = 3
# ...but never make a slot shorter than this (slots already shorter are left alone).
MIN_SLOT_FRAMES = 6
# Choosing clips: moments scoring under this are only used when nothing better is left.
GOOD_MOMENT = 0.45
# What counts besides quality (0-1): colour, matching the slot's motion, and the penalties for
# scenery that was already shown and for a clip that has to be slowed down.
PICK_APPEAL = 0.35
PICK_MOTION = 0.25
PICK_SEEN = 0.5
PICK_SLOWED = 0.3
# Two moments closer than SAME_LOOK (see moments.look_distance) show the same scene; beyond
# OTHER_LOOK they have nothing in common. In between, the penalty fades out.
SAME_LOOK = 14.0
OTHER_LOOK = 30.0
# Scores this close count as equal; the seed picks between them.
PICK_BUCKET = 0.04
# Default random seed for tie-breaking (same seed + same inputs = same mapping.json).
DEFAULT_SEED = 7
# Motion-energy scores are compared as ranks (0 = calmest, 1 = busiest) in buckets this wide,
# so near-equal candidates count as ties and the seed picks between them.
MOTION_RANK_BUCKET = 0.1
# Two aspect ratios count as "the same" within this fraction (then fit = fill).
FIT_ASPECT_TOLERANCE = 0.03
# Talking-head mode: B-roll inserts go on every Nth slot (starting with the 2nd) and are at
# most this long, so the speaker stays on screen most of the time.
BROLL_EVERY = 2
BROLL_MAX_S = 2.0

# --- export --------------------------------------------------------------------------

# Preview: short side in pixels (540 = "540p"), and x264 settings.
PREVIEW_SHORT_SIDE = 540
PREVIEW_PRESET = "ultrafast"
PREVIEW_CRF = 28
# Font for burned-in preview captions. Nirmala UI ships with Windows and covers Devanagari.
PREVIEW_FONT = "Nirmala UI"
# Segments rendered per ffmpeg process. Each ffmpeg launch can cost seconds on Windows
# (antivirus scans the large static build), so clips are rendered in batches.
RENDER_BATCH = 8
# Decoder threads per clip: each batch opens many clips at once, and by default every one of
# them would take a thread (and memory) per processor core.
RENDER_DECODE_THREADS = 2
# Parallel ffmpeg processes when rendering previews.
RENDER_WORKERS = max(1, min(4, (os.cpu_count() or 2) // 2))

# Frame rates timecode can express; clips with any other rate are described by the nearest.
STANDARD_RATES = ((24000, 1001), (24, 1), (25, 1), (30000, 1001), (30, 1), (48, 1), (50, 1),
                  (60000, 1001), (60, 1))

# --- long-form -----------------------------------------------------------------------

# Audio longer than this (seconds) is beat-tracked in chunks to keep memory flat.
AUDIO_CHUNK_S = 300.0
# Overlap between audio chunks (seconds); beats in the overlap come from the chunk where they
# are furthest from the edge.
AUDIO_CHUNK_OVERLAP_S = 15.0
