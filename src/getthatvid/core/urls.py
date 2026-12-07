"""Recognise and clean up YouTube links (sweep_01.md M1.3, decisions D1/D3).

``parse_youtube_url()`` turns whatever the user pasted into a ``YouTubeUrl``:
a video, a playlist or a channel, with tracking junk (``si``, ``pp``,
``feature``...) dropped and a canonical URL to hand to yt-dlp. Anything that
isn't YouTube raises ``UrlError`` with a message fit to show the user.

A watch link that also carries ``&list=`` is reported as a VIDEO with a
``playlist_id``; the UI asks "this video or the whole playlist?"
(``has_playlist_choice``).

No network access and no Qt here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import parse_qs, urlsplit

VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
PLAYLIST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{2,64}$")
CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{22}$")
HANDLE_RE = re.compile(r"^@[\w.\-]{1,100}$", re.UNICODE)
_HOST_RE = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")  # e.g. youtube.com; no spaces

YOUTUBE_HOSTS = frozenset(
    {
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "music.youtube.com",
        "youtube-nocookie.com",
        "www.youtube-nocookie.com",
    }
)
SHORT_HOSTS = frozenset({"youtu.be", "www.youtu.be"})

# Channel sub-pages we can list. "featured"/"home" are mapped to "videos".
CHANNEL_TABS = frozenset({"videos", "shorts", "streams", "playlists", "podcasts"})
CHANNEL_DEFAULT_TAB = "videos"

# Video paths of the form /<prefix>/<id>
_VIDEO_PATH_PREFIXES = {"shorts": "short", "live": "live", "embed": None, "v": None, "e": None}


class UrlKind(StrEnum):
    VIDEO = "video"
    PLAYLIST = "playlist"
    CHANNEL = "channel"


class UrlError(ValueError):
    """The text isn't a YouTube link we can use. ``str(err)`` is user-facing."""


@dataclass(frozen=True)
class YouTubeUrl:
    kind: UrlKind
    video_id: str | None = None
    playlist_id: str | None = None
    channel_path: str | None = None  # e.g. "@handle/videos" or "channel/UC.../shorts"
    is_short: bool = False
    is_live: bool = False
    start_time: int | None = None  # seconds, from t= / start=

    @property
    def canonical_url(self) -> str:
        """The clean URL to give yt-dlp for what was pasted."""
        if self.kind is UrlKind.VIDEO:
            return f"https://www.youtube.com/watch?v={self.video_id}"
        if self.kind is UrlKind.PLAYLIST:
            return self.playlist_url  # type: ignore[return-value]
        return f"https://www.youtube.com/{self.channel_path}"

    @property
    def playlist_url(self) -> str | None:
        if not self.playlist_id:
            return None
        return f"https://www.youtube.com/playlist?list={self.playlist_id}"

    @property
    def has_playlist_choice(self) -> bool:
        """A video link that also names a playlist: ask "video or playlist?"."""
        return self.kind is UrlKind.VIDEO and self.playlist_id is not None

    @property
    def is_mix(self) -> bool:
        """YouTube Mixes ("RD..." lists) are generated, endless-ish radio lists."""
        return bool(self.playlist_id and self.playlist_id.startswith("RD"))

    @property
    def needs_sign_in(self) -> bool:
        """Watch Later and Liked videos are private to the signed-in user."""
        return self.playlist_id in {"WL", "LL"}


# --------------------------------------------------------------------------- #
#  Helpers
# --------------------------------------------------------------------------- #

_T_PART_RE = re.compile(r"(\d+)([hms])")


def parse_start_time(value: str | None) -> int | None:
    """``"90"``, ``"90s"``, ``"1m30s"``, ``"1h2m3s"`` -> seconds; None if unusable."""
    if not value:
        return None
    value = value.strip().lower()
    if value.isdigit():
        return int(value)
    parts = _T_PART_RE.findall(value)
    if not parts or "".join(n + u for n, u in parts) != value:
        return None
    scale = {"h": 3600, "m": 60, "s": 1}
    return sum(int(n) * scale[u] for n, u in parts)


def _first(query: dict[str, list[str]], key: str) -> str | None:
    values = query.get(key)
    return values[0].strip() if values and values[0].strip() else None


def _video_id(candidate: str | None) -> str | None:
    return candidate if candidate and VIDEO_ID_RE.match(candidate) else None


def _playlist_id(candidate: str | None) -> str | None:
    return candidate if candidate and PLAYLIST_ID_RE.match(candidate) else None


def _bad_video(text: str) -> UrlError:
    return UrlError(f"This YouTube link doesn't contain a valid video ID: {text}")


# --------------------------------------------------------------------------- #
#  Parsing
# --------------------------------------------------------------------------- #


