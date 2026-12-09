"""Simple and Advanced download options (sweep_01.md M3.3; fixes F02, F13, F15).

* ``SimplePage``: one click per common choice (Best, 1080p, 720p, 480p,
  Audio · MP3, Audio · M4A). Presets that would repeat "Best" for this video
  are left out (core.choices.available_presets).
* ``AdvancedPage``: every option the video really has. A control that doesn't
  apply is **hidden**, not greyed out: no audio-format box for a video
  download (F13), no fps box when there's one frame rate, no audio-track box
  for a single track, no HDR box without HDR.
* ``OptionsFooter``: the plan line ("1080p · H.264 · MP4 · no re-encode ·
  about 85 MB" plus clip/subtitle lines), anything that won't work, and the
  Download button.
* ``OptionsPanel`` ties them to one fetched video. Specs are built from that
  video, never from the URL box (F02), and ``clear()`` drops them when the
  link changes.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import QEvent, QObject, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QStackedLayout,
    QVBoxLayout,
    QWidget,
)

from getthatvid.core.choices import (
    PRESET_HINT,
    PRESET_LABEL,
    Plan,
    Preset,
    available_presets,
    plan,
    preset_spec,
    storyboard_frame,
)
from getthatvid.core.diskspace import SpaceCheck, check_space
from getthatvid.core.filenames import validate_template
from getthatvid.core.jobspec import (
    AudioOutput,
    ClipRange,
    CodecChoice,
    Container,
    DownloadMode,
    JobSpec,
    SubtitleFormat,
)
from getthatvid.core.models import LiveStatus, VideoInfo
from getthatvid.core.options import SubtitleKind, VideoCodec, VideoOptions
from getthatvid.core.times import TimeError, format_time, parse_clip, parse_time
from getthatvid.ui.preview_card import ThumbnailLoader

log = logging.getLogger(__name__)

REFRESH_MS = 60  # debounce for the plan line (format choice takes ~40 ms)
SEEK_W = 192  # clip seek preview size (16:9)


def _empty(title: str, hint: str) -> QWidget:
    from getthatvid.ui.main_window import empty_state  # avoid an import cycle

    return empty_state(title, hint, "optionsEmpty")


def _muted(text: str) -> QLabel:
    label = QLabel(text)
    label.setProperty("muted", "true")
    label.setWordWrap(True)
    return label


def _section(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("optionsSection")
    return label


def _combo(name: str, items: list[tuple[str, Any]], tip: str = "") -> QComboBox:
    box = QComboBox()
    box.setObjectName(name)
    box.setAccessibleName(name)
    for text, data in items:
        box.addItem(text, data)
    if tip:
        box.setToolTip(tip)
    return box


LABEL_W = 88  # one label column width, so every section lines up


def _add_row(form: QFormLayout, text: str, field: QWidget) -> None:
    label = QLabel(text)
    label.setFixedWidth(LABEL_W)
    label.setBuddy(field)
    form.addRow(label, field)


def _select(box: QComboBox, data: Any) -> None:
    idx = box.findData(data)
    box.setCurrentIndex(idx if idx >= 0 else 0)


class _VideoPage(QWidget):
    """A page that shows an empty state until it has a video."""

    changed = Signal()

    def __init__(self, empty_title: str, empty_hint: str) -> None:
        super().__init__()
        self._stack = QStackedLayout(self)
        self._stack.addWidget(_empty(empty_title, empty_hint))
        self.info: VideoInfo | None = None
        self.options: VideoOptions | None = None

    @property
    def has_video(self) -> bool:
        return self.info is not None

    def _show_content(self, content: QWidget) -> None:
        while self._stack.count() > 1:
            old = self._stack.widget(1)
            self._stack.removeWidget(old)
            old.deleteLater()
        self._stack.addWidget(content)
        self._stack.setCurrentIndex(1)

    def clear(self) -> None:
        self.info = self.options = None
        self._stack.setCurrentIndex(0)


# --------------------------------------------------------------------------------------
#  Simple
# --------------------------------------------------------------------------------------


class SimplePage(_VideoPage):
    def __init__(self) -> None:
        super().__init__(
            "Choose what to download",
            "Presets like Best, 1080p or MP3 appear here once a video is loaded.",
        )
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons: dict[Preset, QPushButton] = {}
        self.group.idToggled.connect(self._toggled)

    def _toggled(self, _id: int, on: bool) -> None:
        if on:
            self.changed.emit()

    def set_video(self, info: VideoInfo, options: VideoOptions) -> None:
        self.info, self.options = info, options
        for b in self.group.buttons():
            self.group.removeButton(b)
        self.buttons = {}
        content = QWidget()
        lay = QVBoxLayout(content)
        lay.setContentsMargins(0, 6, 0, 0)
        lay.setSpacing(6)
        presets = available_presets(options)
        for i, preset in enumerate(presets):
            b = QPushButton(PRESET_LABEL[preset])
            b.setCheckable(True)
            b.setProperty("role", "choice")
            b.setToolTip(PRESET_HINT[preset])
            b.setAccessibleDescription(PRESET_HINT[preset])
            b.setObjectName(f"preset_{preset.value}")
            self.group.addButton(b, i)
            self.buttons[preset] = b
            if preset is Preset.MP3 and i > 0:
                lay.addSpacing(6)  # video presets, then audio presets
            lay.addWidget(b)
        lay.addStretch(1)
        if presets:
            self.buttons[presets[0]].setChecked(True)
        else:
            lay.insertWidget(0, _muted("This video has nothing that can be downloaded."))
        # In a scroll area, so a short window squeezes the presets rather than
        # clipping the plan line and Download button below them.
        scroll = QScrollArea()
        scroll.setObjectName("simpleScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content.setObjectName("simpleBody")
        scroll.setWidget(content)
        self._show_content(scroll)

    @property
    def preset(self) -> Preset | None:
        for preset, b in self.buttons.items():
            if b.isChecked():
                return preset
        return None

    def select(self, preset: Preset) -> None:
        self.buttons[preset].setChecked(True)

    def spec(self) -> JobSpec | None:
        if self.info is None or self.preset is None:
            return None
        return preset_spec(self.preset, self.info)


# --------------------------------------------------------------------------------------
#  Advanced
# --------------------------------------------------------------------------------------

_MODES = [
    ("Video and audio", DownloadMode.VIDEO),
    ("Video only (no sound)", DownloadMode.VIDEO_ONLY),
    ("Audio only", DownloadMode.AUDIO_ONLY),
]
_CODECS = [
    (CodecChoice.AUTO, None, "Auto (plays everywhere)"),
    (CodecChoice.H264, VideoCodec.H264, "H.264"),
    (CodecChoice.HEVC, VideoCodec.HEVC, "HEVC (H.265)"),
    (CodecChoice.VP9, VideoCodec.VP9, "VP9"),
    (CodecChoice.AV1, VideoCodec.AV1, "AV1"),
]
_CONTAINERS = [
    ("Auto (MP4)", Container.AUTO),
    ("MP4", Container.MP4),
    ("MKV", Container.MKV),
    ("WebM", Container.WEBM),
]
_AUDIO_OUTPUTS = [
    ("Original (no re-encode)", AudioOutput.ORIGINAL),
    ("M4A (AAC)", AudioOutput.M4A),
    ("MP3", AudioOutput.MP3),
    ("Opus", AudioOutput.OPUS),
    ("WAV (uncompressed)", AudioOutput.WAV),
    ("FLAC (lossless)", AudioOutput.FLAC),
]


class SeekPreview(QLabel):
    """The storyboard frame at a time in the clip, or the thumbnail if YouTube
    has no storyboard for this video."""

    def __init__(self, loader: ThumbnailLoader) -> None:
        super().__init__()
        self.setObjectName("seekPreview")
        self.setFixedSize(SEEK_W, SEEK_W * 9 // 16)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setScaledContents(False)
        self._loader = loader
        self._token = 0
        self._crop: QRect | None = None
        self.info: VideoInfo | None = None
        loader.loaded.connect(self._loaded)
        self.shown_seconds: float | None = None

    def show_time(self, seconds: float) -> None:
        if self.info is None:
            return
        self._token += 1
        self.shown_seconds = seconds
        frame = storyboard_frame(self.info, seconds)
        if frame is not None:
            self._crop = QRect(frame.x, frame.y, frame.width, frame.height)
            self._loader.load([frame.url], self._token)
        elif self.info.thumbnail:
            self._crop = None
            self._loader.load([self.info.thumbnail], self._token)

    def _loaded(self, token: int, image: QImage) -> None:
        if token != self._token:
            return  # an older request, or the preview card's own thumbnail
        if self._crop is not None:
            image = image.copy(self._crop.intersected(image.rect()))
        dpr = self.devicePixelRatioF()
        size = QSize(round(self.width() * dpr), round(self.height() * dpr))
        scaled = image.scaled(
            size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
        pixmap = QPixmap.fromImage(scaled)
        pixmap.setDevicePixelRatio(dpr)
        self.setPixmap(pixmap)


class AdvancedPage(_VideoPage):
    def __init__(self, loader: ThumbnailLoader | None = None) -> None:
        super().__init__(
            "Every option",
            "Resolution, codec, audio track, subtitles and clip range appear here.",
        )
        self._loader = loader or ThumbnailLoader(self)
        self._loading = False  # True while controls are being filled in
        self.clip_error: str | None = None
        self.name_error: str | None = None

    # --- building -----------------------------------------------------------------------

    def set_video(self, info: VideoInfo, options: VideoOptions) -> None:
        self.info, self.options = info, options
        self._loading = True
        scroll = QScrollArea()
        scroll.setObjectName("advancedScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        body.setObjectName("advancedBody")
        self._lay = QVBoxLayout(body)
        self._lay.setContentsMargins(0, 6, 8, 6)
        self._lay.setSpacing(6)
        self._build_type()
        self._build_video(options)
        self._build_audio(options)
        self._build_subtitles(options)
        self._build_clip(info)
        self._build_live(info)
        self._build_extras(info)
        self._build_name()
        self._lay.addStretch(1)
        scroll.setWidget(body)
        self._show_content(scroll)
        self._loading = False
        self._update_visibility()

    def _form(self) -> QFormLayout:
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(6)
        return form

    def _group(self, title: str) -> tuple[QWidget, QFormLayout]:
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 4, 0, 4)
        lay.addWidget(_section(title))
        form = self._form()
        lay.addLayout(form)
        self._lay.addWidget(box)
        return box, form

    def _emit(self, *_: Any) -> None:
        if not self._loading:
            self._update_visibility()
            self.changed.emit()

    def _build_type(self) -> None:
        _, form = self._group("Download")
        self.mode_combo = _combo("Download type", _MODES)
        self.mode_combo.currentIndexChanged.connect(self._emit)
        _add_row(form, "Type", self.mode_combo)

    def _build_video(self, options: VideoOptions) -> None:
        self.video_box, form = self._group("Video")
        self.res_combo = _combo(
            "Resolution",
            [("Best available", None), *((f"{r}p", r) for r in options.resolutions)],
            "The largest size to download. A smaller one is used if the video doesn't have it.",
        )
        self.fps_combo = _combo(
            "Frame rate",
            [("Best available", None), *((f"{f} fps", f) for f in options.fps_values)],
        )
        native = set(options.video_codecs)
        codec_items = []
        for choice, codec, label in _CODECS:
            if codec is not None and codec not in native:
                label += " (converted, slow)"
            codec_items.append((label, choice))
        self.codec_combo = _combo(
            "Video codec",
            codec_items,
            "Auto keeps what YouTube sends and makes sure it plays everywhere. "
            "Picking a codec this video doesn't have means converting it, which is slow.",
        )
        self.container_combo = _combo("Container", _CONTAINERS)
        self.hdr_check = QCheckBox("Keep HDR")
        self.hdr_check.setObjectName("Keep HDR")
        self.hdr_check.setToolTip(
            "HDR looks best on HDR screens but washed out on most others. "
            "Leave off for a file that plays everywhere."
        )
        for w in (self.res_combo, self.fps_combo, self.codec_combo, self.container_combo):
            w.currentIndexChanged.connect(self._emit)
        self.hdr_check.toggled.connect(self._emit)
        _add_row(form, "Resolution", self.res_combo)
        _add_row(form, "Frame rate", self.fps_combo)
        _add_row(form, "Codec", self.codec_combo)
        _add_row(form, "Container", self.container_combo)
        _add_row(form, "", self.hdr_check)
        self._video_form = form

    def _build_audio(self, options: VideoOptions) -> None:
        self.audio_box, form = self._group("Audio")
        self.audio_format_combo = _combo(
            "Audio format",
            _AUDIO_OUTPUTS,
            "Original keeps YouTube's file exactly. MP3 plays anywhere.",
        )
        self.abr_combo = _combo(
            "Audio quality",
            [("Best available", None), *((f"{b} kbps", b) for b in options.audio_bitrates)],
        )
        self.track_combo = _combo(
            "Audio language",
            [(t.label, t.key) for t in options.audio_tracks],
            "This video has its sound in more than one language.",
        )
        if options.default_audio_track is not None:
            _select(self.track_combo, options.default_audio_track.key)
        for w in (self.audio_format_combo, self.abr_combo, self.track_combo):
            w.currentIndexChanged.connect(self._emit)
        _add_row(form, "Format", self.audio_format_combo)
        _add_row(form, "Quality", self.abr_combo)
        _add_row(form, "Language", self.track_combo)
        self._audio_form = form

    def _build_subtitles(self, options: VideoOptions) -> None:
        self.subs_box = QWidget()
        lay = QVBoxLayout(self.subs_box)
        lay.setContentsMargins(0, 4, 0, 4)
        lay.addWidget(_section("Subtitles"))
        self.sub_search = QLineEdit()
        self.sub_search.setObjectName("subtitleSearch")
        self.sub_search.setPlaceholderText("Search languages, e.g. English or es")
        self.sub_search.setClearButtonEnabled(True)
        self.sub_search.textChanged.connect(self._filter_subtitles)
        self.sub_list = QListWidget()
        self.sub_list.setObjectName("subtitleList")
        self.sub_list.setAccessibleName("Subtitle languages")
        self.sub_list.setMinimumHeight(110)
        self.sub_list.setMaximumHeight(160)
        manual = options.subtitles_of(SubtitleKind.MANUAL)
        for track in options.subtitles:
            item = QListWidgetItem(track.label)
            item.setData(Qt.ItemDataRole.UserRole, track.key)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            self.sub_list.addItem(item)  # (an item can only be hidden once it's in the list)
            # Machine translations run into the hundreds: shown only when searching.
            item.setHidden(track.kind is SubtitleKind.TRANSLATED)
        self.sub_list.itemChanged.connect(self._emit)
        self.sub_count = _muted("")
        translated = len(options.subtitles_of(SubtitleKind.TRANSLATED))
        hint = "" if manual else "This video has no uploaded subtitles, only YouTube's captions."
        if translated:
            more = f"{translated} more languages are machine translations: search to find them."
            hint = f"{hint} {more}".strip()
        self.sub_hint = _muted(hint)
        self.sub_hint.setVisible(bool(hint))
        row = QHBoxLayout()
        self.sub_embed = QRadioButton("In the video file")
        self.sub_embed.setObjectName("embedSubtitles")
        self.sub_separate = QRadioButton("Separate file")
        self.sub_separate.setObjectName("separateSubtitles")
        self.sub_embed.setChecked(True)
        self.sub_format_combo = _combo(
            "Subtitle format",
            [("SRT", SubtitleFormat.SRT), ("VTT", SubtitleFormat.VTT)],
            "SRT works in almost every player. VTT keeps YouTube's positioning.",
        )
        self.sub_embed.toggled.connect(self._emit)
        self.sub_format_combo.currentIndexChanged.connect(self._emit)
        row.addWidget(self.sub_embed)
        row.addWidget(self.sub_separate)
        row.addWidget(self.sub_format_combo)
        row.addStretch(1)
        for w in (self.sub_search, self.sub_list, self.sub_hint, self.sub_count):
            lay.addWidget(w)
        lay.addLayout(row)
        self._lay.addWidget(self.subs_box)
        self.subs_box.setVisible(bool(options.subtitles))

    def _build_clip(self, info: VideoInfo) -> None:
        self.clip_box = QWidget()
        lay = QVBoxLayout(self.clip_box)
        lay.setContentsMargins(0, 4, 0, 4)
        lay.addWidget(_section("Clip"))
        self.clip_check = QCheckBox("Download only part of the video")
        self.clip_check.setObjectName("clipEnabled")
        self.clip_check.toggled.connect(self._emit)
        lay.addWidget(self.clip_check)
        self.clip_fields = QWidget()
        row = QHBoxLayout(self.clip_fields)
        row.setContentsMargins(0, 0, 0, 0)
        fields = QFormLayout()
        self.clip_start = QLineEdit()
        self.clip_start.setObjectName("clipStart")
        self.clip_start.setPlaceholderText("0:00")
        self.clip_end = QLineEdit()
        self.clip_end.setObjectName("clipEnd")
        self.clip_end.setPlaceholderText(format_time(info.duration or 0))
        tip = "A time like 1:23, 1:02:03 or 90 (seconds)."
        for edit in (self.clip_start, self.clip_end):
            edit.setToolTip(tip)
            edit.textChanged.connect(self._emit)
            edit.textEdited.connect(lambda _t, e=edit: self._seek_to(e))
        self.clip_start.installEventFilter(self)
        self.clip_end.installEventFilter(self)
        _add_row(fields, "From", self.clip_start)
        _add_row(fields, "To", self.clip_end)
        self.clip_error_label = QLabel()
        self.clip_error_label.setProperty("role", "error")
        self.clip_error_label.setWordWrap(True)
        fields.addRow(self.clip_error_label)
        row.addLayout(fields, 1)
        self.seek = SeekPreview(self._loader)
        self.seek.info = info
        self.seek.setToolTip("The frame at the time you're typing")
        row.addWidget(self.seek, 0, Qt.AlignmentFlag.AlignTop)
        lay.addWidget(self.clip_fields)
        self._lay.addWidget(self.clip_box)
        live = info.live_status in (LiveStatus.IS_LIVE, LiveStatus.IS_UPCOMING)
        self.clip_box.setVisible(bool(info.duration) and not live)

    def _build_live(self, info: VideoInfo) -> None:
        """Record from now or from the start, for live and upcoming streams (M4.4)."""
        self.live_box, form = self._group("Live stream")
        self.live_combo = QComboBox()
        self.live_combo.setObjectName("liveFrom")
        self.live_combo.addItem("From now", False)
        self.live_combo.addItem("From the start", True)
        self.live_combo.setToolTip(
            "From the start also gets what was streamed before you pressed Download, "
            "when YouTube still has it. Either way, recording goes on until you press "
            "Stop in the queue or the stream ends."
        )
        self.live_combo.currentIndexChanged.connect(self._emit)
        form.addRow("Record", self.live_combo)
        upcoming = info.live_status is LiveStatus.IS_UPCOMING
        if upcoming:
            self.live_combo.setCurrentIndex(1)
            note = _muted(
                "It hasn't started yet. The download waits in the queue and starts "
                "recording when the stream begins."
            )
            note.setWordWrap(True)
            form.addRow(note)
        self.live_box.setVisible(upcoming or info.live_status is LiveStatus.IS_LIVE)

    def _build_extras(self, info: VideoInfo) -> None:
        self.extras_box = QWidget()
        lay = QVBoxLayout(self.extras_box)
        lay.setContentsMargins(0, 4, 0, 4)
        lay.addWidget(_section("Extras"))
        self.thumb_check = QCheckBox("Thumbnail as cover art")
        self.meta_check = QCheckBox("Title, channel and date in the file")
        self.chapters_check = QCheckBox("Chapters")
        for name, box in (
            ("embedThumbnail", self.thumb_check),
            ("embedMetadata", self.meta_check),
            ("embedChapters", self.chapters_check),
        ):
            box.setObjectName(name)
            box.setChecked(True)
            box.toggled.connect(self._emit)
            lay.addWidget(box)
        self.chapters_check.setVisible(bool(info.raw.get("chapters")))
        self._lay.addWidget(self.extras_box)

    def _build_name(self) -> None:
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 4, 0, 4)
        lay.addWidget(_section("File name"))
        self.name_edit = QLineEdit()
        self.name_edit.setObjectName("filenameOverride")
        self.name_edit.setPlaceholderText("Usual name: %(title)s [%(id)s]")
        self.name_edit.setClearButtonEnabled(True)
        self.name_edit.setToolTip(
            "Leave empty for the usual name. You can type plain text or use fields "
            "like %(title)s, %(channel)s, %(upload_date)s and %(id)s. "
            "The extension is added for you."
        )
        self.name_edit.textChanged.connect(self._emit)
        self.name_error_label = QLabel()
        self.name_error_label.setProperty("role", "error")
        self.name_error_label.setWordWrap(True)
        lay.addWidget(self.name_edit)
        lay.addWidget(self.name_error_label)
        self._lay.addWidget(box)

    # --- behaviour ------------------------------------------------------------------------

    @property
    def mode(self) -> DownloadMode:
        return DownloadMode(self.mode_combo.currentData())

    def _set_row_visible(self, form: QFormLayout, field: QWidget, visible: bool) -> None:
        form.setRowVisible(field, visible)

    def _update_visibility(self) -> None:
        """Hide what doesn't apply (not just grey it out)."""
        if self.options is None:
            return
        o, mode = self.options, self.mode
        audio_only = mode is DownloadMode.AUDIO_ONLY
        self.video_box.setVisible(not audio_only and bool(o.video_formats))
        self._set_row_visible(self._video_form, self.fps_combo, len(o.fps_values) > 1)
        self._set_row_visible(self._video_form, self.hdr_check, o.hdr_available)
        self.audio_box.setVisible(mode is not DownloadMode.VIDEO_ONLY and bool(o.audio_formats))
        # The audio format only matters for audio-only files (F13).
        self._set_row_visible(self._audio_form, self.audio_format_combo, audio_only)
        self._set_row_visible(self._audio_form, self.abr_combo, len(o.audio_bitrates) > 1)
        self._set_row_visible(self._audio_form, self.track_combo, o.has_multiple_audio_tracks)
        # An audio file can't carry subtitles: only "separate file" is possible.
        if audio_only and self.sub_embed.isChecked():
            self.sub_separate.setChecked(True)
        self.sub_embed.setVisible(not audio_only)
        self.sub_separate.setVisible(not audio_only)
        self.sub_format_combo.setVisible(audio_only or self.sub_separate.isChecked())
        picked = len(self.subtitle_keys())
        self.sub_count.setText(f"{picked} selected" if picked else "")
        self.sub_count.setVisible(bool(picked))
        # WebM and WAV files can't hold a cover image (M4.1).
        if audio_only:
            no_cover = AudioOutput(self.audio_format_combo.currentData()) is AudioOutput.WAV
        else:
            no_cover = Container(self.container_combo.currentData()) is Container.WEBM
        self.thumb_check.setVisible(not no_cover)
        self.clip_fields.setVisible(self.clip_check.isChecked())
        self.clip_error_label.setText(self.clip_error or "")
        self.clip_error_label.setVisible(bool(self.clip_error))
        self.name_error_label.setText(self.name_error or "")
        self.name_error_label.setVisible(bool(self.name_error))

    def _filter_subtitles(self, text: str) -> None:
        assert self.options is not None
        query = text.strip()
        matches = {t.key for t in self.options.search_subtitles(query)} if query else None
        for i in range(self.sub_list.count()):
            item = self.sub_list.item(i)
            key = item.data(Qt.ItemDataRole.UserRole)
            track = self.options.subtitle(key)
            if matches is not None:
                hidden = key not in matches
            else:  # no search: everything except machine translations, plus what's picked
                hidden = (
                    track is not None
                    and track.kind is SubtitleKind.TRANSLATED
                    and item.checkState() != Qt.CheckState.Checked
                )
            item.setHidden(hidden)

    def subtitle_keys(self) -> tuple[str, ...]:
        keys = []
        for i in range(self.sub_list.count()):
            item = self.sub_list.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                keys.append(item.data(Qt.ItemDataRole.UserRole))
        return tuple(keys)

    def eventFilter(self, obj: QObject, event: Any) -> bool:

        if event.type() == QEvent.Type.FocusIn and obj in (self.clip_start, self.clip_end):
            self._seek_to(obj)  # type: ignore[arg-type]
        return super().eventFilter(obj, event)

    def _seek_to(self, edit: QLineEdit) -> None:
        text = edit.text().strip()
        if not text:
            seconds = 0.0 if edit is self.clip_start else max(0.0, (self.info.duration or 0) - 1)
        else:
            try:
                seconds = parse_time(text)
            except TimeError:
                return
        self.seek.show_time(seconds)

    def _clip(self) -> ClipRange | None:
        self.clip_error = None
        if not self.clip_check.isChecked() or not self.clip_box.isVisibleTo(self):
            return None
        assert self.info is not None
        start = self.clip_start.text().strip() or "0"
        end = self.clip_end.text().strip() or format_time(self.info.duration or 0)
        try:
            return parse_clip(start, end, self.info.duration)
        except TimeError as exc:
            self.clip_error = str(exc)
            return None

    def _filename(self) -> str | None:
        self.name_error = None
        text = self.name_edit.text().strip()
        if not text:
            return None
        self.name_error = validate_template(text)
        return None if self.name_error else text

    def spec(self) -> JobSpec | None:
        if self.info is None or self.options is None:
            return None
        mode = self.mode
        audio_only = mode is DownloadMode.AUDIO_ONLY
        separate = audio_only or self.sub_separate.isChecked()
        spec = JobSpec.for_video(
            self.info,
            mode=mode,
            max_resolution=self.res_combo.currentData(),
            max_fps=self.fps_combo.currentData() if len(self.options.fps_values) > 1 else None,
            codec=CodecChoice(self.codec_combo.currentData()),
            container=Container(self.container_combo.currentData()),
            prefer_hdr=self.hdr_check.isChecked() and self.options.hdr_available,
            audio_track=(
                self.track_combo.currentData() if self.options.has_multiple_audio_tracks else None
            ),
            max_abr=self.abr_combo.currentData(),
            audio_output=(
                AudioOutput(self.audio_format_combo.currentData())
                if audio_only
                else AudioOutput.ORIGINAL
            ),
            subtitles=self.subtitle_keys(),
            embed_subtitles=not separate,
            subtitle_format=SubtitleFormat(self.sub_format_combo.currentData()),
            clip=self._clip(),
            embed_thumbnail=self.thumb_check.isChecked(),
            embed_metadata=self.meta_check.isChecked(),
            embed_chapters=self.chapters_check.isChecked(),
            filename=self._filename(),
            live_from_start=bool(self.live_combo.currentData()) and self.live_box.isVisibleTo(self),
        )
        self._update_visibility()  # show clip/name errors
        return spec

    @property
    def input_errors(self) -> list[str]:
        return [e for e in (self.clip_error, self.name_error) if e]

    def load(self, spec: JobSpec) -> None:
        """Set the controls from *spec* (e.g. the Simple preset the user had picked)."""
        if self.info is None:
            return
        self._loading = True
        _select(self.mode_combo, spec.mode)
        _select(self.res_combo, spec.max_resolution)
        _select(self.fps_combo, spec.max_fps)
        _select(self.codec_combo, spec.codec)
        _select(self.container_combo, spec.container)
        self.hdr_check.setChecked(spec.prefer_hdr)
        _select(self.audio_format_combo, spec.audio_output)
        _select(self.abr_combo, spec.max_abr)
        if spec.audio_track is not None:
            _select(self.track_combo, spec.audio_track)
        _select(self.live_combo, spec.live_from_start)
        self._loading = False
        self._update_visibility()
        self.changed.emit()


