"""M3.8: links in text, drops, the clipboard toast, the tray and notifications."""

from pathlib import Path

import pytest
from PySide6.QtCore import QMimeData, QObject, QPointF, Qt, QUrl, Signal
from PySide6.QtGui import QDropEvent
from PySide6.QtWidgets import QSystemTrayIcon

from getthatvid.core.errors import ErrorCode, ErrorInfo
from getthatvid.core.jobspec import JobSpec
from getthatvid.core.models import VideoInfo
from getthatvid.core.probe import ProbeError
from getthatvid.core.urls import UrlKind, find_youtube_urls, parse_youtube_url
from getthatvid.services.store import JobState
from getthatvid.ui.clipboard import ClipboardWatcher, LinkToast
from getthatvid.ui.controller import MainController
from getthatvid.ui.fetch import VideoFetcher
from getthatvid.ui.main_window import MainWindow, links_from_mime
from getthatvid.ui.playlist_picker import COL_LENGTH, COL_TITLE
from getthatvid.ui.queue_model import QueueRow
from getthatvid.ui.tray import DownloadNotifier, Tray

A, B, C = "dQw4w9WgXcQ", "jNQXAC9IVRw", "9bZkp7q19f0"


# --- finding links ----------------------------------------------------------------------------


def test_find_youtube_urls():
    text = (
        f"watch this: https://youtu.be/{A}?si=track, and (www.youtube.com/watch?v={B}).\n"
        f"again https://www.youtube.com/watch?v={A} not https://vimeo.com/123 nor "
        f"notyoutube.com/watch?v={C}; list youtube.com/playlist?list=PLabc123 “https://youtu.be/{C}”"
    )
    found = find_youtube_urls(text)
    assert [u.video_id or u.playlist_id for u in found] == [A, B, "PLabc123", C]
    assert found[2].kind is UrlKind.PLAYLIST
    assert find_youtube_urls(text, limit=2) == found[:2]
    assert find_youtube_urls("") == [] and find_youtube_urls("no links here") == []


def test_links_from_mime(tmp_path):
    listing = tmp_path / "list.txt"
    listing.write_text(f"https://youtu.be/{A}\n# comment\nhttps://youtu.be/{B}\n", "utf-8")
    other = tmp_path / "notes.md"
    other.write_text(f"https://youtu.be/{C}", "utf-8")
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(listing)), QUrl.fromLocalFile(str(other)),
                  QUrl(f"https://www.youtube.com/watch?v={C}")])  # fmt: skip
    assert [u.video_id for u in links_from_mime(mime)] == [A, B, C]  # .md ignored
    text = QMimeData()
    text.setText(f"hello https://youtu.be/{B}")
    assert [u.video_id for u in links_from_mime(text)] == [B]


# --- dropping on the window ------------------------------------------------------------------


def drop(window, mime):
    event = QDropEvent(QPointF(10, 10), Qt.DropAction.CopyAction, mime,
                       Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)  # fmt: skip
    window.dropEvent(event)
    return event


def text_mime(text):
    mime = QMimeData()
    mime.setText(text)
    return mime


def info(video_id, title):
    return VideoInfo(id=video_id, title=title, source_url="u", duration=61,
                     webpage_url=f"https://www.youtube.com/watch?v={video_id}")  # fmt: skip


