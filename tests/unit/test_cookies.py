"""M4.3: browser cookies and cookies.txt.

No test reads a real browser: browser failures are simulated with the exact
messages yt-dlp gives (captured live on Windows, see fixtures/errors.json).
The end-to-end test checks that a cookies.txt reaches the server during a real
worker run and that the user's file is never rewritten.
"""

import io
import json

import pytest
import yt_dlp.cookies
from yt_dlp.utils import DownloadError

from getthatvid.config import CookieSource
from getthatvid.core import probe
from getthatvid.core.cookies import (
    COOKIE_FILE_KEY,
    CookieCheck,
    CookieFileError,
    check_cookies,
    cookie_options,
    load_cookie_file,
    youtube_dl,
)
from getthatvid.core.errors import ErrorCode, classify
from getthatvid.core.filenames import MAX_PATH, build_name
from getthatvid.core.jobspec import JobSpec
from getthatvid.core.worker import EventWriter, WorkerJob, run_job
from localyt import FFMPEG, VID, Media, make_info, needs_ffmpeg


def netscape(*rows: tuple[str, str, str]) -> str:
    lines = ["# Netscape HTTP Cookie File", ""]
    for domain, name, value in rows:
        flag = "TRUE" if domain.startswith(".") else "FALSE"
        lines.append(f"{domain}\t{flag}\t/\tFALSE\t2147483647\t{name}\t{value}")
    return "\n".join(lines) + "\n"


SIGNED_IN = netscape((".youtube.com", "SID", "abc"), (".youtube.com", "YSC", "x"),
                     (".google.com", "NID", "n"))  # fmt: skip
SIGNED_OUT = netscape((".youtube.com", "YSC", "x"), (".youtube.com", "VISITOR_INFO1_LIVE", "v"))


# --- options --------------------------------------------------------------------------


def test_options_per_source():
    assert cookie_options(CookieSource.NONE) == {}
    assert cookie_options(CookieSource.FIREFOX) == {
        "cookiesfrombrowser": ["firefox", None, None, None]
    }
    assert cookie_options(CookieSource.EDGE)["cookiesfrombrowser"][0] == "edge"
    assert cookie_options(CookieSource.BRAVE)["cookiesfrombrowser"][0] == "brave"
    assert cookie_options(CookieSource.CHROME)["cookiesfrombrowser"][0] == "chrome"
    # The file goes through a private key, never yt-dlp's "cookiefile" (it writes back).
    assert cookie_options(CookieSource.FILE, "C:/c.txt") == {COOKIE_FILE_KEY: "C:/c.txt"}
    assert cookie_options(CookieSource.FILE, "") == {}
    json.dumps(cookie_options(CookieSource.CHROME))  # goes into the worker's job file


# --- cookies.txt ----------------------------------------------------------------------


def test_cookie_file_is_loaded_and_never_rewritten(tmp_path):
    path = tmp_path / "cookies.txt"
    path.write_text(SIGNED_IN, encoding="utf-8")
    before = path.read_bytes()
    with youtube_dl({"quiet": True, COOKIE_FILE_KEY: str(path)}) as ydl:
        names = {c.name for c in ydl.cookiejar}
        ydl.cookiejar.set_cookie(next(iter(load_cookie_file(path))))  # like a server would
        assert "cookiefile" not in ydl.params
    assert names == {"SID", "YSC", "NID"}
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    ("content", "words"),
    [(None, "doesn't exist"), ("not\ta\tcookie\tfile", "couldn't be read")],
)
def test_bad_cookie_files(tmp_path, content, words):
    path = tmp_path / "cookies.txt"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    with pytest.raises(CookieFileError, match=words) as err:
        load_cookie_file(path)
    assert classify(err.value).code is ErrorCode.COOKIES_UNREADABLE


# --- the Check button's logic -------------------------------------------------------