def parse_youtube_url(text: str) -> YouTubeUrl:
    """Classify and normalise a pasted YouTube link (or a bare 11-char video ID)."""
    text = (text or "").strip()
    if not text:
        raise UrlError("Paste a YouTube link first.")

    if VIDEO_ID_RE.match(text):
        return YouTubeUrl(UrlKind.VIDEO, video_id=text)

    candidate = text if "://" in text else f"https://{text}"
    try:
        parts = urlsplit(candidate)
        host = (parts.hostname or "").lower()
    except ValueError as exc:
        raise UrlError(f"That doesn't look like a link: {text}") from exc

    if parts.scheme not in {"http", "https"} or not _HOST_RE.match(host):
        raise UrlError(f"That doesn't look like a link: {text}")

    query = parse_qs(parts.query)
    segments = [s for s in parts.path.split("/") if s]
    start = parse_start_time(_first(query, "t") or _first(query, "start"))
    playlist_id = _playlist_id(_first(query, "list"))

    if host in SHORT_HOSTS:
        video_id = _video_id(segments[0] if segments else None)
        if not video_id:
            raise _bad_video(text)
        return YouTubeUrl(
            UrlKind.VIDEO, video_id=video_id, playlist_id=playlist_id, start_time=start
        )

    if host not in YOUTUBE_HOSTS:
        raise UrlError(
            "Get That Vid only downloads from YouTube. "
            f"This link is from {host.removeprefix('www.')}."
        )

    head = segments[0].lower() if segments else ""

    # /watch?v=ID
    if head == "watch":
        video_id = _video_id(_first(query, "v"))
        if video_id:
            return YouTubeUrl(
                UrlKind.VIDEO, video_id=video_id, playlist_id=playlist_id, start_time=start
            )
        if playlist_id:  # /watch?list=PL... with no video
            return YouTubeUrl(UrlKind.PLAYLIST, playlist_id=playlist_id)
        raise _bad_video(text)

    # /shorts/ID, /live/ID, /embed/ID, /v/ID, /e/ID
    if head in _VIDEO_PATH_PREFIXES:
        video_id = _video_id(segments[1] if len(segments) > 1 else None)
        if not video_id:
            raise _bad_video(text)
        flag = _VIDEO_PATH_PREFIXES[head]
        return YouTubeUrl(
            UrlKind.VIDEO,
            video_id=video_id,
            playlist_id=playlist_id,
            is_short=flag == "short",
            is_live=flag == "live",
            start_time=start,
        )

    # /playlist?list=ID
    if head == "playlist":
        if not playlist_id:
            raise UrlError(f"This playlist link has no playlist ID: {text}")
        return YouTubeUrl(UrlKind.PLAYLIST, playlist_id=playlist_id)

    # Channels: /@handle[/tab], /channel/UC...[/tab], /c/name[/tab], /user/name[/tab]
    channel = _channel_path(segments)
    if channel:
        return YouTubeUrl(UrlKind.CHANNEL, channel_path=channel)

    raise UrlError(f"This YouTube link isn't a video, playlist or channel: {text}")


def _channel_path(segments: list[str]) -> str | None:
    if not segments:
        return None
    first = segments[0]
    if HANDLE_RE.match(first):
        base, rest = first, segments[1:]
    elif first.lower() == "channel" and len(segments) > 1 and CHANNEL_ID_RE.match(segments[1]):
        base, rest = f"channel/{segments[1]}", segments[2:]
    elif first.lower() in {"c", "user"} and len(segments) > 1:
        base, rest = f"{first.lower()}/{segments[1]}", segments[2:]
    else:
        return None
    tab = rest[0].lower() if rest else CHANNEL_DEFAULT_TAB
    if tab not in CHANNEL_TABS:
        tab = CHANNEL_DEFAULT_TAB  # featured, home, community, about, search...
    return f"{base}/{tab}"


# --- finding links in text (M3.8: clipboard, dropped text and .txt lists) -------------

_LINK_RE = re.compile(
    r"(?:https?://|(?<![\w.])(?:www\.|m\.|music\.)?(?:youtube\.com|youtu\.be)/)\S+",
    re.IGNORECASE,
)
_TRAILING = ".,;:!?)]}>'\"\N{RIGHT SINGLE QUOTATION MARK}\N{RIGHT DOUBLE QUOTATION MARK}»"


def find_youtube_urls(text: str, limit: int = 500) -> list[YouTubeUrl]:
    """Every YouTube link in *text*, in order, without repeats (same canonical
    URL), at most *limit*. Other sites and broken links are skipped silently."""
    found: list[YouTubeUrl] = []
    seen: set[str] = set()
    for match in _LINK_RE.finditer(text or ""):
        candidate = match.group(0).rstrip(_TRAILING)
        try:
            url = parse_youtube_url(candidate)
        except UrlError:
            continue
        key = url.canonical_url
        if key in seen:
            continue
        seen.add(key)
        found.append(url)
        if len(found) >= limit:
            break
    return found
