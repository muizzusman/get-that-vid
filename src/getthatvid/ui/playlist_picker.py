"""Pick videos from a playlist or channel (sweep_01.md M3.4; fixes F07, D3).

A dialog that fills in while the listing arrives: a checkbox per video,
select all/none, filters (hide Shorts, longer than N minutes, title
contains), one shared download choice (the Simple presets) and "put them in a
folder named after the playlist". Each picked video becomes its own job
(core.picker.build_jobs), with its format chosen when it downloads (F07).

Filtered-out rows are hidden and not downloaded; select all/none act on what's
shown. Videos that can't be downloaded (private, deleted, not started) are
listed greyed out with the reason, so the count matches YouTube's.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from getthatvid.core.choices import PRESET_HINT, PRESET_LABEL, Preset
from getthatvid.core.errors import ErrorInfo
from getthatvid.core.jobspec import JobSpec
from getthatvid.core.models import PlaylistEntry, PlaylistHeader
from getthatvid.core.picker import (
    EntryFilter,
    build_jobs,
    can_download,
    total_duration,
    why_not,
)
from getthatvid.core.times import format_duration

COL_INDEX, COL_TITLE, COL_LENGTH = 0, 1, 2
ENTRY_ROLE = Qt.ItemDataRole.UserRole


def _length(entry: PlaylistEntry) -> str:
    return format_duration(entry.duration) if entry.duration else ""


class PlaylistPicker(QDialog):
    """``jobs()`` after ``accepted``; the controller feeds it with
    ``set_header``/``add_entries``/``set_finished``/``set_error``."""

    selection_changed = Signal(int)  # number of videos that would download

    def __init__(
        self,
        kind: str = "playlist",
        *,
        base_template: str = "%(title)s [%(id)s]",
        limit: int | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("playlistPicker")
        # "links": several dropped or listed video links (M3.8), looked up one by one
        links = kind == "links"
        self.setWindowTitle(
            "Choose videos from these links" if links else f"Choose videos from this {kind}"
        )
        self.setModal(True)
        self.resize(760, 620)
        self.setMinimumSize(560, 420)
        self.kind = kind
        self.base_template = base_template
        self.limit = limit  # the listing stops here (channels, endless Mixes)
        self.header: PlaylistHeader | None = None
        self.entries: list[PlaylistEntry] = []
        self.loading = True
        self.error: ErrorInfo | None = None
        self._updating = False

        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        self.title_label = QLabel("Looking up the links…" if links else f"Loading the {kind}…")
        self.title_label.setObjectName("videoTitle")
        self.title_label.setWordWrap(True)
        self.info_label = QLabel()
        self.info_label.setProperty("muted", "true")
        self.info_label.setWordWrap(True)
        lay.addWidget(self.title_label)
        lay.addWidget(self.info_label)

        # Filters
        filters = QHBoxLayout()
        self.shorts_check = QCheckBox("Hide Shorts")
        self.shorts_check.setObjectName("hideShorts")
        self.longer_check = QCheckBox("Longer than")
        self.longer_check.setObjectName("longerThan")
        self.minutes_spin = QSpinBox()
        self.minutes_spin.setObjectName("minMinutes")
        self.minutes_spin.setRange(1, 600)
        self.minutes_spin.setValue(5)
        self.minutes_spin.setSuffix(" min")
        self.minutes_spin.setAccessibleName("Minimum length in minutes")
        self.minutes_spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)  # type or scroll
        self.minutes_spin.setEnabled(False)
        self.title_filter = QLineEdit()
        self.title_filter.setObjectName("titleFilter")
        self.title_filter.setPlaceholderText("Title contains…")
        self.title_filter.setClearButtonEnabled(True)
        for w in (self.shorts_check, self.longer_check):
            w.toggled.connect(self._apply_filter)
        self.minutes_spin.valueChanged.connect(self._apply_filter)
        self.title_filter.textChanged.connect(self._apply_filter)
        filters.addWidget(self.shorts_check)
        filters.addWidget(self.longer_check)
        filters.addWidget(self.minutes_spin)
        filters.addWidget(self.title_filter, 1)
        lay.addLayout(filters)

        # The list
        self.tree = QTreeWidget()
        self.tree.setObjectName("entryList")
        self.tree.setAccessibleName("Videos")
        self.tree.setColumnCount(3)
        self.tree.setHeaderLabels(["#", "Title", "Length"])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        head = self.tree.header()
        head.setStretchLastSection(False)
        head.setSectionResizeMode(COL_INDEX, QHeaderView.ResizeMode.ResizeToContents)
        head.setSectionResizeMode(COL_TITLE, QHeaderView.ResizeMode.Stretch)
        head.setSectionResizeMode(COL_LENGTH, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.itemChanged.connect(self._item_changed)
        lay.addWidget(self.tree, 1)

        row = QHBoxLayout()
        self.all_button = QPushButton("Select all")
        self.none_button = QPushButton("Select none")
        self.all_button.clicked.connect(lambda: self._check_visible(True))
        self.none_button.clicked.connect(lambda: self._check_visible(False))
        self.count_label = QLabel()
        self.count_label.setObjectName("selectionCount")
        self.count_label.setProperty("muted", "true")
        row.addWidget(self.all_button)
        row.addWidget(self.none_button)
        row.addStretch(1)
        row.addWidget(self.count_label)
        lay.addLayout(row)

        # Shared options
        opts = QHBoxLayout()
        opts.addWidget(QLabel("Download as"))
        self.preset_combo = QComboBox()
        self.preset_combo.setObjectName("sharedPreset")
        self.preset_combo.setAccessibleName("Download as")
        for preset in Preset:
            self.preset_combo.addItem(PRESET_LABEL[preset], preset)
            self.preset_combo.setItemData(
                self.preset_combo.count() - 1, PRESET_HINT[preset], Qt.ItemDataRole.ToolTipRole
            )
        self.preset_combo.setToolTip(
            "The same choice for every video. Each video gets the best match it has."
        )
        opts.addWidget(self.preset_combo, 1)
        lay.addLayout(opts)
        self.folder_check = QCheckBox()
        self.folder_check.setObjectName("subfolder")
        self.folder_check.setChecked(kind != "links")
        self.folder_check.setVisible(kind != "links")  # loose links have no list name
        lay.addWidget(self.folder_check)

        self.error_label = QLabel()
        self.error_label.setProperty("role", "error")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        lay.addWidget(self.error_label)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.clicked.connect(self.reject)
        self.download_button = QPushButton("Download")
        self.download_button.setObjectName("downloadButton")
        self.download_button.setProperty("role", "primary")
        self.download_button.setDefault(True)
        self.download_button.clicked.connect(self.accept)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.download_button)
        lay.addLayout(buttons)

        self._update_folder_label()
        self._refresh()

    # --- feeding ---------------------------------------------------------------------------

    def set_header(self, header: PlaylistHeader) -> None:
        self.header = header
        # Dropped links have no list name; the line below shows the loading.
        self.title_label.setText(header.title or "Videos from these links")
        self._update_folder_label()
        self._refresh()

    def add_entries(self, entries: list[PlaylistEntry]) -> None:
        f = self.filter()
        self._updating = True
        for entry in entries:
            self.entries.append(entry)
            item = QTreeWidgetItem([str(entry.index), entry.title, _length(entry)])
            item.setData(COL_TITLE, ENTRY_ROLE, entry)
            item.setTextAlignment(COL_INDEX, Qt.AlignmentFlag.AlignRight)
            item.setTextAlignment(COL_LENGTH, Qt.AlignmentFlag.AlignRight)
            item.setToolTip(COL_TITLE, entry.title)
            if can_download(entry):
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(COL_TITLE, Qt.CheckState.Checked)
            else:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
                item.setText(COL_LENGTH, why_not(entry))
            if entry.is_short and can_download(entry):
                item.setText(COL_LENGTH, f"Short · {_length(entry)}" if entry.duration else "Short")
            self.tree.addTopLevelItem(item)
            item.setHidden(not f.matches(entry))
        self._updating = False
        self.shorts_check.setVisible(any(e.is_short for e in self.entries))
        self._refresh()

    def set_finished(self) -> None:
        self.loading = False
        self._refresh()

    def set_error(self, error: ErrorInfo) -> None:
        self.loading = False
        self.error = error
        if not self.entries:
            self.title_label.setText(error.title)
        self.error_label.setText(
            error.explanation
            if not self.entries
            else f"Only part of the list could be loaded. {error.explanation}"
        )
        self.error_label.show()
        self._refresh()

    # --- state -------------------------------------------------------------------------------

    def filter(self) -> EntryFilter:
        return EntryFilter(
            hide_shorts=self.shorts_check.isChecked() and self.shorts_check.isVisibleTo(self),
            min_minutes=self.minutes_spin.value() if self.longer_check.isChecked() else None,
            title_contains=self.title_filter.text(),
        )

    def _items(self) -> list[QTreeWidgetItem]:
        return [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]

    def selected_entries(self) -> list[PlaylistEntry]:
        """Ticked, shown and downloadable, in listing order."""
        out = []
        for item in self._items():
            entry: PlaylistEntry = item.data(COL_TITLE, ENTRY_ROLE)
            if (
                not item.isHidden()
                and item.checkState(COL_TITLE) == Qt.CheckState.Checked
                and can_download(entry)
            ):
                out.append(entry)
        return out

    @property
    def preset(self) -> Preset:
        return Preset(self.preset_combo.currentData())

    def jobs(self) -> list[JobSpec]:
        header = self.header or PlaylistHeader(id="", title=self.kind.title(), url="")
        return build_jobs(
            header,
            self.selected_entries(),
            self.preset,
            subfolder=self.folder_check.isChecked(),
            base_template=self.base_template,
        )

    # --- behaviour ---------------------------------------------------------------------------

    def _apply_filter(self, *_: object) -> None:
        self.minutes_spin.setEnabled(self.longer_check.isChecked())
        f = self.filter()
        for item in self._items():
            item.setHidden(not f.matches(item.data(COL_TITLE, ENTRY_ROLE)))
        self._refresh()

    def _check_visible(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self._updating = True
        for item in self._items():
            if not item.isHidden() and can_download(item.data(COL_TITLE, ENTRY_ROLE)):
                item.setCheckState(COL_TITLE, state)
        self._updating = False
        self._refresh()

    def _item_changed(self, _item: QTreeWidgetItem, column: int) -> None:
        if column == COL_TITLE and not self._updating:
            self._refresh()

    def _update_folder_label(self) -> None:
        name = self.header.title if self.header else f"the {self.kind}"
        quoted = f"“{name}”" if self.header else name
        self.folder_check.setText(f"Put them in a folder named {quoted}")

    def _refresh(self) -> None:
        picked = self.selected_entries()
        shown = sum(not item.isHidden() for item in self._items())
        n = len(picked)
        parts = [f"{n} selected"]
        if (hidden := len(self.entries) - shown) > 0:
            parts.append(f"{hidden} hidden by the filters")
        if (total := total_duration(picked)) is not None:
            parts.append(format_duration(total))
        self.count_label.setText(" · ".join(parts))

        info = []
        if self.header is not None and self.header.channel:
            info.append(self.header.channel)
        count = len(self.entries)
        unavailable = sum(not can_download(e) for e in self.entries)
        if self.loading:
            info.append(f"Loading… {count} found so far" if count else "Loading…")
        else:
            info.append(f"{count} video{'s' if count != 1 else ''}")
        if unavailable:
            info.append(f"{unavailable} can't be downloaded")
        if not self.loading and self.limit is not None and count >= self.limit:
            info.append(f"showing the first {self.limit}")
        self.info_label.setText(" · ".join(info))

        self.download_button.setText(
            f"Download {n} video{'s' if n != 1 else ''}" if n else "Download"
        )
        self.download_button.setEnabled(n > 0)
        self.selection_changed.emit(n)


__all__ = ["PlaylistPicker"]