# --------------------------------------------------------------------------------------
#  Footer and panel
# --------------------------------------------------------------------------------------


class OptionsFooter(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("optionsFooter")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        lay.setSpacing(6)
        self.summary = QLabel()
        self.summary.setObjectName("planSummary")
        # No word wrap: the plan is already one short line per fact, and a
        # wrapped label under-reports its height, so the layout would clip it.
        self.summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.summary.setAccessibleName("What will be downloaded")
        self.problems = QLabel()
        self.problems.setProperty("role", "error")
        self.problems.setWordWrap(True)
        # Not enough free space (M4.5): a warning, since the size is an estimate.
        self.space_warning = QLabel()
        self.space_warning.setObjectName("spaceWarning")
        self.space_warning.setProperty("role", "warning")
        self.space_warning.setWordWrap(True)
        row = QHBoxLayout()
        row.addWidget(self.summary, 1)
        self.download_button = QPushButton("Download")
        self.download_button.setObjectName("downloadButton")
        self.download_button.setProperty("role", "primary")
        self.download_button.setDefault(False)
        self.download_button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        row.addWidget(self.download_button, 0, Qt.AlignmentFlag.AlignBottom)
        lay.addWidget(self.problems)
        lay.addWidget(self.space_warning)
        lay.addLayout(row)
        self.show_plan(None)

    def show_plan(
        self,
        current: Plan | None,
        input_errors: list[str] | None = None,
        space_warning: str | None = None,
    ) -> None:
        errors = list(input_errors or [])
        self.space_warning.setText(space_warning or "")
        self.space_warning.setVisible(bool(space_warning))
        if current is None:
            self.setVisible(False)
            return
        self.setVisible(True)
        self.summary.setText(current.text())
        errors += list(current.problems)
        self.problems.setText("\n".join(errors))
        self.problems.setVisible(bool(errors))
        self.download_button.setEnabled(not errors)


class OptionsPanel(QObject):
    """Simple/Advanced pages for one fetched video, the plan line and Download."""

    download_requested = Signal(object)  # JobSpec

    def __init__(
        self,
        mode: Callable[[], int],
        parent: QObject | None = None,
        loader: ThumbnailLoader | None = None,
        *,
        download_dir: Callable[[], Path] | None = None,
        confirm_space: Callable[[str], bool] | None = None,
    ) -> None:
        super().__init__(parent)
        self._mode = mode  # main_window.SIMPLE (0) or ADVANCED (1)
        self.download_dir = download_dir  # None: no space check
        self.confirm_space = confirm_space or self._ask_download_anyway
        self.space: SpaceCheck | None = None
        self.simple = SimplePage()
        self.advanced = AdvancedPage(loader)
        self.footer = OptionsFooter()
        self.info: VideoInfo | None = None
        self.options: VideoOptions | None = None
        self.current_plan: Plan | None = None
        self._advanced_touched = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(REFRESH_MS)
        self._timer.timeout.connect(self.refresh)
        self.simple.changed.connect(self._simple_changed)
        self.advanced.changed.connect(self._advanced_changed)
        self.footer.download_button.clicked.connect(self._download)

    @property
    def has_video(self) -> bool:
        return self.info is not None

    def set_video(self, info: VideoInfo, options: VideoOptions) -> None:
        self.info, self.options = info, options
        self._advanced_touched = False
        self.simple.set_video(info, options)
        self.advanced.set_video(info, options)
        if (s := self.simple.spec()) is not None:
            self.advanced.load(s)
        self._advanced_touched = False
        self.refresh()

    def clear(self) -> None:
        """Forget the video: its options must never apply to another link (F02)."""
        self.info = self.options = None
        self.current_plan = None
        self._timer.stop()
        self.simple.clear()
        self.advanced.clear()
        self.footer.show_plan(None)

    def mode_changed(self, _mode: int) -> None:
        if self.has_video:
            self.refresh()

    def _simple_changed(self) -> None:
        # Until Advanced is edited, it follows the Simple preset, so switching
        # to Advanced starts from what was picked.
        if not self._advanced_touched and (s := self.simple.spec()) is not None:
            self.advanced.load(s)
            self._advanced_touched = False
        self._timer.start()

    def _advanced_changed(self) -> None:
        if self._mode() == 1:
            self._advanced_touched = True
        self._timer.start()

    def spec(self) -> JobSpec | None:
        page = self.advanced if self._mode() == 1 else self.simple
        return page.spec()

    def refresh(self) -> None:
        self._timer.stop()
        if self.info is None or self.options is None:
            self.footer.show_plan(None)
            return
        spec = self.spec()
        if spec is None:
            self.current_plan = None
            self.footer.show_plan(None)
            return
        errors = self.advanced.input_errors if self._mode() == 1 else []
        self.current_plan = plan(spec, self.info, self.options)
        self.space = self._check_space(self.current_plan)
        warning = self.space.message if self.space is not None and not self.space.ok else None
        self.footer.show_plan(self.current_plan, errors, warning)

    def _check_space(self, current: Plan) -> SpaceCheck | None:
        if self.download_dir is None:
            return None
        try:
            return check_space(self.download_dir(), current.size_bytes)
        except Exception:  # a space check must never break the panel
            log.debug("Free space check failed", exc_info=True)
            return None

    def _ask_download_anyway(self, message: str) -> bool:
        answer = QMessageBox.question(
            self.footer,
            "Not enough disk space?",
            f"{message}\n\nThe size is YouTube's estimate. Download anyway?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _download(self) -> None:
        self.refresh()
        spec = self.spec()
        if spec is None or not self.footer.download_button.isEnabled():
            return
        if self.space is not None and not self.space.ok:
            if not self.confirm_space(self.space.message):
                return
            spec = spec.with_changes(skip_space_check=True)
        self.download_requested.emit(spec)


__all__ = ["AdvancedPage", "OptionsFooter", "OptionsPanel", "SeekPreview", "SimplePage"]
