"""Plain-language errors (sweep_01.md M1.10, fixes F16, D19).

``classify(exc_or_message)`` turns a yt-dlp/ffmpeg/OS failure into an
``ErrorInfo``: a stable code, a short title, one or two sentences a
non-technical person understands, and the action the UI offers as a button.
The original message is kept in ``detail`` for the log and bug reports.

Rules are checked in order against the exception type and the message text.
The texts come from real yt-dlp output (tests/fixtures/errors.json).
"""

from __future__ import annotations

import errno
import re
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Any

from getthatvid.core import ytdlp_runtime

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_PREFIX_RE = re.compile(r"^(?:ERROR:\s*)*(?:\[[\w:]+\]\s*)?(?:[\w-]{11}:\s*)?")
# yt-dlp appends command-line advice that means nothing to app users.
_CLI_TAIL_RE = re.compile(
    r"\s*(?:Use --cookies|If you are using an outdated|Please report this issue|"
    r"Confirm you are on the latest version|See\s+https?://|It is recommended to use `-t).*$",
    re.IGNORECASE | re.DOTALL,
)


class ErrorCode(StrEnum):
    PRIVATE = "PRIVATE"
    AGE_RESTRICTED = "AGE_RESTRICTED"
    MEMBERS_ONLY = "MEMBERS_ONLY"
    GEO_BLOCKED = "GEO_BLOCKED"
    SIGN_IN_BOT_CHECK = "SIGN_IN_BOT_CHECK"
    RATE_LIMITED = "RATE_LIMITED"
    LIVE_NOT_STARTED = "LIVE_NOT_STARTED"
    UNAVAILABLE = "UNAVAILABLE"
    DRM = "DRM"
    FORMAT_UNAVAILABLE = "FORMAT_UNAVAILABLE"
    FFMPEG_FAILED = "FFMPEG_FAILED"
    DISK_FULL = "DISK_FULL"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    NETWORK = "NETWORK"
    COOKIES_LOCKED = "COOKIES_LOCKED"
    COOKIES_ENCRYPTED = "COOKIES_ENCRYPTED"
    COOKIES_UNREADABLE = "COOKIES_UNREADABLE"
    UNKNOWN = "UNKNOWN"


class Action(StrEnum):
    """The button the UI shows next to the error."""

    USE_COOKIES = "use_cookies"  # open Settings > Cookies
    UPDATE_YTDLP = "update_ytdlp"
    RETRY = "retry"
    RETRY_LATER = "retry_later"
    FREE_SPACE = "free_space"  # open the download folder
    CHOOSE_FOLDER = "choose_folder"
    OPEN_LOG = "open_log"
    NONE = "none"


@dataclass(frozen=True)
class ErrorInfo:
    code: ErrorCode
    title: str
    explanation: str
    action: Action
    retryable: bool  # the scheduler may retry automatically with backoff
    message: str = ""  # yt-dlp's message, cleaned (no prefix, no CLI advice)
    detail: str = ""  # full original text / traceback for the log

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ErrorInfo:
        try:
            code = ErrorCode(data.get("code", "UNKNOWN"))
        except ValueError:  # from a newer/older worker: still show something sensible
            code = ErrorCode.UNKNOWN
        base = TEXTS[code]
        return cls(
            code=code,
            title=data.get("title") or base.title,
            explanation=data.get("explanation") or base.explanation,
            action=Action(data.get("action") or base.action),
            retryable=bool(data.get("retryable", base.retryable)),
            message=data.get("message", ""),
            detail=data.get("detail", ""),
        )


@dataclass(frozen=True)
class _Text:
    title: str
    explanation: str
    action: Action
    retryable: bool = False


