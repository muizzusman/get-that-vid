"""``getthatvid://`` links (sweep_01.md M6.3).

The installer can register them, so a web page or browser button can open a
video in the app. Accepted forms::

    getthatvid://open?url=https%3A%2F%2Fyoutu.be%2FdQw4w9WgXcQ
    getthatvid://www.youtube.com/watch?v=dQw4w9WgXcQ
    getthatvid:https://youtu.be/dQw4w9WgXcQ

Any web page can use such a link, so it is untrusted: only a YouTube link gets
through, and it is only put in the link box, never downloaded by itself.
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

from getthatvid.core.urls import UrlError, parse_youtube_url

SCHEME = "getthatvid"


def link_target(link: str) -> str | None:
    """The YouTube URL inside *link*, or None if there isn't one."""
    scheme, _, rest = link.strip().partition(":")
    if scheme.lower() != SCHEME:
        return None
    try:
        if rest.lower().startswith(("http://", "https://")):
            url = rest
        else:
            parts = urlsplit("https:" + rest)
            if parts.netloc.lower() == "open":
                url = parse_qs(parts.query).get("url", [""])[0]
            else:
                url = "https:" + rest
        parse_youtube_url(url)
    except (UrlError, ValueError):
        return None
    return url
