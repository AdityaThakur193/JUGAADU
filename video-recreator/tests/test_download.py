from __future__ import annotations

from pathlib import Path

import pytest

from vrec.errors import DownloadError, DrmError, InputError, LoginRequiredError
from vrec.ingest import download as dl
from vrec.models import Platform
from vrec.timeutil import parse_section


@pytest.mark.parametrize(
    ("url", "platform"),
    [
        ("https://www.youtube.com/watch?v=abc", Platform.YOUTUBE),
        ("https://youtu.be/abc", Platform.YOUTUBE),
        ("https://m.youtube.com/shorts/abc", Platform.YOUTUBE),
        ("https://www.instagram.com/reel/Df1_MxXpkx4/", Platform.INSTAGRAM),
        ("https://x.com/user/status/1", Platform.X),
        ("https://twitter.com/user/status/1", Platform.X),
        ("https://fb.watch/xyz", Platform.FACEBOOK),
        ("https://vimeo.com/123", Platform.VIMEO),
        ("https://www.tiktok.com/@a/video/1", Platform.TIKTOK),
        ("https://example.com/video.mp4", Platform.OTHER),
        ("https://notyoutube.com/x", Platform.OTHER),
    ],
)
def test_detect_platform(url: str, platform: Platform) -> None:
    assert dl.detect_platform(url) == platform


@pytest.mark.parametrize(
    "url",
    [
        "https://www.netflix.com/watch/123",
        "https://www.hotstar.com/in/movies/x",
        "https://www.primevideo.com/detail/x",
        "https://www.amazon.com/gp/video/detail/B0X",
        "https://tv.apple.com/show/x",
    ],
)
def test_drm_refused(url: str) -> None:
    with pytest.raises(DrmError):
        dl.check_not_drm(url)


def test_amazon_shop_page_not_flagged() -> None:
    dl.check_not_drm("https://www.amazon.com/some-product/dp/B0X")


def test_invalid_url() -> None:
    with pytest.raises(InputError):
        dl.validate_url("not a link")


@pytest.mark.parametrize(
    ("text", "expected"),
    [("00:30-01:10", (30.0, 70.0)), ("30-70", (30.0, 70.0)), ("1:00:00-1:00:05.5", (3600.0,
                                                                                    3605.5))],
)
def test_parse_section(text: str, expected: tuple[float, float]) -> None:
    assert parse_section(text) == expected


@pytest.mark.parametrize("text", ["01:10-00:30", "abc", "10", "1-2-3", "-5"])
def test_parse_section_rejects(text: str) -> None:
    with pytest.raises(ValueError):
        parse_section(text)


@pytest.mark.parametrize(
    ("message", "kind"),
    [
        ("ERROR: [Instagram] abc: Requested content is not available, rate-limit reached or "
         "login required", LoginRequiredError),
        ("ERROR: Sign in to confirm your age", LoginRequiredError),
        ("ERROR: Use --cookies-from-browser or --cookies for the authentication",
         LoginRequiredError),
        ("ERROR: This video is DRM protected", DrmError),
        ("ERROR: Unable to download webpage: HTTP Error 404", DownloadError),
    ],
)
def test_classify_error(message: str, kind: type[Exception]) -> None:
    assert isinstance(dl.classify_error(message), kind)


def test_ydl_options_cookies_and_section(tmp_path: Path) -> None:
    cookies = tmp_path / "cookies.txt"
    cookies.write_text("# Netscape HTTP Cookie File\n")
    opts = dl.build_ydl_options(
        tmp_path, dl.DownloadOptions(cookies, "edge", (30.0, 70.0))
    )
    assert opts["cookiefile"] == str(cookies)
    assert opts["cookiesfrombrowser"] == ("edge",)
    assert opts["force_keyframes_at_cuts"] is True
    assert "download_ranges" in opts
    assert opts["merge_output_format"] == "mp4"


def test_ydl_options_missing_cookie_file(tmp_path: Path) -> None:
    with pytest.raises(InputError):
        dl.build_ydl_options(tmp_path, dl.DownloadOptions(tmp_path / "missing.txt"))


@pytest.mark.network
def test_real_youtube_section_download(tmp_path: Path) -> None:
    """Big Buck Bunny (Blender Foundation, CC-BY). Run with: pytest -m network"""
    result = dl.download("https://www.youtube.com/watch?v=aqz-KE-bpKQ", tmp_path,
                         dl.DownloadOptions(section=(10.0, 15.0)))
    assert result.path.is_file()
    assert result.platform == Platform.YOUTUBE
