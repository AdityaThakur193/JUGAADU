from __future__ import annotations

import os
import shutil
from fractions import Fraction
from pathlib import Path

import pytest

from tests.fixtures import Truth, make_cut_video, make_rotated, make_vfr

if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
    pytest.exit("ffmpeg/ffprobe are required for tests (winget install Gyan.FFmpeg)", 2)


@pytest.fixture(scope="session", autouse=True)
def _isolated_state(tmp_path_factory: pytest.TempPathFactory) -> None:
    """Keep tests away from the real ~/.vrec (the Resolve check reads it)."""
    os.environ["VREC_STATE_DIR"] = str(tmp_path_factory.mktemp("state"))


@pytest.fixture(scope="session")
def media_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("media")


@pytest.fixture(scope="session")
def h_2997(media_dir: Path) -> Truth:
    """Horizontal 16:9 at 29.97 fps with a 120 BPM click track."""
    return make_cut_video(media_dir / "h_2997.mp4")


@pytest.fixture(scope="session")
def v_25(media_dir: Path) -> Truth:
    """Vertical 9:16 at 25 fps, 100 BPM."""
    return make_cut_video(media_dir / "v_25.mp4", fps=Fraction(25), size=(180, 320),
                          cut_every=25, bpm=100.0)


@pytest.fixture(scope="session")
def music_edit(media_dir: Path) -> Truth:
    """20 s at 30 fps, 120 BPM, a cut every 15 frames = every beat (all cuts on the beat)."""
    return make_cut_video(media_dir / "music_edit.mp4", fps=Fraction(30), cut_every=15,
                          shots=40, bpm=120.0)


@pytest.fixture(scope="session")
def music_2997(media_dir: Path) -> Truth:
    """40 s at 29.97 fps, 100 BPM, cut every 30 frames (cuts drift vs the beat grid)."""
    return make_cut_video(media_dir / "music_2997.mp4", cut_every=30, shots=40, bpm=100.0)


@pytest.fixture(scope="session")
def silent(media_dir: Path) -> Truth:
    """No audio stream at all."""
    return make_cut_video(media_dir / "silent.mp4", bpm=None)


@pytest.fixture(scope="session")
def mpeg4_mkv(media_dir: Path) -> Truth:
    """Non-H.264 codec in a non-MP4 container."""
    return make_cut_video(media_dir / "mpeg4.mkv", vcodec="mpeg4")


@pytest.fixture(scope="session")
def vfr_file(media_dir: Path, h_2997: Truth) -> Path:
    return make_vfr(h_2997, media_dir / "vfr.mp4")


@pytest.fixture(scope="session")
def rotated_file(media_dir: Path, h_2997: Truth) -> Path:
    return make_rotated(h_2997, media_dir / "rot90.mp4")


@pytest.fixture(scope="session")
def clips_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Seven generated clips in a folder whose name has a space."""
    from tests.fixtures import make_clip_folder

    return make_clip_folder(tmp_path_factory.mktemp("clips") / "my clips")
