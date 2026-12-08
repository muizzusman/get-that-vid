"""A local stand-in for YouTube's media servers, shared by the worker and
scheduler tests: an HTTP server with Range support and optional throttling,
generated media files, and pre-probed info dicts that point at it."""

import subprocess
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

from getthatvid.core.binaries import find_binaries

BINS = find_binaries(probe_versions=False)
FFMPEG = str(BINS.ffmpeg.path) if BINS.ffmpeg else None
needs_ffmpeg = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not found")
VID = "abcdefghijk"


class Media(BaseHTTPRequestHandler):
    files: dict[str, bytes] = {}  # noqa: RUF012 - set per test
    delay = 0.0  # seconds per 16 KiB chunk (throttle)
    ranges: list[int] = []  # noqa: RUF012 - start offsets requested
    cookies: list[str] = []  # noqa: RUF012 - Cookie headers received

    def log_message(self, *args):
        pass

    def _headers(self, data: bytes) -> tuple[int, int]:
        start, end = 0, len(data) - 1
        rng = self.headers.get("Range")
        if rng and rng.startswith("bytes="):
            a, _, b = rng[6:].partition("-")
            start = int(a or 0)
            end = min(int(b), end) if b else end
            type(self).ranges.append(start)
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
        else:
            self.send_response(200)
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Type", "application/octet-stream")
        self.end_headers()
        return start, end

    def do_HEAD(self):
        data = self.files.get(self.path)
        if data is None:
            self.send_error(404)
            return
        self._headers(data)

    def do_GET(self):
        if cookie := self.headers.get("Cookie"):
            type(self).cookies.append(cookie)
        data = self.files.get(self.path)
        if data is None:
            self.send_error(404)
            return
        start, end = self._headers(data)
        try:
            for i in range(start, end + 1, 16384):
                self.wfile.write(data[i : min(i + 16384, end + 1)])
                if self.delay:
                    time.sleep(self.delay)
        except (ConnectionError, OSError):
            pass  # the worker was killed mid-download


def make_media(d: Path) -> dict[str, bytes]:
    assert FFMPEG is not None
    run = [FFMPEG, "-y", "-hide_banner", "-loglevel", "error"]
    subprocess.run(
        [
            *run,
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=320x240:r=30:d=2",
            "-an",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(d / "v.mp4"),
        ],
        check=True,
    )
    subprocess.run(
        [*run, "-f", "lavfi", "-i", "sine=f=440:d=2", "-c:a", "aac", str(d / "a.m4a")], check=True
    )
    # ~2.4 MB of audio, big enough to kill mid-download when throttled.
    subprocess.run([*run, "-f", "lavfi", "-i", "anoisesrc=d=60:a=0.5", "-c:a", "aac",
                    "-b:a", "320k", str(d / "big.m4a")], check=True)  # fmt: skip
    # A WebP thumbnail, like YouTube's (falls back to JPG if this ffmpeg has no libwebp).
    frame = [*run, "-f", "lavfi", "-i", "testsrc2=s=160x90:d=1", "-frames:v", "1"]
    thumb = d / "thumb.webp"
    webp = subprocess.run([*frame, "-c:v", "libwebp", "-f", "webp", str(thumb)], check=False)
    if webp.returncode != 0:
        subprocess.run([*frame, "-f", "mjpeg", str(thumb)], check=True)
    names = ("v.mp4", "a.m4a", "big.m4a", "thumb.webp")
    files = {name: (d / name).read_bytes() for name in names}
    # Two WebVTT tracks with one cue in each second of the 2 s video.
    for lang, words in (("en", ("one", "two")), ("fr", ("un", "deux"))):
        files[f"{lang}.vtt"] = (
            f"WEBVTT\nKind: captions\nLanguage: {lang}\n\n"
            f"00:00:00.200 --> 00:00:00.800\n{words[0]}\n\n"
            f"00:00:01.200 --> 00:00:01.800\n{words[1]}\n"
        ).encode()
    return files


def make_info(
    base: str,
    media: dict,
    *,
    video: bool = True,
    audio: str = "a.m4a",
    video_id: str = VID,
    title: str = "Local test",
    thumbnail: bool = False,
    chapters: list[dict] | None = None,
    subtitles: dict[str, str] | None = None,
    captions: dict[str, str] | None = None,
) -> dict:
    """*subtitles* and *captions* map a language code to a served file name,
    e.g. ``{"en": "en.vtt"}``, for creator subtitles and automatic captions."""
    formats = [
        {"format_id": "140", "url": f"{base}/{audio}", "ext": "m4a", "protocol": "http",
         "vcodec": "none", "acodec": "mp4a.40.2", "abr": 128,
         "filesize": len(media[audio])},
    ]  # fmt: skip
    if video:
        formats.append(
            {"format_id": "134", "url": f"{base}/v.mp4", "ext": "mp4", "protocol": "http",
             "vcodec": "avc1.4d401e", "acodec": "none", "width": 320, "height": 240,
             "fps": 30, "filesize": len(media["v.mp4"])}
        )  # fmt: skip
    info = {
        "_type": "video", "id": video_id, "title": title, "formats": formats,
        "extractor": "youtube", "extractor_key": "Youtube", "channel": "Local channel",
        "uploader": "Local channel", "upload_date": "20261208",
        "webpage_url": f"https://www.youtube.com/watch?v={video_id}", "duration": 2,
    }  # fmt: skip
    if thumbnail:
        info["thumbnails"] = [{"id": "0", "url": f"{base}/thumb.webp", "preference": 1}]
    if chapters is not None:
        info["chapters"] = chapters

    def tracks(langs: dict[str, str]) -> dict:
        return {lang: [{"ext": "json3", "url": f"{base}/{name}.json3"},
                       {"ext": "vtt", "url": f"{base}/{name}"}]
                for lang, name in langs.items()}  # fmt: skip

    if subtitles:
        info["subtitles"] = tracks(subtitles)
    if captions:
        info["automatic_captions"] = tracks(captions)
    return info
