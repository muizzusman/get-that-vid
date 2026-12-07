"""M3.2: the preview card, the thumbnail loader, the background fetch and the
controller that ties them to the main window. Thumbnails come from a local
HTTP server, so no test touches YouTube."""

import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
from PySide6.QtGui import QColor, QImage

from getthatvid.core.errors import ErrorCode
from getthatvid.core.models import LiveStatus
from getthatvid.core.options import build_options
from getthatvid.core.urls import parse_youtube_url
from getthatvid.ui.controller import MainController
from getthatvid.ui.fetch import VideoFetcher
from getthatvid.ui.main_window import MainWindow
from getthatvid.ui.preview_card import PreviewCard, ThumbnailLoader, elide_lines
from test_preview import load


def jpeg(width: int, height: int, colour: str = "#3366aa") -> bytes:
    img = QImage(width, height, QImage.Format.Format_RGB32)
    img.fill(QColor(colour))
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "JPG")
    return bytes(data.data())


class _Thumbs(BaseHTTPRequestHandler):
    files: dict[str, bytes] = {}  # noqa: RUF012
    hits: list[str] = []  # noqa: RUF012

    def log_message(self, *args):
        pass

    def do_GET(self):
        type(self).hits.append(self.path)
        data = self.files.get(self.path)
        if data is None:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def thumbs(qapp):
    _Thumbs.files = {
        "/good.jpg": jpeg(1280, 720),
        "/other.jpg": jpeg(640, 360, "#aa3333"),
        "/placeholder.jpg": jpeg(120, 90, "#888888"),  # YouTube's "no maxres" image
        "/garbage.jpg": b"not an image",
    }
    _Thumbs.hits = []
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Thumbs)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()


# --- thumbnail loader ------------------------------------------------------------------


def test_loader_skips_missing_broken_and_placeholder_images(qtbot, thumbs):
    loader = ThumbnailLoader()
    urls = [f"{thumbs}/missing.jpg", f"{thumbs}/garbage.jpg", f"{thumbs}/placeholder.jpg",
            f"{thumbs}/good.jpg"]  # fmt: skip
    with qtbot.waitSignal(loader.loaded, timeout=10_000) as sig:
        loader.load(urls, 7)
    token, image = sig.args
    assert token == 7 and (image.width(), image.height()) == (1280, 720)


def test_loader_reports_failure_when_nothing_works(qtbot, thumbs):
    loader = ThumbnailLoader()
    with qtbot.waitSignal(loader.failed, timeout=10_000) as sig:
        loader.load([f"{thumbs}/missing.jpg", f"{thumbs}/placeholder.jpg"], 3)
    assert sig.args == [3]


def test_loader_caches(qtbot, thumbs):
    loader = ThumbnailLoader()
    with qtbot.waitSignal(loader.loaded, timeout=10_000):
        loader.load([f"{thumbs}/good.jpg"], 1)
    _Thumbs.hits.clear()
    with qtbot.waitSignal(loader.loaded) as sig:
        loader.load([f"{thumbs}/good.jpg"], 2)
    assert sig.args[0] == 2 and _Thumbs.hits == []


# --- the card ----------------------------------------------------------------------------


@pytest.fixture
def card(qtbot):
    c = PreviewCard()
    c.resize(380, 520)
    qtbot.addWidget(c)
    c.show()
    return c


def test_card_starts_empty_and_changes_state(card):
    assert card.state == PreviewCard.EMPTY
    card.show_loading("https://www.youtube.com/watch?v=x")
    assert card.state == PreviewCard.LOADING
    assert card.loading_page.hint.text().endswith("watch?v=x")
    card.show_error("This video is private", "Only invited people can watch it.")
    assert card.state == PreviewCard.ERROR
    assert card.error_page.title.property("role") == "error"
    card.show_notice("This is a playlist link", "…")
    assert card.error_page.title.property("role") == ""
    card.clear()
    assert card.state == PreviewCard.EMPTY


def test_card_shows_a_video_with_its_thumbnail(card, qtbot, thumbs):
    info = replace(load("multi_audio"), thumbnail=f"{thumbs}/good.jpg", view_count=1500,
                   upload_date="20240131")  # fmt: skip
    with qtbot.waitSignal(card.thumbnail_ready, timeout=10_000):
        card.show_video(info, build_options(info))
    assert card.state == PreviewCard.VIDEO
    assert card.title_label.toolTip() == info.title
    assert card.channel_label.text() == info.channel
    assert card.meta_label.text() == "1.5K views · 31 Jan 2024"
    assert [b.label for b in card.badges] == ["4K", "3 audio tracks", "CC"]
    assert card.thumbnail.has_image and card.thumbnail.pixmap() is not None
    assert card.thumbnail.duration.text() and card.thumbnail.duration.isVisible()
    t = card.thumbnail
    assert abs(t.width() / t.height() - 16 / 9) < 0.02


def test_live_video_says_live_on_the_thumbnail(card):
    card.show_video(replace(load("short"), live_status=LiveStatus.IS_LIVE, duration=None))
    assert card.thumbnail.duration.text() == "LIVE"
    assert card.badges[0].label == "LIVE"


