"""M3.3: Simple and Advanced options, the plan line and Download (fixes F02, F13, F15)."""

import json
from functools import cache
from pathlib import Path

import pytest
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter

from getthatvid.core.choices import Preset
from getthatvid.core.jobspec import (
    AudioOutput,
    ClipRange,
    CodecChoice,
    Container,
    DownloadMode,
    SubtitleFormat,
)
from getthatvid.core.models import VideoInfo
from getthatvid.core.options import SubtitleKind, build_options
from getthatvid.core.urls import parse_youtube_url
from getthatvid.ui.controller import MainController
from getthatvid.ui.fetch import VideoFetcher
from getthatvid.ui.main_window import ADVANCED, SIMPLE, MainWindow
from getthatvid.ui.options_panel import AdvancedPage, SeekPreview
from getthatvid.ui.preview_card import ThumbnailLoader

FIXTURES = Path(__file__).parents[1] / "fixtures" / "info"


@cache
def _raw(name: str) -> dict:
    raw = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    for f in raw["formats"]:
        f["url"] = f"https://example.invalid/{f['format_id']}"
    return raw


def load(name: str):
    raw = _raw(name)
    info = VideoInfo.from_info(raw, raw["_source_url"])
    return info, build_options(info)


@pytest.fixture
def ui(qtbot, monkeypatch):
    """A window + controller showing *name*; ``ui.show(name)`` switches videos."""
    monkeypatch.setattr(ThumbnailLoader, "load", lambda self, urls, token: None)
    window = MainWindow()
    qtbot.addWidget(window)
    queued = []

    class UI:
        def __init__(self):
            self.window = window
            self.queued = queued
            self.controller = MainController(window, VideoFetcher(lambda u: None), queued.append)
            self.panel = self.controller.panel
            self.simple = self.panel.simple
            self.adv = self.panel.advanced
            self.footer = self.panel.footer

        def show(self, name="hdr_4k60"):
            info, options = load(name)
            self.window.url_bar.setText(info.webpage_url)
            self.controller._fetched(1, info, options)
            self.info, self.options = info, options
            return self

        def mode(self, which):
            self.window.mode_group.button(which).click()

        def plan_text(self):
            self.panel.refresh()
            return self.footer.summary.text()

    return UI()


def row_visible(page: AdvancedPage, form, widget) -> bool:
    return form.isRowVisible(widget)


# --- layout ------------------------------------------------------------------------------


def test_empty_until_a_video_is_loaded(ui):
    assert not ui.panel.has_video
    assert ui.footer.isHidden()
    assert ui.window.options_stack.widget(SIMPLE) is ui.simple
    assert ui.window.options_stack.widget(ADVANCED) is ui.adv
    assert ui.footer.parent() is ui.window.options_card


# --- simple -----------------------------------------------------------------------------


def test_simple_offers_the_presets_for_this_video(ui):
    ui.show("short")  # a 1080p Short: no "1080p" preset
    assert list(ui.simple.buttons) == [Preset.BEST, Preset.P720, Preset.P480, Preset.MP3,
                                       Preset.M4A]  # fmt: skip
    assert ui.simple.buttons[Preset.BEST].text() == "Best (plays everywhere)"
    assert ui.simple.preset is Preset.BEST
    assert ui.simple.buttons[Preset.MP3].toolTip()


def test_picking_a_preset_updates_the_plan(ui):
    ui.show()
    assert ui.plan_text().startswith("2160p · VP9 · MP4 · no re-encode · about ")
    ui.simple.buttons[Preset.P1080].click()
    assert ui.plan_text().startswith("1080p · H.264 · MP4")
    ui.simple.buttons[Preset.MP3].click()
    assert ui.plan_text().startswith("Audio · Opus 133 kbps → MP3")
    spec = ui.panel.spec()
    assert (spec.mode, spec.audio_output) == (DownloadMode.AUDIO_ONLY, AudioOutput.MP3)


def test_plan_refreshes_on_its_own_after_a_change(ui, qtbot):
    ui.show()
    ui.panel.refresh()
    ui.simple.buttons[Preset.P720].click()
    qtbot.waitUntil(lambda: ui.footer.summary.text().startswith("720p"))


