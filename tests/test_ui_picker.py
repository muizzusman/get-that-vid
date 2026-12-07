"""M3.4: the background playlist listing, the picker dialog and the controller."""

import threading

import pytest
from PySide6.QtCore import Qt

from getthatvid.core.choices import Preset
from getthatvid.core.jobspec import DownloadMode
from getthatvid.core.picker import MIX_LIMIT
from getthatvid.core.probe import ProbeCancelled, ProbeError
from getthatvid.core.urls import parse_youtube_url
from getthatvid.ui import fetch
from getthatvid.ui.controller import MainController
from getthatvid.ui.fetch import PlaylistFetcher, VideoFetcher
from getthatvid.ui.main_window import MainWindow
from getthatvid.ui.playlist_picker import COL_LENGTH, COL_TITLE, PlaylistPicker
from test_picker import HEADER, entry

PLAYLIST = "https://www.youtube.com/playlist?list=PLx"


class FakeListing:
    def __init__(self, header, entries, error=None, gate=None):
        self.header, self._entries, self._error, self._gate = header, entries, error, gate

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def __iter__(self):
        for i, e in enumerate(self._entries):
            if self._gate is not None and i == 1:
                self._gate.wait(5)  # hold after the first entry until the test lets go
            yield e
        if self._error is not None:
            raise self._error


def make_lister(entries, error=None, gate=None, calls=None):
    def lister(url, cancel):
        if calls is not None:
            calls.append((url, cancel))
        return FakeListing(HEADER, entries, error, gate)

    return lister


# --- fetcher ------------------------------------------------------------------------------


def test_fetcher_streams_header_batches_and_finish(qtbot, monkeypatch):
    monkeypatch.setattr(fetch, "BATCH_SIZE", 4)
    f = PlaylistFetcher(make_lister([entry(i) for i in range(1, 11)]))
    got, headers = [], []
    f.header_ready.connect(lambda _t, h: headers.append(h))
    f.entries_found.connect(lambda _t, batch: got.append(len(batch)))
    with qtbot.waitSignal(f.finished, timeout=5000):
        f.start(parse_youtube_url(PLAYLIST))
    assert headers == [HEADER]
    assert sum(got) == 10 and max(got) <= 4


def test_fetcher_reports_failures_in_plain_language(qtbot):
    f = PlaylistFetcher(make_lister([], error=ProbeError("HTTP Error 404: Not Found")))
    with qtbot.waitSignal(f.failed, timeout=5000) as sig:
        f.start(parse_youtube_url(PLAYLIST))
    token, error = sig.args
    assert token == f.token
    assert error.message == "HTTP Error 404: Not Found" and error.title  # plain-language info


def test_fetcher_cancel_drops_the_rest(qtbot):
    gate = threading.Event()
    calls = []
    f = PlaylistFetcher(make_lister([entry(i) for i in range(1, 6)], gate=gate, calls=calls))
    finished, batches = [], []
    f.finished.connect(finished.append)
    f.entries_found.connect(lambda _t, b: batches.append(b))
    f.start(parse_youtube_url(PLAYLIST))
    qtbot.waitUntil(lambda: bool(calls))
    f.cancel()
    assert calls[0][1].is_set()  # the listing is told to stop
    gate.set()
    assert f.wait(5000)
    qtbot.wait(50)
    assert finished == [] and batches == []


def test_fetcher_ignores_a_cancelled_listing(qtbot):
    f = PlaylistFetcher(make_lister([], error=ProbeCancelled("stop")))
    failed = []
    f.failed.connect(lambda *a: failed.append(a))
    f.start(parse_youtube_url(PLAYLIST))
    assert f.wait(5000)
    qtbot.wait(50)
    assert failed == []


# --- dialog --------------------------------------------------------------------------------


@pytest.fixture
def picker(qtbot):
    p = PlaylistPicker("playlist", base_template="%(title)s [%(id)s]")
    qtbot.addWidget(p)
    p.set_header(HEADER)
    return p


def rows(p):
    return [p.tree.topLevelItem(i) for i in range(p.tree.topLevelItemCount())]


def test_picker_lists_and_selects_everything_downloadable(picker):
    picker.add_entries([entry(1, duration=65), entry(2, "[Private video]"), entry(3)])
    assert picker.loading and "Loading… 3 found so far" in picker.info_label.text()
    picker.set_finished()
    assert picker.info_label.text() == "3 videos · 1 can't be downloaded"
    items = rows(picker)
    assert items[0].text(COL_LENGTH) == "1:05"
    assert not items[1].flags() & Qt.ItemFlag.ItemIsEnabled
    assert items[1].text(COL_LENGTH) == "Private or members only"
    assert [e.index for e in picker.selected_entries()] == [1, 3]
    assert picker.download_button.text() == "Download 2 videos"
    assert picker.count_label.text() == "2 selected · 6:05"
    assert picker.folder_check.text() == "Put them in a folder named “My list”"


def test_filters_hide_rows_and_leave_them_out(picker):
    picker.add_entries([entry(1, "Intro", 60), entry(2, "Part 2", 540), entry(3, "Part 3", 1200)])
    picker.longer_check.setChecked(True)
    picker.minutes_spin.setValue(10)
    assert [r.isHidden() for r in rows(picker)] == [True, True, False]
    assert [e.index for e in picker.selected_entries()] == [3]
    assert picker.count_label.text().startswith("1 selected · 2 hidden by the filters")
    picker.longer_check.setChecked(False)
    picker.title_filter.setText("part")
    assert [e.index for e in picker.selected_entries()] == [2, 3]


