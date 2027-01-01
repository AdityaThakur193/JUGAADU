"""yt-dlp wrapper: platform detection, cookies, sections, clear errors. Never bypasses DRM."""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from vrec import config
from vrec.errors import DownloadError, DrmError, InputError, LoginRequiredError
from vrec.models import Platform

_PLATFORM_HOSTS: tuple[tuple[str, Platform], ...] = (
    ("youtube.com", Platform.YOUTUBE),
    ("youtu.be", Platform.YOUTUBE),
    ("instagram.com", Platform.INSTAGRAM),
    ("x.com", Platform.X),
    ("twitter.com", Platform.X),
    ("facebook.com", Platform.FACEBOOK),
    ("fb.watch", Platform.FACEBOOK),
    ("vimeo.com", Platform.VIMEO),
    ("tiktok.com", Platform.TIKTOK),
)

COOKIES_HINT = (
    "This video needs a logged-in session. Either:\n"
    "  vrec fetch <url> --cookies-from-browser chrome   (or edge / firefox / brave)\n"
    "  vrec fetch <url> --cookies cookies.txt           (Netscape-format export)\n"
    "Close the browser first if reading its cookies fails. "
    "Or download it yourself and use --input <file>."
)

_LOGIN_MARKERS = (
    "login", "log in", "sign in", "cookies", "private", "age-restricted", "confirm your age",
    "not available without", "rate-limit", "authentication", "members-only",
)


@dataclass(frozen=True)
class DownloadOptions:
    cookies_file: Path | None = None
    cookies_from_browser: str | None = None
    section: tuple[float, float] | None = None


@dataclass(frozen=True)
class DownloadResult:
    path: Path
    platform: Platform
    url: str
    title: str | None
    uploader: str | None
    extractor: str | None
    chapters: list[dict[str, Any]] = field(default_factory=list)


def _host(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _host_matches(host: str, suffix: str) -> bool:
    return host == suffix or host.endswith("." + suffix)


def validate_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise InputError(f"Not a valid http(s) link: {url!r}",
                         hint="Paste the full link, or use --input <file> for a local video.")


def detect_platform(url: str) -> Platform:
    host = _host(url)
    for suffix, platform in _PLATFORM_HOSTS:
        if _host_matches(host, suffix):
            return platform
    return Platform.OTHER


def check_not_drm(url: str) -> None:
    host = _host(url)
    parsed = urlparse(url)
    drm = any(_host_matches(host, s) for s in config.DRM_HOST_SUFFIXES)
    if not drm and (_host_matches(host, "amazon.com") or _host_matches(host, "amazon.in")):
        drm = any(m in parsed.path for m in config.DRM_AMAZON_PATH_MARKERS)
    if drm:
        raise DrmError(
            f"{host} is a DRM-protected streaming service. vrec does not support it.",
            hint="Use a video you own or one from an open platform (YouTube, Instagram, ...).",
        )


def classify_error(message: str) -> Exception:
    low = message.lower()
    if "drm" in low:
        return DrmError("This video is DRM-protected and cannot be downloaded.")
    if any(m in low for m in _LOGIN_MARKERS):
        return LoginRequiredError("The platform refused the download without a login.",
                                  hint=COOKIES_HINT)
    return DownloadError(f"Download failed: {message.strip()[:400]}")


def _js_runtimes() -> dict[str, dict[str, Any]]:
    """YouTube needs a JS runtime in recent yt-dlp. Use whatever is installed."""
    found: dict[str, dict[str, Any]] = {}
    for name in ("deno", "node", "bun"):
        path = shutil.which(name)
        if path:
            found[name] = {"path": path}
    return found


def build_ydl_options(out_dir: Path, opts: DownloadOptions) -> dict[str, Any]:
    ydl_opts: dict[str, Any] = {
        "outtmpl": str(out_dir / "download.%(ext)s"),
        "format": config.YTDLP_FORMAT,
        "merge_output_format": "mp4",
        "noplaylist": True,
        "playlist_items": "1",
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "restrictfilenames": True,
    }
    runtimes = _js_runtimes()
    if runtimes:
        ydl_opts["js_runtimes"] = runtimes
    if opts.cookies_file is not None:
        if not opts.cookies_file.is_file():
            raise InputError(f"Cookies file not found: {opts.cookies_file}")
        ydl_opts["cookiefile"] = str(opts.cookies_file)
    if opts.cookies_from_browser:
        ydl_opts["cookiesfrombrowser"] = (opts.cookies_from_browser,)
    if opts.section is not None:
        from yt_dlp.utils import download_range_func

        ydl_opts["download_ranges"] = download_range_func(None, [opts.section])
        ydl_opts["force_keyframes_at_cuts"] = True
    return ydl_opts


def download(url: str, out_dir: Path, opts: DownloadOptions) -> DownloadResult:
    validate_url(url)
    check_not_drm(url)
    import yt_dlp

    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        with yt_dlp.YoutubeDL(build_ydl_options(out_dir, opts)) as ydl:
            info: dict[str, Any] = ydl.extract_info(url, download=True)
    except yt_dlp.utils.DownloadError as exc:
        raise classify_error(str(exc)) from exc

    if info.get("entries"):
        info = next(e for e in info["entries"] if e)
    path = _downloaded_path(info, out_dir)
    return DownloadResult(
        path=path,
        platform=detect_platform(url),
        url=str(info.get("webpage_url") or url),
        title=info.get("title"),
        uploader=info.get("uploader") or info.get("channel"),
        extractor=info.get("extractor_key"),
        chapters=list(info.get("chapters") or []),
    )


def _downloaded_path(info: dict[str, Any], out_dir: Path) -> Path:
    for item in info.get("requested_downloads") or []:
        fp = item.get("filepath")
        if fp and Path(fp).is_file():
            return Path(fp)
    candidates = sorted(
        (p for p in out_dir.glob("download.*") if p.suffix not in (".part", ".ytdl")),
        key=lambda p: p.stat().st_size,
        reverse=True,
    )
    if not candidates:
        raise DownloadError("yt-dlp reported success but no file was written.")
    return candidates[0]