TEXTS: dict[ErrorCode, _Text] = {
    ErrorCode.PRIVATE: _Text(
        "This video is private",
        "Only people the uploader invited can watch it. If you're one of them, sign in to "
        "YouTube in your browser and let the app use its cookies.",
        Action.USE_COOKIES,
    ),
    ErrorCode.AGE_RESTRICTED: _Text(
        "Age-restricted video",
        "YouTube only shows this video to signed-in adults. Sign in to YouTube in your "
        "browser and let the app use its cookies.",
        Action.USE_COOKIES,
    ),
    ErrorCode.MEMBERS_ONLY: _Text(
        "Members-only video",
        "This video is for paying members of the channel. If you're a member, sign in to "
        "YouTube in your browser and let the app use its cookies.",
        Action.USE_COOKIES,
    ),
    ErrorCode.GEO_BLOCKED: _Text(
        "Not available in your country",
        "The uploader has blocked this video where you are. There's nothing the app can do "
        "about this.",
        Action.NONE,
    ),
    ErrorCode.SIGN_IN_BOT_CHECK: _Text(
        "YouTube wants to check you're not a bot",
        "This happens after many downloads or on shared networks. Let the app use your "
        "browser's YouTube cookies, or update the YouTube engine and try again.",
        Action.USE_COOKIES,
    ),
    ErrorCode.RATE_LIMITED: _Text(
        "YouTube is slowing you down",
        "Too many requests in a short time. Wait a while (up to an hour) and try again; "
        "keeping the delay between playlist videos on helps.",
        Action.RETRY_LATER,
        retryable=True,
    ),
    ErrorCode.LIVE_NOT_STARTED: _Text(
        "This stream hasn't started yet",
        "It's a scheduled live stream or premiere. Try again once it has started.",
        Action.RETRY_LATER,
    ),
    ErrorCode.UNAVAILABLE: _Text(
        "Video unavailable",
        "It was removed, its channel was closed, or the link is wrong.",
        Action.NONE,
    ),
    ErrorCode.DRM: _Text(
        "This video is copy-protected",
        "It uses DRM (usually rented or bought movies), which the app can't download.",
        Action.NONE,
    ),
    ErrorCode.FORMAT_UNAVAILABLE: _Text(
        "That quality isn't available",
        "YouTube no longer offers the format you picked for this video. Fetch it again and "
        "choose another quality.",
        Action.RETRY,
    ),
    ErrorCode.FFMPEG_FAILED: _Text(
        "Converting the file failed",
        "The download finished but turning it into the final file didn't work. Try again; "
        "if it keeps failing, the log has the details.",
        Action.OPEN_LOG,
    ),
    ErrorCode.DISK_FULL: _Text(
        "Not enough disk space",
        "The download folder's drive doesn't have room for it. Free some space or pick "
        "another folder, then try again.",
        Action.FREE_SPACE,
    ),
    ErrorCode.PERMISSION_DENIED: _Text(
        "Can't write the file",
        "Windows refused to save it. The file may be open in a player, or the folder may be "
        "protected. Close the file or pick another folder.",
        Action.CHOOSE_FOLDER,
    ),
    ErrorCode.NETWORK: _Text(
        "Connection problem",
        "The internet connection dropped or YouTube didn't answer. The download will resume "
        "where it stopped.",
        Action.RETRY,
        retryable=True,
    ),
    ErrorCode.COOKIES_LOCKED: _Text(
        "Close the browser to use its cookies",
        "The browser chosen in Settings is open, so its cookies can't be read. Close it "
        "completely (also from the system tray) and try again, or use Firefox or a "
        "cookies.txt file instead.",
        Action.USE_COOKIES,
    ),
    ErrorCode.COOKIES_ENCRYPTED: _Text(
        "This browser's cookies are locked",
        "Chrome, Edge and Brave now protect their cookies so other apps can't read them. "
        "Sign in to YouTube in Firefox and use that, or export a cookies.txt file with a "
        "browser extension and choose it in Settings.",
        Action.USE_COOKIES,
    ),
    ErrorCode.COOKIES_UNREADABLE: _Text(
        "Couldn't read the cookies",
        "The browser or file chosen in Settings couldn't be read. Check that the browser is "
        "installed and has opened YouTube, or choose the cookies.txt file again.",
        Action.USE_COOKIES,
    ),
    ErrorCode.UNKNOWN: _Text(
        "Something went wrong",
        "The download failed for a reason the app doesn't recognise. Updating the YouTube "
        "engine often fixes this; the log has the details.",
        Action.UPDATE_YTDLP,
    ),
}