# --- advanced: what's shown ----------------------------------------------------------------


def test_advanced_hides_what_doesnt_apply(ui):
    ui.show("hdr_4k60")
    ui.mode(ADVANCED)
    a = ui.adv
    # Video download: no audio-format box (F13), but the video settings are there.
    assert not a._audio_form.isRowVisible(a.audio_format_combo)
    assert a.video_box.isVisibleTo(a) and a.audio_box.isVisibleTo(a)
    assert a._video_form.isRowVisible(a.hdr_check)  # this video has HDR
    assert a._video_form.isRowVisible(a.fps_combo)  # 30 and 60 fps
    assert not a._audio_form.isRowVisible(a.track_combo)  # one audio track
    assert not a.chapters_check.isVisibleTo(a)  # no chapters

    a.mode_combo.setCurrentIndex(a.mode_combo.findData(DownloadMode.AUDIO_ONLY))
    assert not a.video_box.isVisibleTo(a)
    assert a._audio_form.isRowVisible(a.audio_format_combo)
    a.mode_combo.setCurrentIndex(a.mode_combo.findData(DownloadMode.VIDEO_ONLY))
    assert a.video_box.isVisibleTo(a) and not a.audio_box.isVisibleTo(a)


def test_advanced_shows_tracks_chapters_and_no_hdr_when_the_video_has_them(ui):
    ui.show("multi_audio")
    a = ui.adv
    assert a._audio_form.isRowVisible(a.track_combo)
    assert a.track_combo.count() == len(ui.options.audio_tracks)
    assert a.track_combo.currentData() == ui.options.default_audio_track.key
    assert a.chapters_check.isVisibleTo(a)
    assert not a._video_form.isRowVisible(a.hdr_check)


def test_cover_art_box_hides_for_files_that_cant_hold_one(ui):
    ui.show("hdr_4k60")
    ui.mode(ADVANCED)
    a = ui.adv

    def pick(box, data):
        box.setCurrentIndex(box.findData(data))

    assert a.thumb_check.isVisibleTo(a)  # MP4
    pick(a.container_combo, Container.WEBM)
    assert not a.thumb_check.isVisibleTo(a)
    pick(a.container_combo, Container.MKV)
    assert a.thumb_check.isVisibleTo(a)
    pick(a.mode_combo, DownloadMode.AUDIO_ONLY)
    pick(a.audio_format_combo, AudioOutput.WAV)
    assert not a.thumb_check.isVisibleTo(a)
    pick(a.audio_format_combo, AudioOutput.MP3)
    assert a.thumb_check.isVisibleTo(a)


def test_codecs_this_video_lacks_say_they_convert(ui):
    ui.show("hdr_4k60")  # no HEVC on YouTube
    a = ui.adv
    hevc = a.codec_combo.itemText(a.codec_combo.findData(CodecChoice.HEVC))
    h264 = a.codec_combo.itemText(a.codec_combo.findData(CodecChoice.H264))
    assert hevc.endswith("(converted, slow)") and h264 == "H.264"


# --- advanced: building the spec ------------------------------------------------------------


def test_advanced_follows_simple_until_edited(ui):
    ui.show()
    ui.simple.buttons[Preset.P720].click()
    assert ui.adv.res_combo.currentData() == 720
    ui.mode(ADVANCED)
    ui.adv.res_combo.setCurrentIndex(ui.adv.res_combo.findData(1440))
    ui.mode(SIMPLE)
    ui.simple.buttons[Preset.P480].click()
    assert ui.adv.res_combo.currentData() == 1440  # the user's own choice is kept
    assert ui.panel.spec().max_resolution == 480  # Simple still means Simple


