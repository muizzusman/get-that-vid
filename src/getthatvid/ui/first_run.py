"""The first-run welcome (sweep_01.md M3.7).

Shown once, on first launch (while ``Settings.crash_reports`` is still None,
meaning "not asked yet"). One screen with the four choices worth making up
front: where downloads go, the look (previewed as you pick), clipboard
watching, and crash reports.

Crash reports are off unless the box is ticked. Closing the window counts as
"Get started" with what's shown, so consent is only ever given by ticking.
Everything here can be changed later in Settings.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from getthatvid import APP_NAME
from getthatvid.config import Settings, Theme
from getthatvid.paths import default_download_dir
from getthatvid.ui.settings_dialog import (
    CRASH_REPORT_TEXT,
    THEME_LABEL,
    FolderField,
    PickFolder,
    _pick_folder,
    hint,
)


def needs_first_run(settings: Settings) -> bool:
    return settings.crash_reports is None


class FirstRunDialog(QDialog):
    def __init__(
        self,
        settings: Settings,
        parent: QWidget | None = None,
        *,
        preview_theme: Callable[[Theme], None] | None = None,
        pick_folder: PickFolder = _pick_folder,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Welcome to {APP_NAME}")
        self.setObjectName("firstRun")
        self.setMinimumWidth(560)
        self._original = settings
        self._preview_theme = preview_theme
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(10)

        title = QLabel(f"Welcome to {APP_NAME}")
        title.setObjectName("emptyTitle")
        lay.addWidget(title)
        lay.addWidget(hint("A few choices before you start. You can change any of them later "
                           "in Settings."))  # fmt: skip

        lay.addWidget(self._heading("Save downloads to"))
        self.folder_field = FolderField(
            settings.download_folder,
            str(default_download_dir()),
            pick_folder,
            "Save downloads to",
        )
        lay.addWidget(self.folder_field)

        lay.addWidget(self._heading("Look"))
        row = QHBoxLayout()
        self.theme_group = QButtonGroup(self)
        self.theme_buttons: dict[Theme, QRadioButton] = {}
        for theme, label in THEME_LABEL.items():
            b = QRadioButton(label)
            b.setChecked(theme is settings.theme)
            self.theme_group.addButton(b)
            self.theme_buttons[theme] = b
            b.toggled.connect(self._theme_toggled)
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)

        lay.addWidget(self._heading("Copied links"))
        self.clipboard_check = QCheckBox("Offer to add YouTube links I copy")
        self.clipboard_check.setChecked(settings.clipboard_watch)
        lay.addWidget(self.clipboard_check)
        lay.addWidget(hint("When you copy a YouTube link anywhere, a small prompt asks whether "
                           "to add it. Nothing is added without asking."))  # fmt: skip

        lay.addWidget(self._heading("Crash reports"))
        self.crash_check = QCheckBox("Send crash reports to help fix bugs")
        self.crash_check.setChecked(bool(settings.crash_reports))
        lay.addWidget(self.crash_check)
        lay.addWidget(hint(CRASH_REPORT_TEXT))

        lay.addSpacing(6)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.start_button = QPushButton("Get started")
        self.start_button.setProperty("role", "primary")
        self.start_button.setDefault(True)
        self.start_button.clicked.connect(self.accept)
        buttons.addWidget(self.start_button)
        lay.addLayout(buttons)

    @staticmethod
    def _heading(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("optionsSection")  # the options panel's section style
        return label

    def chosen_theme(self) -> Theme:
        return next(t for t, b in self.theme_buttons.items() if b.isChecked())

    def _theme_toggled(self, on: bool) -> None:
        if on and self._preview_theme is not None:
            self._preview_theme(self.chosen_theme())

    def settings(self) -> Settings:
        """The choices, with crash-report consent always answered (True only if ticked)."""
        return replace(
            self._original,
            download_folder=self.folder_field.text(),
            theme=self.chosen_theme(),
            clipboard_watch=self.clipboard_check.isChecked(),
            crash_reports=self.crash_check.isChecked(),
        )


__all__ = ["FirstRunDialog", "needs_first_run"]
