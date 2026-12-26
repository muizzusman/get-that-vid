"""Browser cookies (M4.3): use a signed-in browser's YouTube cookies, or a cookies.txt file.

The app never stores cookies. A browser's cookies are read by yt-dlp each time
a link is looked up or a download starts. A cookies.txt file is read into
memory here instead of being passed to yt-dlp as ``cookiefile``, because
yt-dlp writes its whole cookie jar back to that file when it closes, which
would change the user's file.

Chromium browsers often can't be read on Windows, and the errors say why in
yt-dlp's words; errors.py turns them into plain advice:

* The browser is running and holds its cookie database open
  ("Could not copy Chrome cookie database"): close it completely.
* App-bound encryption (Chrome 127+, Edge, Brave): the cookies are encrypted
  so only the browser itself can read them ("Failed to decrypt with DPAPI").
  Use Firefox, or export a cookies.txt file.
"""

from __future__ import annotations

import http.cookiejar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from getthatvid.config import CookieSource
from getthatvid.core import ytdlp_runtime
from getthatvid.core.errors import ErrorInfo, classify

# A private option: worker.py and probe.py load this file themselves (see youtube_dl()).
COOKIE_FILE_KEY = "getthatvid_cookiefile"

BROWSER_NAMES = {
    CookieSource.FIREFOX: "firefox",
    CookieSource.CHROME: "chrome",
    CookieSource.EDGE: "edge",
    CookieSource.BRAVE: "brave",
}


def cookie_options(source: CookieSource, file: str = "") -> dict[str, Any]:
    """JSON-safe yt-dlp options for the chosen source (they go into the worker's job file)."""
    if source in BROWSER_NAMES:
        # (browser, profile, keyring, container): the default profile.
        return {"cookiesfrombrowser": [BROWSER_NAMES[source], None, None, None]}
    if source is CookieSource.FILE and file:
        return {COOKIE_FILE_KEY: file}
    return {}


class CookieFileError(Exception):
    pass


def load_cookie_file(path: str | Path) -> http.cookiejar.CookieJar:
    """Read a Netscape cookies.txt into memory (never written back)."""
    from yt_dlp.cookies import YoutubeDLCookieJar

    path = Path(path).expanduser()
    if not path.is_file():
        raise CookieFileError(f"The cookies file {path} doesn't exist")
    jar = YoutubeDLCookieJar(str(path))
    try:
        jar.load()
    except (OSError, http.cookiejar.LoadError, ValueError, UnicodeDecodeError) as exc:
        raise CookieFileError(f"The cookies file {path} couldn't be read: {exc}") from exc
    return jar


def youtube_dl(opts: dict[str, Any]) -> Any:
    """A ``yt_dlp.YoutubeDL`` for *opts*, with the cookies.txt from COOKIE_FILE_KEY
    loaded into its in-memory jar. Use it as a context manager, like YoutubeDL."""
    import yt_dlp

    opts = dict(opts)
    file = opts.pop(COOKIE_FILE_KEY, None)
    jar = load_cookie_file(file) if file else None
    if location := opts.get("ffmpeg_location"):
        # Clips and live recordings are downloaded by ffmpeg itself. When yt-dlp
        # checks whether it can do that, it ignores the option and looks on PATH
        # only (FFmpegFD.available), so the bundled ffmpeg would not count. Its own
        # command line sets this too.
        from yt_dlp.postprocessor.ffmpeg import FFmpegPostProcessor

        FFmpegPostProcessor._ffmpeg_location.set(location)
    ydl = yt_dlp.YoutubeDL(opts)  # type: ignore[arg-type]
    if jar is not None:
        for cookie in jar:
            ydl.cookiejar.set_cookie(cookie)
    return ydl


# --- "Check" in Settings > Cookies ----------------------------------------------------


def _is_youtube(domain: str) -> bool:
    d = domain.lstrip(".").lower()
    return d == "youtube.com" or d.endswith(".youtube.com")


# Cookies that only exist when signed in to a Google account.
_SIGNED_IN = frozenset({"SID", "__Secure-1PSID", "__Secure-3PSID", "LOGIN_INFO"})


@dataclass(frozen=True)
class CookieCheck:
    youtube_cookies: int = 0
    signed_in: bool = False
    error: ErrorInfo | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and self.signed_in

    @property
    def summary(self) -> str:
        if self.error is not None:
            return f"{self.error.title}. {self.error.explanation}"
        if self.signed_in:
            return f"Found your YouTube sign-in ({self.youtube_cookies} YouTube cookies)."
        if self.youtube_cookies:
            return (
                "Found YouTube cookies, but not signed in. Sign in to YouTube in that "
                "browser, then check again."
            )
        return (
            "No YouTube cookies found. Open YouTube in that browser and sign in, then check again."
        )


class _Quiet:
    def debug(self, msg: str) -> None: ...
    def info(self, msg: str) -> None: ...
    def warning(self, msg: str, only_once: bool = False) -> None: ...
    def error(self, msg: str) -> None: ...


def check_cookies(source: CookieSource, file: str = "") -> CookieCheck:
    """Read the cookies the way a download would and say whether they'll help.

    Nothing is sent anywhere; this only reads the browser's database or the file.
    """
    opts = cookie_options(source, file)
    if not opts:
        return CookieCheck()
    try:
        with (
            ytdlp_runtime.in_use(),
            youtube_dl({"quiet": True, "logger": _Quiet(), **opts}) as ydl,
        ):
            jar = list(ydl.cookiejar)
    except Exception as exc:  # each failure becomes a plain-language ErrorInfo
        return CookieCheck(error=classify(exc))
    yt = [c for c in jar if _is_youtube(c.domain)]
    return CookieCheck(youtube_cookies=len(yt), signed_in=any(c.name in _SIGNED_IN for c in yt))