def test_select_all_and_none_act_on_what_is_shown(picker):
    picker.add_entries([entry(1, "a"), entry(2, "b"), entry(3, "b")])
    picker.none_button.click()
    assert picker.selected_entries() == [] and not picker.download_button.isEnabled()
    picker.title_filter.setText("b")
    picker.all_button.click()
    picker.title_filter.clear()
    assert [e.index for e in picker.selected_entries()] == [2, 3]  # "a" stayed unticked


def test_ticking_a_row_updates_the_count(picker):
    picker.add_entries([entry(1), entry(2)])
    rows(picker)[0].setCheckState(COL_TITLE, Qt.CheckState.Unchecked)
    assert picker.download_button.text() == "Download 1 video"


def test_hide_shorts_only_when_the_listing_marks_them(picker):
    picker.add_entries([entry(1)])
    assert not picker.shorts_check.isVisibleTo(picker)  # a playlist doesn't say
    short = entry(2, is_short=True, duration=None)
    picker.add_entries([short])
    assert picker.shorts_check.isVisibleTo(picker)
    assert rows(picker)[1].text(COL_LENGTH) == "Short"
    picker.shorts_check.setChecked(True)
    assert [e.index for e in picker.selected_entries()] == [1]


def test_jobs_use_the_shared_choice_and_folder(picker):
    picker.add_entries([entry(1), entry(2)])
    picker.preset_combo.setCurrentIndex(picker.preset_combo.findData(Preset.MP3))
    jobs = picker.jobs()
    assert [j.video_id for j in jobs] == ["vid00000001", "vid00000002"]
    assert all(j.mode is DownloadMode.AUDIO_ONLY and j.playlist_title == "My list" for j in jobs)
    assert jobs[0].filename == "%(playlist_title)s/%(title)s [%(id)s]"
    picker.folder_check.setChecked(False)
    assert picker.jobs()[0].filename is None


def test_listing_errors(qtbot):
    from getthatvid.core.errors import classify

    p = PlaylistPicker("playlist")
    qtbot.addWidget(p)
    p.set_error(classify(ProbeError("This playlist does not exist")))
    assert not p.loading and p.error_label.isVisibleTo(p)
    assert p.title_label.text() == p.error.title
    p2 = PlaylistPicker("playlist")
    qtbot.addWidget(p2)
    p2.add_entries([entry(1)])
    p2.set_error(classify(ProbeError("HTTP Error 500")))
    assert p2.error_label.text().startswith("Only part of the list could be loaded.")
    assert p2.download_button.isEnabled()  # what did load can still be downloaded


def test_limit_note(qtbot):
    p = PlaylistPicker("playlist", limit=2)
    qtbot.addWidget(p)
    p.add_entries([entry(1), entry(2)])
    p.set_finished()
    assert p.info_label.text().endswith("showing the first 2")


# --- controller -----------------------------------------------------------------------------


@pytest.fixture
def wired(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    queued, calls = [], []
    lister = PlaylistFetcher(make_lister([entry(1), entry(2), entry(3)], calls=calls), window)
    controller = MainController(
        window,
        VideoFetcher(lambda u: None),
        queued.append,
        lister=lister,
        filename_template=lambda: "%(channel)s - %(title)s",
    )
    return window, controller, queued, calls


def test_playlist_link_opens_the_picker_and_queues_each_pick(qtbot, wired):
    window, controller, queued, _ = wired
    window.open_url(PLAYLIST)
    picker = controller.picker
    assert picker is not None and picker.isVisible() and picker.isModal()
    assert window.preview.error_page.title.text() == "This is a playlist link"
    assert window.preview.error_page.title.property("role") == ""  # a notice, not an error
    qtbot.waitUntil(lambda: not picker.loading)
    assert picker.header == HEADER and len(picker.entries) == 3
    rows(picker)[1].setCheckState(COL_TITLE, Qt.CheckState.Unchecked)
    picker.download_button.click()
    assert [s.video_id for s in queued] == ["vid00000001", "vid00000003"]
    assert all(s.filename == "%(playlist_title)s/%(channel)s - %(title)s" for s in queued)
    assert window.statusBar().currentMessage() == "Added 2 videos from My list to the queue"
    assert controller.picker is None  # closed and forgotten


def test_cancelling_the_picker_stops_the_listing(qtbot, wired):
    window, controller, queued, calls = wired
    window.open_url(PLAYLIST)
    qtbot.waitUntil(lambda: bool(calls))
    controller.picker.cancel_button.click()
    assert calls[0][1].is_set()
    assert controller.picker is None and queued == []


def test_a_new_link_replaces_the_open_picker(qtbot, wired):
    window, controller, _, calls = wired
    window.open_url(PLAYLIST)
    first = controller.picker
    controller.open(parse_youtube_url("https://www.youtube.com/@SomeChannel"))
    assert controller.picker is not first and not first.isVisible()
    assert controller.picker.windowTitle() == "Choose videos from this channel"
    assert calls[0][1].is_set()


def test_mixes_are_capped(qtbot, wired):
    window, controller, _, _ = wired
    window.open_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=RDdQw4w9WgXcQ")
    assert controller.picker is None  # a video link: the video is shown, not the Mix
    controller.open_list(parse_youtube_url("https://www.youtube.com/playlist?list=RDdQw4w9WgXcQ"))
    assert controller.picker.limit == MIX_LIMIT


def test_without_a_lister_playlists_show_a_notice(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    controller = MainController(window, VideoFetcher(lambda u: None))
    window.open_url(PLAYLIST)
    assert controller.picker is None
    assert window.preview.error_page.title.text() == "This is a playlist link"
