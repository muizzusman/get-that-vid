"""The Settings dialog (sweep_01.md M3.7).

Tabs: General, Downloads, Cookies, Updates, Privacy and Advanced. The dialog
edits a copy: ``settings()`` returns the result, and nothing changes until
the user presses Save. The app then applies it (``apply_to``) and writes the
file.

What takes effect when: theme, download folder, file names, the "file exists"
rule, parallel downloads and the playlist pause apply to the next download at
once, and so do the log detail, cookies (M4.3) and crash reports (M5.2).
The YouTube engine's updates (M7.1) also have "Check now", which works at once;
app updates (M7.2) are only saved so far. The programs folder
needs a restart. Advanced also has "View log" and "Copy diagnostics" (M3.9).
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import fields, replace
from enum import StrEnum
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from getthatvid.config import (
    PARALLEL_RANGE,
    PLAYLIST_DELAY_RANGE,
    CollisionPolicy,
    CookieSource,
    EngineChannel,
    LogLevel,
    Settings,
    Theme,
    UpdateChannel,
    UpdateMode,
)
from getthatvid.core.filenames import (
    PRESET_LABELS,
    PRESET_TEMPLATES,
    FilenameError,
    preview,
    validate_template,
)
from getthatvid.paths import default_download_dir

THEME_LABEL = {Theme.SYSTEM: "Same as Windows", Theme.LIGHT: "Light", Theme.DARK: "Dark"}
COLLISION_LABEL = {
    CollisionPolicy.RENAME: "Keep both (add a number)",
    CollisionPolicy.SKIP: "Skip the download",
    CollisionPolicy.OVERWRITE: "Replace the old file",
}
CHROMIUM_SOURCES = frozenset({CookieSource.CHROME, CookieSource.EDGE, CookieSource.BRAVE})

COOKIE_LABEL = {
    CookieSource.NONE: "Don't use cookies",
    CookieSource.FIREFOX: "Firefox",
    CookieSource.CHROME: "Chrome",
    CookieSource.EDGE: "Edge",
    CookieSource.BRAVE: "Brave",
    CookieSource.FILE: "A cookies.txt file",
}
UPDATE_LABEL = {
    UpdateMode.AUTO: "Download and install them",
    UpdateMode.NOTIFY: "Tell me when there's a new version",
    UpdateMode.OFF: "Don't check",
}
CHANNEL_LABEL = {UpdateChannel.STABLE: "Stable", UpdateChannel.PRERELEASE: "Pre-releases too"}
ENGINE_CHANNEL_LABEL = {
    EngineChannel.STABLE: "Stable",
    EngineChannel.NIGHTLY: "Nightly (newest fixes, less tested)",
}
LOG_LABEL = {
    LogLevel.DEBUG: "Everything (debug)",
    LogLevel.INFO: "Normal",
    LogLevel.WARNING: "Warnings and errors",
    LogLevel.ERROR: "Errors only",
}
CUSTOM = "custom"

PickFolder = Callable[[QWidget, str, str], str]  # (parent, caption, start) -> "" if cancelled
PickFile = Callable[[QWidget, str, str], str]


def _pick_folder(parent: QWidget, caption: str, start: str) -> str:
    return QFileDialog.getExistingDirectory(parent, caption, start)


def _pick_file(parent: QWidget, caption: str, start: str) -> str:
    path, _ = QFileDialog.getOpenFileName(
        parent, caption, start, "Cookie files (*.txt);;All files (*)"
    )
    return path


def apply_to(target: Settings, new: Settings) -> None:
    """Copy *new* into *target* in place, so everything holding *target* (the
    scheduler's ``settings=lambda: ...``) sees the change."""
    for f in fields(Settings):
        setattr(target, f.name, getattr(new, f.name))


def combo(labels: dict, current: object) -> QComboBox:
    box = QComboBox()
    for value, text in labels.items():
        box.addItem(text, value)
    box.setCurrentIndex(max(0, box.findData(current)))
    return box


def chosen[E: StrEnum](box: QComboBox, enum: type[E]) -> E:
    """The combo's value as *enum* (Qt hands StrEnum data back as plain str)."""
    return enum(box.currentData())


def hint(text: str, min_width: int = 0) -> QLabel:
    label = QLabel(text)
    label.setProperty("muted", "true")
    label.setWordWrap(True)
    if min_width:  # a wrapped label in a form otherwise wraps at about half the width
        label.setMinimumWidth(min_width)
    return label


FORM_HINT_WIDTH = 420


def _page() -> tuple[QWidget, QFormLayout]:
    page = QWidget()
    form = QFormLayout(page)
    form.setContentsMargins(16, 16, 16, 16)
    form.setHorizontalSpacing(16)
    form.setVerticalSpacing(10)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
    form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    return page, form


class FolderField(QWidget):
    """A folder path with Browse…; empty text shows *placeholder*."""

    changed = Signal()

    def __init__(
        self, text: str, placeholder: str, pick: PickFolder, caption: str, reset_label: str = ""
    ) -> None:
        super().__init__()
        self._pick, self._caption = pick, caption
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.edit = QLineEdit(text)
        self.edit.setPlaceholderText(placeholder)
        self.edit.setClearButtonEnabled(True)
        self.edit.textChanged.connect(self.changed)
        self.browse = QPushButton("Browse…")
        self.browse.clicked.connect(self._browse)
        row.addWidget(self.edit, 1)
        row.addWidget(self.browse)
        if reset_label:
            self.reset = QPushButton(reset_label)
            self.reset.clicked.connect(self.edit.clear)
            row.addWidget(self.reset)

    def _browse(self) -> None:
        start = self.edit.text() or self.edit.placeholderText()
        chosen = self._pick(self, self._caption, start)
        if chosen:
            self.edit.setText(str(Path(chosen)))

    def text(self) -> str:
        return self.edit.text().strip()


def _check_cookies(source: CookieSource, file: str) -> Any:
    from getthatvid.core.cookies import check_cookies

    return check_cookies(source, file)


class SettingsDialog(QDialog):
    _cookies_checked = Signal(int, object)  # token, CookieCheck (from a worker thread)

    def __init__(
        self,
        settings: Settings,
        parent: QWidget | None = None,
        *,
        pick_folder: PickFolder = _pick_folder,
        pick_file: PickFile = _pick_file,
        start_tab: str | None = None,
        show_log: Callable[[QWidget], Any] | None = None,
        copy_diagnostics: Callable[[], Any] | None = None,
        check_cookies: Callable[[CookieSource, str], Any] = _check_cookies,
        engine: Any = None,  # EngineUpdates (M7.1)
    ) -> None:
        super().__init__(parent)
        self._engine = engine
        self._check_cookies_fn = check_cookies
        self._check_token = 0
        self._cookies_checked.connect(self._show_cookie_check)
        self._show_log, self._copy_diagnostics = show_log, copy_diagnostics
        self.setWindowTitle("Settings")
        self.setObjectName("settingsDialog")
        self.setMinimumWidth(620)
        self._original = settings
        self._pick_folder, self._pick_file = pick_folder, pick_file
        lay = QVBoxLayout(self)
        self.tabs = QTabWidget()
        lay.addWidget(self.tabs, 1)
        self.tabs.addTab(self._general(settings), "General")
        self.tabs.addTab(self._downloads(settings), "Downloads")
        self.tabs.addTab(self._cookies(settings), "Cookies")
        self.tabs.addTab(self._updates(settings), "Updates")
        self.tabs.addTab(self._privacy(settings), "Privacy")
        self.tabs.addTab(self._advanced(settings), "Advanced")
        if start_tab is not None:
            for i in range(self.tabs.count()):
                if self.tabs.tabText(i) == start_tab:
                    self.tabs.setCurrentIndex(i)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
            | QDialogButtonBox.StandardButton.RestoreDefaults
        )
        self.save_button = self.buttons.button(QDialogButtonBox.StandardButton.Save)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.buttons.button(QDialogButtonBox.StandardButton.RestoreDefaults).clicked.connect(
            self.restore_defaults
        )
        lay.addWidget(self.buttons)
        self._validate()

    # --- tabs ----------------------------------------------------------------------------

    def _general(self, s: Settings) -> QWidget:
        page, form = _page()
        self.theme_combo = combo(THEME_LABEL, s.theme)
        form.addRow("Look", self.theme_combo)
        self.clipboard_check = QCheckBox("Offer to add YouTube links I copy")
        self.clipboard_check.setChecked(s.clipboard_watch)
        self.tray_check = QCheckBox("Keep running in the tray when I close the window")
        self.tray_check.setChecked(s.close_to_tray)
        self.notify_check = QCheckBox("Show a notification when a download finishes or fails")
        self.notify_check.setChecked(s.notifications)
        for box in (self.clipboard_check, self.tray_check, self.notify_check):
            form.addRow("", box)
        return page

    def _downloads(self, s: Settings) -> QWidget:
        page, form = _page()
        self.folder_field = FolderField(
            s.download_folder,
            str(default_download_dir()),
            self._pick_folder,
            "Save downloads to",
            reset_label="Use Downloads",
        )
        form.addRow("Save to", self.folder_field)

        self.name_combo = QComboBox()
        for preset, label in PRESET_LABELS.items():
            self.name_combo.addItem(label, PRESET_TEMPLATES[preset])
        self.name_combo.addItem("Custom…", CUSTOM)
        self.template_edit = QLineEdit(s.filename_template)
        self.template_edit.setObjectName("templateEdit")
        self.template_edit.setToolTip(
            "A yt-dlp output template without the extension, e.g. %(title)s [%(id)s]. "
            "Use / to make folders."
        )
        self.name_preview = QLabel()
        self.name_preview.setObjectName("namePreview")
        self.name_preview.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.name_error = QLabel()
        self.name_error.setProperty("role", "error")
        self.name_error.setWordWrap(True)
        form.addRow("File names", self.name_combo)
        form.addRow("", self.template_edit)
        form.addRow("Example", self.name_preview)
        form.addRow("", self.name_error)
        self._sync_name_combo()
        self.name_combo.activated.connect(self._name_chosen)
        self.template_edit.textChanged.connect(self._template_changed)

        self.collision_combo = combo(COLLISION_LABEL, s.collision_policy)
        form.addRow("If the file exists", self.collision_combo)

        self.parallel_spin = QSpinBox()
        self.parallel_spin.setRange(*PARALLEL_RANGE)
        self.parallel_spin.setValue(s.parallel_downloads)
        self.parallel_spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self.parallel_spin.setMaximumWidth(80)
        form.addRow("Downloads at once", self.parallel_spin)

        self.delay_check = QCheckBox("Pause between videos from a playlist or channel")
        self.delay_check.setChecked(s.playlist_delay_enabled)
        self.delay_min = self._seconds(s.playlist_delay_min_s)
        self.delay_max = self._seconds(s.playlist_delay_max_s)
        delay_row = QWidget()
        dl = QHBoxLayout(delay_row)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.addWidget(QLabel("A random"))
        dl.addWidget(self.delay_min)
        dl.addWidget(QLabel("to"))
        dl.addWidget(self.delay_max)
        dl.addWidget(QLabel("seconds"))
        dl.addStretch(1)
        self.delay_row = delay_row
        form.addRow("Playlists", self.delay_check)
        form.addRow("", delay_row)
        form.addRow("", hint("A short pause makes long playlists less likely to be slowed down "
                             "by YouTube.", FORM_HINT_WIDTH))  # fmt: skip
        self.delay_check.toggled.connect(delay_row.setEnabled)
        self.delay_check.toggled.connect(self._validate)
        delay_row.setEnabled(s.playlist_delay_enabled)
        self.delay_min.valueChanged.connect(self._validate)
        self.delay_max.valueChanged.connect(self._validate)
        return page

    @staticmethod
    def _seconds(value: float) -> QDoubleSpinBox:
        spin = QDoubleSpinBox()
        spin.setRange(*PLAYLIST_DELAY_RANGE)
        spin.setDecimals(1)
        spin.setSingleStep(0.5)
        spin.setValue(value)
        spin.setButtonSymbols(QDoubleSpinBox.ButtonSymbols.NoButtons)
        spin.setMaximumWidth(70)
        return spin

    def _cookies(self, s: Settings) -> QWidget:
        page, form = _page()
        form.addRow(hint(
            "Some videos are only available when you're signed in: age-restricted, "
            "members-only, or when YouTube asks to confirm you're not a bot. The app can "
            "use the YouTube cookies of a browser you're signed in with. They're read "
            "from that browser and only sent to YouTube."
        ))  # fmt: skip
        self.cookies_combo = combo(COOKIE_LABEL, s.cookies_source)
        form.addRow("Use cookies from", self.cookies_combo)
        self.cookies_file = FolderField(
            s.cookies_file, "cookies.txt", self._pick_file, "Choose a cookies.txt file"
        )
        form.addRow("File", self.cookies_file)
        self.cookies_check_button = QPushButton("Check")
        self.cookies_check_button.setObjectName("checkCookies")
        self.cookies_check_button.setToolTip(
            "Read the cookies now, the way a download would, and say whether you're signed in"
        )
        self.cookies_check_button.clicked.connect(self.check_cookies)
        row = QHBoxLayout()
        row.addWidget(self.cookies_check_button)
        row.addStretch(1)
        form.addRow("", row)
        self.cookies_result = hint("", 360)
        self.cookies_result.setObjectName("cookiesResult")
        form.addRow(self.cookies_result)
        self.cookies_note = hint(
            "Chrome, Edge and Brave lock their cookies while they're open, and newer versions "
            "don't let other apps read them at all. Firefox, or a cookies.txt file exported "
            "with a browser extension, works most reliably.",
            360,
        )
        form.addRow(self.cookies_note)
        self.cookies_combo.currentIndexChanged.connect(self._cookies_changed)
        self.cookies_file.changed.connect(self._cookies_changed)
        self._cookies_changed()
        return page

    def _updates(self, s: Settings) -> QWidget:
        page, form = _page()
        self.ytdlp_update_check = QCheckBox("Keep the YouTube engine (yt-dlp) up to date")
        self.ytdlp_update_check.setChecked(s.ytdlp_auto_update)
        form.addRow("", self.ytdlp_update_check)
        form.addRow("", hint("YouTube changes often; an old engine is the most common reason "
                             "downloads stop working.", FORM_HINT_WIDTH))  # fmt: skip
        self.engine_channel_combo = combo(ENGINE_CHANNEL_LABEL, s.ytdlp_channel)
        form.addRow("Engine versions", self.engine_channel_combo)
        if self._engine is not None:
            self._add_engine_buttons(form)
        self.app_update_combo = combo(UPDATE_LABEL, s.app_update_mode)
        form.addRow("App updates", self.app_update_combo)
        self.channel_combo = combo(CHANNEL_LABEL, s.update_channel)
        form.addRow("App versions", self.channel_combo)
        self.app_update_combo.currentIndexChanged.connect(
            lambda: self.channel_combo.setEnabled(
                chosen(self.app_update_combo, UpdateMode) is not UpdateMode.OFF
            )
        )
        self.channel_combo.setEnabled(s.app_update_mode is not UpdateMode.OFF)
        return page

    def _add_engine_buttons(self, form: QFormLayout) -> None:
        engine = self._engine
        self.engine_check_button = QPushButton("Check now")
        self.engine_check_button.setObjectName("checkEngine")
        self.engine_check_button.clicked.connect(
            lambda: engine.check_now(chosen(self.engine_channel_combo, EngineChannel))
        )
        self.engine_back_button = QPushButton()
        self.engine_back_button.setToolTip(
            "If downloads stopped working after an update. The newer version isn't installed "
            "again until there's another one, or you press Check now."
        )
        self.engine_back_button.clicked.connect(engine.go_back)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self.engine_check_button)
        row.addWidget(self.engine_back_button)
        row.addStretch(1)
        form.addRow("", row)
        self.engine_status = hint("", FORM_HINT_WIDTH)
        self.engine_status.setObjectName("engineStatus")
        form.addRow("", self.engine_status)
        engine.changed.connect(self._show_engine)
        self._show_engine()

    def _show_engine(self) -> None:
        engine = self._engine
        previous = engine.previous
        self.engine_check_button.setEnabled(not engine.busy)
        self.engine_back_button.setEnabled(not engine.busy)
        self.engine_back_button.setVisible(previous is not None)
        self.engine_back_button.setText(f"Go back to {previous}")
        self.engine_status.setText(engine.status or f"Version {engine.version}")

    def _privacy(self, s: Settings) -> QWidget:
        page, form = _page()
        self.crash_check = QCheckBox("Send crash reports")
        self.crash_check.setChecked(bool(s.crash_reports))
        form.addRow("", self.crash_check)
        form.addRow("", hint(CRASH_REPORT_TEXT, FORM_HINT_WIDTH))
        return page

    def _advanced(self, s: Settings) -> QWidget:
        page, form = _page()
        self.binaries_field = FolderField(
            s.binaries_dir,
            "The programs that come with the app",
            self._pick_folder,
            "Folder with ffmpeg, ffprobe and Deno",
        )
        form.addRow("Programs folder", self.binaries_field)
        form.addRow("", hint("A folder with your own ffmpeg.exe, ffprobe.exe and deno.exe, used "
                             "instead of the ones that come with the app. Takes effect after a "
                             "restart.", FORM_HINT_WIDTH))  # fmt: skip
        self.log_combo = combo(LOG_LABEL, s.log_level)
        form.addRow("Log detail", self.log_combo)
        self.view_log_button = self.diagnostics_button = None
        if self._show_log is not None or self._copy_diagnostics is not None:
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8)
            if self._show_log is not None:
                show_log = self._show_log
                self.view_log_button = QPushButton("View log")
                self.view_log_button.setToolTip("What the app has been doing (Ctrl+Shift+L)")
                self.view_log_button.clicked.connect(lambda: show_log(self))
                row.addWidget(self.view_log_button)
            if self._copy_diagnostics is not None:
                copy = self._copy_diagnostics
                self.diagnostics_button = QPushButton("Copy diagnostics")
                self.diagnostics_button.clicked.connect(
                    lambda: (copy(), self.diagnostics_button.setText("Diagnostics copied"))
                )
                row.addWidget(self.diagnostics_button)
            row.addStretch(1)
            form.addRow("Troubleshooting", row)
            form.addRow("", hint("For a bug report, copy the diagnostics and paste them in: "
                                 "versions, settings and the latest log lines, with your user "
                                 "name and folders hidden.", FORM_HINT_WIDTH))  # fmt: skip
        return page

    # --- file names ------------------------------------------------------------------------

    def _sync_name_combo(self) -> None:
        i = self.name_combo.findData(self.template_edit.text())
        self.name_combo.setCurrentIndex(i if i >= 0 else self.name_combo.count() - 1)
        custom = self.name_combo.currentData() == CUSTOM
        self.template_edit.setVisible(custom)

    def _name_chosen(self, index: int) -> None:
        data = self.name_combo.itemData(index)
        if data == CUSTOM:
            self.template_edit.setVisible(True)
            self.template_edit.setFocus()
        else:
            self.template_edit.setText(data)
            self.template_edit.setVisible(False)

    def _template_changed(self) -> None:
        if self.name_combo.currentData() != CUSTOM:
            self._sync_name_combo()
        self._validate()

    # --- cookies --------------------------------------------------------------------------

    def _cookies_changed(self, *_: Any) -> None:
        source = chosen(self.cookies_combo, CookieSource)
        is_file = source is CookieSource.FILE
        form = self.cookies_file.parentWidget().layout()
        assert isinstance(form, QFormLayout)
        form.setRowVisible(self.cookies_file, is_file)
        self.cookies_check_button.setEnabled(
            source is not CookieSource.NONE and (not is_file or bool(self.cookies_file.text()))
        )
        self.cookies_note.setVisible(source in CHROMIUM_SOURCES)
        self._check_token += 1  # a check still running is about the old choice
        self.cookies_result.setText("")
        self.cookies_result.setVisible(False)
        self._validate()

    def check_cookies(self) -> None:
        """Read the chosen cookies on a background thread (Chrome's database can be slow)."""
        self._check_token += 1
        token = self._check_token
        source = chosen(self.cookies_combo, CookieSource)
        file = self.cookies_file.text()
        self.cookies_check_button.setEnabled(False)
        self.cookies_result.setText("Checking…")
        self.cookies_result.setProperty("role", "")
        self.cookies_result.setVisible(True)

        def work() -> None:
            try:
                result = self._check_cookies_fn(source, file)
            except Exception as exc:  # a bug in the check must not kill the thread silently
                from getthatvid.core.cookies import CookieCheck
                from getthatvid.core.errors import classify

                result = CookieCheck(error=classify(exc))
            self._cookies_checked.emit(token, result)

        threading.Thread(target=work, name="cookie-check", daemon=True).start()

    def _show_cookie_check(self, token: int, result: Any) -> None:
        if token != self._check_token:
            return
        self.cookies_check_button.setEnabled(True)
        self.cookies_result.setText(result.summary)
        self.cookies_result.setProperty("role", "" if result.ok else "error")
        if result.error is not None:  # the error already gives the same advice
            self.cookies_note.setVisible(False)
        self.cookies_result.style().unpolish(self.cookies_result)
        self.cookies_result.style().polish(self.cookies_result)
        self.cookies_result.setVisible(True)

    # --- validation and result ---------------------------------------------------------------

    def problems(self) -> list[str]:
        out = []
        template = self.template_edit.text().strip()
        if problem := validate_template(template):
            out.append(problem)
        if self.delay_check.isChecked() and self.delay_min.value() > self.delay_max.value():
            out.append("The shortest pause is longer than the longest.")
        if (
            chosen(self.cookies_combo, CookieSource) is CookieSource.FILE
            and not self.cookies_file.text()
        ):
            out.append("Choose the cookies.txt file, or pick a browser.")
        return out

    def _validate(self) -> None:
        if not hasattr(self, "save_button"):
            return
        problems = self.problems()
        template = self.template_edit.text().strip()
        name_problem = validate_template(template)
        if name_problem:
            self.name_preview.setText("")
        else:
            try:
                self.name_preview.setText(preview(template))
            except FilenameError as exc:
                name_problem = str(exc)
                problems.append(name_problem)
        self.name_error.setText(name_problem or "")
        self.name_error.setVisible(bool(name_problem))
        self.save_button.setEnabled(not problems)
        self.save_button.setToolTip("\n".join(problems))

    def settings(self) -> Settings:
        return replace(
            self._original,
            theme=chosen(self.theme_combo, Theme),
            clipboard_watch=self.clipboard_check.isChecked(),
            close_to_tray=self.tray_check.isChecked(),
            notifications=self.notify_check.isChecked(),
            download_folder=self.folder_field.text(),
            filename_template=self.template_edit.text().strip(),
            collision_policy=chosen(self.collision_combo, CollisionPolicy),
            parallel_downloads=self.parallel_spin.value(),
            playlist_delay_enabled=self.delay_check.isChecked(),
            playlist_delay_min_s=self.delay_min.value(),
            playlist_delay_max_s=self.delay_max.value(),
            cookies_source=chosen(self.cookies_combo, CookieSource),
            cookies_file=self.cookies_file.text(),
            ytdlp_auto_update=self.ytdlp_update_check.isChecked(),
            ytdlp_channel=chosen(self.engine_channel_combo, EngineChannel),
            app_update_mode=chosen(self.app_update_combo, UpdateMode),
            update_channel=chosen(self.channel_combo, UpdateChannel),
            crash_reports=self.crash_check.isChecked(),
            binaries_dir=self.binaries_field.text(),
            log_level=chosen(self.log_combo, LogLevel),
        )

    def restore_defaults(self) -> None:
        """Put every field back to its default (crash-report consent is kept:
        that's the user's answer, not a preference)."""
        d = Settings()
        self.theme_combo.setCurrentIndex(self.theme_combo.findData(d.theme))
        self.clipboard_check.setChecked(d.clipboard_watch)
        self.tray_check.setChecked(d.close_to_tray)
        self.notify_check.setChecked(d.notifications)
        self.folder_field.edit.setText(d.download_folder)
        self.template_edit.setText(d.filename_template)
        self._sync_name_combo()
        self.collision_combo.setCurrentIndex(self.collision_combo.findData(d.collision_policy))
        self.parallel_spin.setValue(d.parallel_downloads)
        self.delay_check.setChecked(d.playlist_delay_enabled)
        self.delay_min.setValue(d.playlist_delay_min_s)
        self.delay_max.setValue(d.playlist_delay_max_s)
        self.cookies_combo.setCurrentIndex(self.cookies_combo.findData(d.cookies_source))
        self.cookies_file.edit.setText(d.cookies_file)
        self.ytdlp_update_check.setChecked(d.ytdlp_auto_update)
        self.engine_channel_combo.setCurrentIndex(
            self.engine_channel_combo.findData(d.ytdlp_channel)
        )
        self.app_update_combo.setCurrentIndex(self.app_update_combo.findData(d.app_update_mode))
        self.channel_combo.setCurrentIndex(self.channel_combo.findData(d.update_channel))
        self.binaries_field.edit.setText(d.binaries_dir)
        self.log_combo.setCurrentIndex(self.log_combo.findData(d.log_level))