def test_advanced_spec_carries_every_choice(ui):
    ui.show("multi_audio")
    ui.mode(ADVANCED)
    a, o = ui.adv, ui.options
    other = next(t for t in o.audio_tracks if not t.is_default)

    def pick(box, data):
        box.setCurrentIndex(box.findData(data))

    pick(a.res_combo, 720)
    pick(a.fps_combo, 24)
    pick(a.codec_combo, CodecChoice.AV1)
    pick(a.container_combo, Container.MKV)
    pick(a.abr_combo, o.audio_bitrates[-1])
    pick(a.track_combo, other.key)
    a.thumb_check.setChecked(False)
    a.chapters_check.setChecked(False)
    a.name_edit.setText("%(channel)s - %(title)s")
    spec = ui.panel.spec()
    assert spec.video_id == ui.info.id
    assert (spec.max_resolution, spec.max_fps, spec.codec, spec.container) == (
        720, 24, CodecChoice.AV1, Container.MKV)  # fmt: skip
    assert (spec.max_abr, spec.audio_track) == (o.audio_bitrates[-1], other.key)
    assert spec.audio_output is AudioOutput.ORIGINAL  # ignored for video downloads (F13)
    assert not spec.embed_thumbnail and spec.embed_metadata and not spec.embed_chapters
    assert spec.filename == "%(channel)s - %(title)s"
    assert f"Audio: {other.label}" in ui.plan_text()


def test_subtitles_search_pick_and_save_as_file(ui):
    ui.show("multi_audio")
    ui.mode(ADVANCED)
    a, o = ui.adv, ui.options
    rows = {a.sub_list.item(i).data(Qt.ItemDataRole.UserRole): a.sub_list.item(i)
            for i in range(a.sub_list.count())}  # fmt: skip
    translated = o.subtitles_of(SubtitleKind.TRANSLATED)
    assert translated and all(rows[t.key].isHidden() for t in translated)  # F15: on search
    assert all(not rows[t.key].isHidden() for t in o.subtitles_of(SubtitleKind.MANUAL))
    target = translated[0]
    a.sub_search.setText(target.lang)
    assert not rows[target.key].isHidden()
    rows[target.key].setCheckState(Qt.CheckState.Checked)
    a.sub_search.clear()
    assert not rows[target.key].isHidden()  # picked rows stay in view
    english = next(t for t in o.subtitles_of(SubtitleKind.MANUAL) if t.lang.startswith("en"))
    rows[english.key].setCheckState(Qt.CheckState.Checked)
    spec = ui.panel.spec()
    assert set(spec.subtitles) == {target.key, english.key} and spec.embed_subtitles
    assert a.sub_count.text() == "2 selected"
    assert not a.sub_format_combo.isVisibleTo(a)  # only for separate files

    a.sub_separate.setChecked(True)
    a.sub_format_combo.setCurrentIndex(a.sub_format_combo.findData(SubtitleFormat.VTT))
    assert a.sub_format_combo.isVisibleTo(a)
    spec = ui.panel.spec()
    assert not spec.embed_subtitles and spec.subtitle_format is SubtitleFormat.VTT
    assert "Subtitles as separate VTT files" in ui.plan_text()


def test_audio_only_saves_subtitles_as_files(ui):
    ui.show("multi_audio")
    ui.mode(ADVANCED)
    a = ui.adv
    a.sub_list.item(0).setCheckState(Qt.CheckState.Checked)
    a.mode_combo.setCurrentIndex(a.mode_combo.findData(DownloadMode.AUDIO_ONLY))
    assert not a.sub_embed.isVisibleTo(a) and a.sub_format_combo.isVisibleTo(a)
    spec = ui.panel.spec()
    assert not spec.embed_subtitles and not spec.problems(ui.options)
    assert ui.footer.download_button.isEnabled()


def test_clip_range_and_its_errors(ui):
    ui.show("hdr_4k60")
    ui.mode(ADVANCED)
    a = ui.adv
    assert not a.clip_fields.isVisibleTo(a)
    a.clip_check.setChecked(True)
    assert a.clip_fields.isVisibleTo(a)
    a.clip_start.setText("1:00")
    a.clip_end.setText("1:30")
    assert ui.panel.spec().clip == ClipRange(60, 90)
    assert "Only 1:00–1:30 (0:30)" in ui.plan_text()
    a.clip_end.setText("0:30")
    ui.panel.refresh()
    assert a.clip_error and a.clip_error_label.isVisibleTo(a)
    assert a.clip_error in ui.footer.problems.text()
    assert not ui.footer.download_button.isEnabled()
    a.clip_end.clear()  # empty end = to the end of the video
    ui.panel.refresh()
    assert ui.panel.spec().clip == ClipRange(60, ui.info.duration)
    assert ui.footer.download_button.isEnabled()
    a.clip_check.setChecked(False)
    assert ui.panel.spec().clip is None