def test_a_late_thumbnail_never_lands_on_the_next_video(card, qtbot):
    card.show_video(load("short"))
    old = card._token
    card.show_video(load("hdr_4k60"))
    img = QImage(640, 360, QImage.Format.Format_RGB32)
    with qtbot.assertNotEmitted(card.thumbnail_ready):
        card._loader.loaded.emit(old, img)
    assert not card.thumbnail.has_image


def test_badges_are_replaced_not_added(card):
    info = load("hdr_4k60")
    card.show_video(info, build_options(info))
    card.show_video(load("short"))
    assert [b.label for b in card.badges] == ["Short"]


def test_long_titles_are_cut_to_three_lines(card):
    font = card.title_label.font()
    text = " ".join(["Extraordinarily"] * 40)
    out = elide_lines(text, font, 200, 3)
    assert out.count("\n") == 2 and out.endswith("…")
    assert elide_lines("Short title", font, 200, 3) == "Short title"
    card.show_video(replace(load("short"), title=text))
    assert card.title_label.text().count("\n") <= 2 and card.title_label.toolTip() == text


# --- background fetch -------------------------------------------------------------------


def test_fetcher_delivers_info_and_options(qtbot):
    info = load("short")
    fetcher = VideoFetcher(lambda url: info)
    with qtbot.waitSignal(fetcher.fetched) as sig:
        fetcher.fetch(parse_youtube_url(info.id))
    assert sig.args[1] is info and sig.args[2].resolutions


def test_fetcher_turns_failures_into_plain_errors(qtbot):
    def probe(url):
        raise RuntimeError(
            "ERROR: [youtube] x: Private video. Sign in if you've been granted access"
        )

    fetcher = VideoFetcher(probe)
    with qtbot.waitSignal(fetcher.failed) as sig:
        fetcher.fetch(parse_youtube_url("dQw4w9WgXcQ"))
    assert sig.args[1].code is ErrorCode.PRIVATE


def test_only_the_newest_fetch_is_answered(qtbot):
    release = threading.Event()
    first, second = load("short"), load("hdr_4k60")

    def probe(url):
        if url.video_id == first.id:
            release.wait(5)
            return first
        return second

    fetcher = VideoFetcher(probe)
    got = []
    fetcher.fetched.connect(lambda token, info, options: got.append(info.id))
    fetcher.fetch(parse_youtube_url(first.id))
    fetcher.fetch(parse_youtube_url(second.id))
    qtbot.waitUntil(lambda: got == [second.id])
    release.set()
    assert fetcher.wait(5000)
    qtbot.wait(50)
    assert got == [second.id]


# --- the controller -------------------------------------------------------------------------


@pytest.fixture
def wired(qtbot, monkeypatch):
    # The card would fetch real YouTube thumbnails; the loader has its own tests.
    monkeypatch.setattr(ThumbnailLoader, "load", lambda self, urls, token: None)
    window = MainWindow()
    qtbot.addWidget(window)
    calls = []
    result = {"info": load("hdr_4k60"), "error": None}

    def probe(url):
        calls.append(url)
        if result["error"]:
            raise result["error"]
        return result["info"]

    controller = MainController(window, VideoFetcher(probe))
    return window, controller, calls, result


def test_pasting_a_video_link_fills_the_card(qtbot, wired):
    window, controller, calls, _ = wired
    window.open_url("https://youtu.be/dQw4w9WgXcQ")
    assert window.preview.state in (PreviewCard.LOADING, PreviewCard.VIDEO)
    qtbot.waitUntil(lambda: window.preview.state == PreviewCard.VIDEO)
    assert controller.info.id == load("hdr_4k60").id and controller.options is not None
    assert calls[0].video_id == "dQw4w9WgXcQ"
    assert "HDR" in [b.label for b in window.preview.badges]


def test_a_failed_lookup_shows_why(qtbot, wired):
    window, controller, _, result = wired
    result["error"] = RuntimeError("ERROR: [youtube] x: This video is unavailable")
    window.open_url("dQw4w9WgXcQ")
    qtbot.waitUntil(lambda: window.preview.state == PreviewCard.ERROR)
    assert window.preview.error_page.title.text() == "Video unavailable"
    assert controller.info is None


def test_playlist_links_get_a_notice_not_a_lookup(qtbot, wired):
    window, _, calls, _ = wired
    window.open_url("https://www.youtube.com/playlist?list=PLabc123")
    assert window.preview.state == PreviewCard.ERROR
    assert "playlist" in window.preview.error_page.title.text()
    assert window.preview.error_page.title.property("role") == ""
    qtbot.wait(50)
    assert calls == []


def test_keyboard_paste_end_to_end(qtbot, wired):
    from PySide6.QtGui import QGuiApplication

    window, *_ = wired
    window.show()
    qtbot.waitExposed(window)
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow)  # shortcuts fire in the active window only
    QGuiApplication.clipboard().setText("https://www.youtube.com/shorts/dQw4w9WgXcQ")
    window.get_button.setFocus()
    qtbot.keyClick(window.get_button, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
    qtbot.waitUntil(lambda: window.preview.state == PreviewCard.VIDEO)
