"""User-facing errors. Each carries a short message and an optional hint on how to fix it."""

from __future__ import annotations


class VrecError(Exception):
    def __init__(self, message: str, hint: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint


class InputError(VrecError):
    """Bad CLI input (missing file, bad section syntax, ...)."""


class ToolMissingError(VrecError):
    """ffmpeg / ffprobe not installed."""


class DrmError(VrecError):
    """Source is DRM-protected. We never try to bypass this."""


class LoginRequiredError(VrecError):
    """Source needs a logged-in session (cookies)."""


class DownloadError(VrecError):
    """Any other download failure."""


class ProbeError(VrecError):
    """ffprobe failed or the file has no usable video."""


class NormalizeError(VrecError):
    """ffmpeg normalization failed."""


class ClipsError(VrecError):
    """No usable clips, or clips too short for their slots."""


class ExportError(VrecError):
    """An exporter failed or its output did not validate."""