def test_bad_filename_blocks_download(ui):
    ui.show()
    ui.mode(ADVANCED)
    ui.adv.name_edit.setText("%(title)s.%(ext)s")
    ui.panel.refresh()
    assert "extension" in ui.footer.problems.text()
    assert not ui.footer.download_button.isEnabled()
    ui.adv.name_edit.setText("My video")
    ui.panel.refresh()
    assert ui.footer.download_button.isEnabled()
    assert ui.panel.spec().filename == "My video"


def test_impossible_choices_block_download(ui):
    ui.show()
    ui.mode(ADVANCED)
    a = ui.adv
    a.codec_combo.setCurrentIndex(a.codec_combo.findData(CodecChoice.H264))
    a.container_combo.setCurrentIndex(a.container_combo.findData(Container.WEBM))
    ui.panel.refresh()
    assert "WebM" in ui.footer.problems.text()
    assert not ui.footer.download_button.isEnabled()


# --- download and the link (F02) --------------------------------------------------------------


def test_download_queues_the_fetched_video(ui):
    ui.show()
    ui.simple.buttons[Preset.P720].click()
    ui.footer.download_button.click()
    assert len(ui.queued) == 1
    spec = ui.queued[0]
    assert (spec.video_id, spec.title, spec.max_resolution) == (ui.info.id, ui.info.title, 720)
    assert ui.window.statusBar().currentMessage() == f"Added to the queue: {ui.info.title}"


def test_download_failure_is_reported(ui):
    ui.show()

    def broken(_spec):
        raise OSError("disk full")

    ui.controller.enqueue = broken
    ui.footer.download_button.click()
    assert "disk full" in ui.window.statusBar().currentMessage()


def test_editing_the_link_clears_the_options(ui):
    ui.show()
    # Another way of writing the same video keeps them.
    ui.window.url_bar.textEdited.emit(f"https://youtu.be/{ui.info.id}?t=5")
    assert ui.panel.has_video
    ui.window.url_bar.textEdited.emit("https://youtu.be/dQw4w9WgXcQ")
    assert not ui.panel.has_video and ui.controller.info is None
    assert ui.footer.isHidden()
    assert ui.simple._stack.currentIndex() == 0  # back to the empty state
    ui.footer.download_button.click()
    assert ui.queued == []


def test_a_new_link_clears_the_old_options(ui):
    ui.show()
    ui.controller.open(parse_youtube_url("https://youtu.be/dQw4w9WgXcQ"))
    assert not ui.panel.has_video and ui.footer.isHidden()


def test_switching_videos_rebuilds_the_options(ui):
    ui.show("multi_audio")
    ui.mode(ADVANCED)
    ui.adv.res_combo.setCurrentIndex(ui.adv.res_combo.findData(720))
    ui.show("short")
    assert ui.panel.spec().video_id == ui.info.id
    assert ui.adv.res_combo.currentData() is None  # fresh, not the last video's choice
    assert not ui.adv._audio_form.isRowVisible(ui.adv.track_combo)


# --- clip seek preview ----------------------------------------------------------------------


class FakeLoader(QObject):
    loaded = Signal(int, QImage)
    failed = Signal(int)

    def __init__(self):
        super().__init__()
        self.calls = []

    def load(self, urls, token):
        self.calls.append(urls)
        sheet = QImage(960, 540, QImage.Format.Format_RGB32)
        sheet.fill(QColor("#000000"))
        painter = QPainter(sheet)
        painter.fillRect(320, 180, 320, 180, QColor("#ffffff"))  # tile (1, 1) is white
        painter.end()
        self.loaded.emit(token, sheet)