def test_check_signed_in_and_out(tmp_path):
    good, bad = tmp_path / "in.txt", tmp_path / "out.txt"
    good.write_text(SIGNED_IN, encoding="utf-8")
    bad.write_text(SIGNED_OUT, encoding="utf-8")
    ok = check_cookies(CookieSource.FILE, str(good))
    assert ok.ok and ok.youtube_cookies == 2 and "signed" not in ok.summary.lower()
    assert "Found your YouTube sign-in" in ok.summary
    out = check_cookies(CookieSource.FILE, str(bad))
    assert not out.ok and out.error is None and "not signed in" in out.summary
    empty = tmp_path / "empty.txt"
    empty.write_text(netscape((".example.com", "a", "b")), encoding="utf-8")
    assert "No YouTube cookies" in check_cookies(CookieSource.FILE, str(empty)).summary
    assert check_cookies(CookieSource.NONE) == CookieCheck()


@pytest.mark.parametrize(
    ("message", "code"),
    [
        ("Could not copy Chrome cookie database. See  https://github.com/yt-dlp/yt-dlp/issues/7271"
         "  for more info", ErrorCode.COOKIES_LOCKED),
        ("Failed to decrypt with DPAPI. See  https://github.com/yt-dlp/yt-dlp/issues/10927  for "
         "more info", ErrorCode.COOKIES_ENCRYPTED),
    ],
)  # fmt: skip
def test_check_explains_chromium_failures(monkeypatch, message, code):
    def fail(*_a, **_k):
        raise DownloadError(message)

    monkeypatch.setattr(yt_dlp.cookies, "extract_cookies_from_browser", fail)
    result = check_cookies(CookieSource.CHROME)
    assert result.error is not None and result.error.code is code
    assert not result.ok
    assert result.summary.startswith(result.error.title)


def test_check_missing_browser(monkeypatch):
    def fail(*_a, **_k):
        raise FileNotFoundError('could not find brave cookies database in "C:\\x"')

    monkeypatch.setattr(yt_dlp.cookies, "extract_cookies_from_browser", fail)
    assert check_cookies(CookieSource.BRAVE).error.code is ErrorCode.COOKIES_UNREADABLE


def test_probe_reports_a_missing_cookie_file(tmp_path):
    with pytest.raises(probe.ProbeError) as err:
        probe.probe_video(
            f"https://www.youtube.com/watch?v={VID}",
            {COOKIE_FILE_KEY: str(tmp_path / "gone.txt")},
        )
    assert classify(str(err.value)).code is ErrorCode.COOKIES_UNREADABLE


# --- end to end -------------------------------------------------------------------------


@needs_ffmpeg
def test_worker_sends_file_cookies_and_leaves_the_file_alone(server, media, tmp_path):
    cookies = tmp_path / "cookies.txt"
    cookies.write_text(netscape(("127.0.0.1", "SID", "s3cret")), encoding="utf-8")
    before = cookies.read_bytes()
    spec = JobSpec(video_id=VID, title="Local test", embed_thumbnail=False)
    job = WorkerJob(
        spec, build_name(spec, tmp_path / "out", max_path=MAX_PATH),
        ytdlp_options={"ffmpeg_location": FFMPEG, COOKIE_FILE_KEY: str(cookies)},
        info=make_info(server, media),
    )  # fmt: skip
    buf = io.StringIO()
    assert run_job(job, EventWriter(buf)) == 0, buf.getvalue()
    assert Media.cookies and all("SID=s3cret" in c for c in Media.cookies)
    assert cookies.read_bytes() == before


def test_worker_reports_a_missing_cookie_file_plainly(tmp_path):
    spec = JobSpec(video_id=VID, title="Local test")
    job = WorkerJob(spec, build_name(spec, tmp_path, max_path=MAX_PATH),
                    ytdlp_options={COOKIE_FILE_KEY: str(tmp_path / "gone.txt")})  # fmt: skip
    buf = io.StringIO()
    assert run_job(job, EventWriter(buf)) == 1
    error = json.loads(buf.getvalue().splitlines()[-1])["error"]
    assert error["code"] == "COOKIES_UNREADABLE" and error["action"] == "use_cookies"