# (code, pattern) in priority order; patterns are matched case-insensitively.
_RULES: list[tuple[ErrorCode, re.Pattern[str]]] = [
    (code, re.compile(pattern, re.IGNORECASE))
    for code, pattern in [
        # Cookie loading first: these come from reading the browser before any
        # request, and the locked-database case is a permission error underneath.
        (ErrorCode.COOKIES_LOCKED, r"could not copy \w+ cookie database"),
        (ErrorCode.COOKIES_ENCRYPTED, r"failed to decrypt with dpapi|cannot decrypt v1\d cookies|"
                                      r"app.bound encryption"),
        (ErrorCode.COOKIES_UNREADABLE, r"could not find \w+ cookies database|"
                                       r"the cookies file .* (?:doesn.t exist|couldn.t be read)|"
                                       r"failed to load cookies|(?:unknown|unsupported) browser"),
        # Disk and permissions next: they can appear inside any other message.
        (ErrorCode.DISK_FULL, r"no space left|not enough space on the disk|disk quota|"
                              r"errno 28\b|winerror 112\b"),
        (ErrorCode.PERMISSION_DENIED, r"permission denied|access is denied|winerror 5\]|"
                                      r"being used by another process|winerror 32\b"),
        (ErrorCode.PRIVATE, r"\bprivate video\b|video is private"),
        (ErrorCode.AGE_RESTRICTED, r"confirm your age|age[- ]restricted|age verification|"
                                   r"inappropriate for some users"),
        (ErrorCode.MEMBERS_ONLY, r"members[- ]only|join this channel|channel's members|"
                                 r"available to this channel"),
        (ErrorCode.SIGN_IN_BOT_CHECK, r"not a bot|captcha|confirm you.re not"),
        (ErrorCode.GEO_BLOCKED, r"not made this video available in your country|"
                                r"not available from your location|geo[- ]?restrict|"
                                r"blocked it in your country"),
        (ErrorCode.RATE_LIMITED, r"http error 429|too many requests|rate[- ]limit|"
                                 r"isn.t available, try again later"),
        (ErrorCode.LIVE_NOT_STARTED, r"live event will begin|premieres? (?:in|will begin)|"
                                     r"stream (?:is )?offline|scheduled to start|"
                                     r"waiting for (?:the )?(?:stream|premiere)"),
        (ErrorCode.DRM, r"\bdrm\b"),
        (ErrorCode.FORMAT_UNAVAILABLE, r"requested format is not available"),
        (ErrorCode.FFMPEG_FAILED, r"ffmpeg|ffprobe|postprocessing|conversion failed|"
                                  r"audio conversion"),
        (ErrorCode.UNAVAILABLE, r"video (?:is )?unavailable|has been removed|"
                                r"no longer available|account associated with this video|"
                                r"copyright|does not exist|incomplete youtube id|"
                                r"not a valid url|unsupported url"),
        (ErrorCode.NETWORK, r"getaddrinfo|timed out|timeout|connection (?:reset|refused|"
                            r"aborted)|forcibly closed|winerror 100\d\d|errno 1100\d|"
                            r"unable to download (?:webpage|api page|video data)|"
                            r"did not get any data blocks|http error 5\d\d|"
                            r"http error 403|"  # expired stream URL: a retry re-probes
                            r"remote end closed|\bssl\b|transporterror|network is unreachable|"
                            r"name or service not known|incompleteread|content too short"),
    ]
]  # fmt: skip


def clean(message: str) -> str:
    """Strip yt-dlp's ``ERROR: [youtube] <id>:`` prefix and its command-line advice:
    ``"ERROR: [youtube] abc: Private video. ... Use --cookies ..."`` -> ``"Private video. ..."``.
    """
    text = _ANSI_RE.sub("", message).strip()
    text = _PREFIX_RE.sub("", text, count=1)
    text = _CLI_TAIL_RE.sub("", text).strip()
    return text


def _by_type(exc: BaseException) -> ErrorCode | None:
    """Exception types that decide the code regardless of wording."""
    if isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, errno.EDQUOT):
        return ErrorCode.DISK_FULL
    if isinstance(exc, PermissionError):
        return ErrorCode.PERMISSION_DENIED
    try:
        with ytdlp_runtime.in_use():
            from yt_dlp.utils import GeoRestrictedError
    except ImportError:  # pragma: no cover
        return None
    if isinstance(exc, GeoRestrictedError):
        return ErrorCode.GEO_BLOCKED
    # yt-dlp wraps the real cause (exc_info) inside DownloadError
    inner = getattr(exc, "exc_info", None)
    if inner and isinstance(inner, tuple) and isinstance(inner[1], BaseException):
        return _by_type(inner[1])
    return None


def code_for(text: str) -> ErrorCode:
    for code, pattern in _RULES:
        if pattern.search(text):
            return code
    return ErrorCode.UNKNOWN


def classify(error: BaseException | str, *, detail: str = "") -> ErrorInfo:
    """The ErrorInfo for an exception or a raw message."""
    raw = error if isinstance(error, str) else str(error) or type(error).__name__
    code = (None if isinstance(error, str) else _by_type(error)) or code_for(raw)
    text = TEXTS[code]
    return ErrorInfo(
        code=code,
        title=text.title,
        explanation=text.explanation,
        action=text.action,
        retryable=text.retryable,
        message=clean(raw),
        detail=detail or raw,
    )