def test_seek_preview_shows_the_storyboard_tile(qtbot):
    info, _ = load("short")
    board = {
        "format_id": "sb0", "format_note": "storyboard", "width": 320, "height": 180,
        "rows": 3, "columns": 3, "fps": 0.2,
        "fragments": [{"url": "https://i.ytimg.com/sb/M0.jpg", "duration": 45.0}],
    }  # fmt: skip
    info = VideoInfo(**{**info.__dict__, "raw": {**info.raw, "formats": [board]}})
    loader = FakeLoader()
    seek = SeekPreview(loader)
    qtbot.addWidget(seek)
    seek.info = info
    seek.show_time(22)  # tile 4: column 1, row 1
    assert loader.calls == [["https://i.ytimg.com/sb/M0.jpg"]]
    assert seek.shown_seconds == 22
    image = seek.pixmap().toImage()
    assert not image.isNull()
    # Only the white tile was kept, not the black sheet around it.
    w, h = image.width(), image.height()
    for x, y in ((w // 2, h // 2), (2, 2), (w - 3, h - 3)):
        assert QColor(image.pixel(x, y)).lightness() > 200


def test_seek_preview_falls_back_to_the_thumbnail(qtbot):
    info, _ = load("short")
    info = VideoInfo(**{**info.__dict__, "thumbnail": "https://i.ytimg.com/vi/x/hq.jpg"})
    loader = FakeLoader()
    seek = SeekPreview(loader)
    qtbot.addWidget(seek)
    seek.info = info
    seek.show_time(3)
    assert loader.calls == [[info.thumbnail]]


def test_typing_a_clip_time_moves_the_seek_preview(ui, monkeypatch):
    ui.show("short")
    ui.mode(ADVANCED)
    a = ui.adv
    seen = []
    monkeypatch.setattr(a.seek, "show_time", seen.append)
    a.clip_check.setChecked(True)
    a.clip_start.setText("0:12")
    a.clip_start.textEdited.emit("0:12")
    a.clip_end.setText("nonsense")
    a.clip_end.textEdited.emit("nonsense")  # not a time yet: nothing happens
    assert seen == [12.0]


@pytest.mark.parametrize("tokens", ["light", "dark"])
def test_checkbox_tick_image_ships_with_the_package(tokens):
    import re

    from getthatvid.ui.theme import DARK, LIGHT, stylesheet

    qss = stylesheet(DARK if tokens == "dark" else LIGHT)
    paths = re.findall(r"image: url\(([^)]+)\)", qss)
    names = {Path(p).name for p in paths}
    assert names == {f"check-{tokens}.svg", f"chevron-{tokens}.svg"}
    assert all(Path(p).is_file() for p in paths)


# --- M4.4: live streams and premieres --------------------------------------------------------


def _show_raw(ui, raw):
    info = VideoInfo.from_info(raw, raw["_source_url"])
    options = build_options(info)
    ui.window.url_bar.setText(info.webpage_url)
    ui.controller._fetched(1, info, options)
    return info


def test_live_stream_can_record_from_now_or_the_start(ui):
    _show_raw(ui, {**_raw("hdr_4k60"), "live_status": "is_live", "is_live": True})
    assert "records from now until you press Stop" in ui.plan_text()
    ui.mode(ADVANCED)
    assert not ui.adv.live_box.isHidden() and ui.adv.clip_box.isHidden()
    assert ui.adv.spec().live_from_start is False
    ui.adv.live_combo.setCurrentIndex(1)
    assert ui.adv.spec().live_from_start is True
    assert "records from the start" in ui.plan_text()


def test_upcoming_stream_can_be_queued_and_waits(ui):
    raw = {"id": "abcdefghijk", "title": "Soon", "live_status": "is_upcoming", "formats": [],
           "_source_url": "https://www.youtube.com/watch?v=abcdefghijk"}  # fmt: skip
    _show_raw(ui, raw)
    assert "Not started: waits for it" in ui.plan_text()
    assert ui.footer.download_button.isEnabled()
    assert len(ui.simple.buttons) == 6
    ui.mode(ADVANCED)
    assert ui.adv.live_combo.currentData() is True
    ui.footer.download_button.click()
    (queued,) = ui.queued
    assert queued.live_from_start and queued.wait_for_start


def test_ordinary_videos_have_no_live_choice(ui):
    ui.show()
    ui.mode(ADVANCED)
    assert ui.adv.live_box.isHidden()
    assert ui.adv.spec().live_from_start is False