class SettingsController(QObject):
    """Opens the dialog from the window, then applies and saves the result."""

    applied = Signal(object)  # Settings, after a change was saved

    def __init__(
        self,
        window: Any,
        settings: Settings,
        save: Callable[[Settings], bool],
        *,
        apply_theme: Callable[[Theme], None] | None = None,
        make_dialog: Callable[..., Any] = SettingsDialog,
        dialog_kw: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(window)
        self.dialog_kw = dialog_kw or {}
        self.window = window
        self.settings = settings
        self.save = save
        self.apply_theme = apply_theme
        self.make_dialog = make_dialog
        window.settings_requested.connect(self.open)

    def open(self, tab: str | None = None) -> bool:
        dlg = self.make_dialog(self.settings, self.window, start_tab=tab or None, **self.dialog_kw)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return False
        self.apply(dlg.settings())
        return True

    def apply(self, new: Settings) -> None:
        restart = new.binaries_dir != self.settings.binaries_dir
        apply_to(self.settings, new)
        if self.apply_theme is not None:
            self.apply_theme(self.settings.theme)
        if not self.save(self.settings):
            message = "Settings changed, but couldn't be saved to disk; see the log."
        elif restart:
            message = "Settings saved. Restart the app to use the new programs folder."
        else:
            message = "Settings saved"
        self.window.statusBar().showMessage(message, 6000)
        self.applied.emit(self.settings)


CRASH_REPORT_TEXT = (
    "If the app crashes, a report goes to the developer so the bug can be fixed: what went "
    "wrong, where in the code, and the app and Windows versions. Your user name is removed "
    "from file paths, and links and video IDs are left out. Nothing else is ever sent, and "
    "there's no tracking."
)


__all__ = ["CRASH_REPORT_TEXT", "SettingsController", "SettingsDialog", "apply_to"]