@pytest.fixture
def wired(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    queued, probed = [], []

    def probe(url):
        probed.append(url.video_id)
        if url.video_id == C:
            raise ProbeError("ERROR: [youtube] 9bZkp7q19f0: Private video")
        return info(url.video_id, f"Title of {url.video_id}")

    ctl = MainController(window, VideoFetcher(lambda u: None), queued.append, link_probe=probe)
    return window, ctl, queued, probed


def test_dropping_one_link_opens_it(qtbot, wired):
    window = wired[0]
    opened = []
    window.url_submitted.connect(opened.append)
    drop(window, text_mime(f"https://youtu.be/{A}"))
    assert [u.video_id for u in opened] == [A]
    assert window.url_bar.text() == f"https://www.youtube.com/watch?v={A}"


def test_dropping_nothing_useful_explains(qtbot, wired):
    window, _, _, _ = wired
    drop(window, text_mime("just some text"))
    assert "no YouTube links" in window.url_error.text()


def test_dropping_several_links_opens_the_picker(qtbot, wired):
    window, ctl, queued, probed = wired
    drop(window, text_mime(f"https://youtu.be/{A}\nhttps://youtu.be/{C}\nhttps://youtu.be/{B}\n"
                           "https://www.youtube.com/playlist?list=PLabc123"))  # fmt: skip
    picker = ctl.picker
    assert picker is not None and picker.kind == "links"
    assert picker.windowTitle() == "Choose videos from these links"
    assert not picker.folder_check.isVisibleTo(picker) and not picker.folder_check.isChecked()
    assert "Skipped 1 playlist or channel link" in window.statusBar().currentMessage()
    qtbot.waitUntil(lambda: not picker.loading, timeout=5000)
    assert probed == [A, C, B]
    assert picker.title_label.text() == "Videos from these links"
    items = [picker.tree.topLevelItem(i) for i in range(picker.tree.topLevelItemCount())]
    titles = [item.text(COL_TITLE) for item in items]
    assert titles[0] == f"Title of {A}" and titles[2] == f"Title of {B}"
    bad = picker.tree.topLevelItem(1)
    assert not bad.flags() & Qt.ItemFlag.ItemIsEnabled
    assert bad.text(COL_LENGTH) == "This video is private"
    picker.download_button.click()
    assert [s.video_id for s in queued] == [A, B]
    assert all(s.playlist_title is None and s.playlist_id is None for s in queued)
    assert queued[0].title == f"Title of {A}"
    assert window.statusBar().currentMessage() == "Added 2 videos to the queue"


def test_only_list_links_open_the_first(qtbot, wired):
    window, ctl, _, _ = wired
    ctl.lister = None
    opened = []
    window.url_submitted.connect(opened.append)
    ctl.open_links([parse_youtube_url("https://www.youtube.com/playlist?list=PLaaa111"),
                    parse_youtube_url("https://www.youtube.com/@Some")])  # fmt: skip
    assert [u.kind for u in opened] == [UrlKind.PLAYLIST]
    assert "one at a time" in window.statusBar().currentMessage()


# --- clipboard --------------------------------------------------------------------------------


class FakeClipboard(QObject):
    dataChanged = Signal()

    def __init__(self):
        super().__init__()
        self.value, self.ours = "", False

    def text(self):
        return self.value

    def ownsClipboard(self):
        return self.ours

    def copy(self, text, ours=False):
        self.value, self.ours = text, ours
        self.dataChanged.emit()


def test_clipboard_watcher(qtbot):
    clip = FakeClipboard()
    on = [True]
    bar = [""]
    w = ClipboardWatcher(clip, lambda: on[0], current_url=lambda: bar[0])
    got = []
    w.link_copied.connect(got.append)
    clip.copy("no link")
    clip.copy(f"look https://youtu.be/{A}?si=1")
    clip.copy(f"https://www.youtube.com/watch?v={A}")  # the same video again: once only
    assert [u.video_id for u in got] == [A]
    clip.copy(f"https://youtu.be/{B}", ours=True)  # copied by the app itself
    bar[0] = f"https://youtu.be/{C}"
    clip.copy(f"https://youtu.be/{C}")  # already in the URL bar
    on[0] = False
    clip.copy("https://www.youtube.com/playlist?list=PLabc123")
    assert [u.video_id for u in got] == [A]


def test_link_toast(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    window.resize(900, 600)
    window.show()
    toast = LinkToast(window, timeout_ms=100)
    added = []
    toast.add_requested.connect(added.append)
    url = parse_youtube_url("https://www.youtube.com/playlist?list=PLabc123")
    toast.show_link(url)
    assert toast.isVisible() and toast.text.text() == "You copied a YouTube playlist link"
    assert toast.geometry().right() <= window.width() and toast.y() > window.height() / 2
    toast.add_button.click()
    assert added == [url] and not toast.isVisible()
    toast.show_link(url)
    qtbot.waitUntil(lambda: not toast.isVisible(), timeout=3000)  # goes away by itself


# --- tray -------------------------------------------------------------------------------------


class FakeIcon(QObject):
    activated = Signal(object)
    messageClicked = Signal()

    def __init__(self):
        super().__init__()
        self.tooltip, self.messages, self.visible, self.menu = "", [], False, None

    def setContextMenu(self, menu):
        self.menu = menu

    def setToolTip(self, text):
        self.tooltip = text

    def showMessage(self, title, body, *_):
        self.messages.append((title, body))

    def show(self):
        self.visible = True

    def hide(self):
        self.visible = False


@pytest.fixture
def tray(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    calls = []
    icon = FakeIcon()
    t = Tray(window, quit_app=lambda: calls.append("quit"), pause_all=lambda: calls.append("pause"),
             resume_all=lambda: calls.append("resume"), icon=icon)  # fmt: skip
    return window, t, icon, calls


def test_tray_menu_tooltip_and_quit(tray):
    window, t, icon, calls = tray
    assert icon.visible and icon.tooltip == "Get That Vid"
    assert [a.text() for a in icon.menu.actions() if a.text()] == [
        "Open Get That Vid", "Paste link", "Pause all", "Resume all", "Quit"]  # fmt: skip
    window.set_activity(2, 3)
    assert icon.tooltip == "Get That Vid · 2 downloading · 3 queued"
    t.pause_action.trigger()
    t.resume_action.trigger()
    t.quit_action.trigger()
    assert calls == ["pause", "resume", "quit"] and window.quitting


def test_close_to_tray(qtbot, tray):
    window, _t, icon, _ = tray
    window.show()
    window.close_to_tray = lambda: True
    window.close()
    assert not window.isVisible()
    told = (
        "Get That Vid is still running",
        "Downloads carry on here. Right-click this icon to quit.",
    )
    assert icon.messages == [told]
    icon.activated.emit(QSystemTrayIcon.ActivationReason.Trigger)
    assert window.isVisible()
    window.close()
    assert len(icon.messages) == 1  # said once
    window.quitting = True
    window.close_to_tray = lambda: True
    window.show()
    window.close()
    assert not window.isVisible()


def test_notification_click_runs_its_action(tray):
    _, t, icon, _ = tray
    clicked = []
    t.notify("Title", "Body", lambda: clicked.append(1))
    icon.messageClicked.emit()
    icon.messageClicked.emit()  # once only
    assert clicked == [1] and icon.messages[-1] == ("Title", "Body")


# --- notifications ----------------------------------------------------------------------------


class Rows:
    def __init__(self, rows):
        self.rows = {r.id: r for r in rows}

    def get(self, job_id):
        return self.rows.get(job_id)


def row(n, state, **kw):
    return QueueRow(id=n, spec=JobSpec(video_id=f"vid{n:08d}", title=f"Video {n}"),
                    state=state, **kw)  # fmt: skip


@pytest.fixture
def notifier(tray, tmp_path):
    _window, t, icon, _ = tray
    f = tmp_path / "Video 1.mp4"
    f.write_bytes(b"x")
    rows = Rows([row(1, JobState.DONE, files=(str(f),)), row(2, JobState.DONE),
                 row(3, JobState.FAILED, error=ErrorInfo.from_dict({"code": ErrorCode.PRIVATE})),
                 row(4, JobState.DONE)])  # fmt: skip
    state = {"enabled": True, "in_view": False}
    opened, queue = [], []
    n = DownloadNotifier(t, rows, enabled=lambda: state["enabled"],
                         in_view=lambda: state["in_view"], opener=opened.append,
                         show_queue=lambda: queue.append(1), group_ms=10_000)  # fmt: skip
    return n, icon, state, opened, queue, f


def done(n, jid, state="done"):
    n.on_event(jid, "state", {"state": state, "error": None})


def test_one_finished_download_opens_its_file(notifier):
    n, icon, _, opened, _, f = notifier
    done(n, 1)
    n.flush()
    assert icon.messages[-1] == ("Download finished", "Video 1")
    icon.messageClicked.emit()
    assert opened == [f]


def test_a_notification_never_opens_the_subtitles(notifier):
    n, icon, _, opened, queue, f = notifier
    srt = f.with_suffix(".en.srt")
    srt.write_bytes(b"x")
    n.model.rows[1].files = (str(f), str(srt))
    done(n, 1)
    n.flush()
    f.unlink()
    icon.messageClicked.emit()
    assert opened == [] and queue == [1]


def test_several_are_grouped(notifier):
    n, icon, _, _, queue, _ = notifier
    for jid in (1, 2, 4):
        done(n, jid)
    n.flush()
    assert icon.messages[-1] == ("3 downloads finished", "Video 1, Video 2, Video 4")
    icon.messageClicked.emit()
    assert queue == [1]
    done(n, 1)
    done(n, 3, "failed")
    n.flush()
    assert icon.messages[-1] == ("Downloads", "1 finished, 1 failed")


def test_a_failure(notifier):
    n, icon, _, _, queue, _ = notifier
    done(n, 3, "failed")
    n.flush()
    title, body = icon.messages[-1]
    assert title == "Download failed" and body.startswith("Video 3: ")
    icon.messageClicked.emit()
    assert queue == [1]


def test_quiet_when_off_in_view_or_other_events(notifier):
    n, icon, state, _, _, _ = notifier
    before = len(icon.messages)
    state["in_view"] = True
    done(n, 1)
    state["in_view"], state["enabled"] = False, False
    done(n, 2)
    state["enabled"] = True
    done(n, 4, "running")
    n.on_event(4, "progress", {"progress": 5})
    done(n, 99)  # unknown job
    n.flush()
    assert len(icon.messages) == before


def test_missing_file_shows_the_queue(notifier):
    n, icon, _, opened, queue, f = notifier
    f.unlink()
    done(n, 1)
    n.flush()
    icon.messageClicked.emit()
    assert opened == [] and queue == [1]


def test_app_icon_exists():
    from getthatvid.ui.tray import ICON, app_icon

    assert Path(ICON).is_file() and not app_icon().isNull()
