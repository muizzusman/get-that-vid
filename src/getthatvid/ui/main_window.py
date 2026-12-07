"""The main window (sweep_01.md M3.1).

Layout, top to bottom:

* header: app name, the URL bar with Paste and Get buttons, and a line for
  link errors;
* the video area: the preview card (ui/preview_card.py) beside the Simple/Advanced options
  (M3.3), in a splitter with
* the Queue/History tabs (M3.5, M3.6);
* the status bar: a message on the left, download activity on the right.

Later milestones put their widgets in with the ``set_*`` methods; until then
each area shows an empty state. The window only parses links and emits
signals. Fetching, queueing and so on live in controllers that connect to them.

Shortcuts: Ctrl+V anywhere outside a text box adds the copied link, Ctrl+L
jumps to the URL bar, Ctrl+, opens Settings and Ctrl+Shift+L the app log.
Del and Space act on the selected jobs while the Queue/History area has
focus, so Space still presses a focused button everywhere else.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QMimeData, Qt, Signal
from PySide6.QtGui import (
    QCloseEvent,
    QDragEnterEvent,
    QDropEvent,
    QGuiApplication,
    QKeySequence,
    QShortcut,
)
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from getthatvid import APP_NAME
from getthatvid.core.urls import UrlError, YouTubeUrl, find_youtube_urls, parse_youtube_url
from getthatvid.ui.preview_card import PreviewCard

SIMPLE, ADVANCED = 0, 1


def _set_prop(widget: QWidget, name: str, value: object) -> None:
    """Set a dynamic property the stylesheet reads, and re-polish."""
    widget.setProperty(name, value)
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def empty_state(title: str, hint: str, object_name: str) -> QWidget:
    box = QWidget()
    box.setObjectName(object_name)
    lay = QVBoxLayout(box)
    lay.addStretch(1)
    t = QLabel(title)
    t.setObjectName("emptyTitle")
    t.setAlignment(Qt.AlignmentFlag.AlignCenter)
    h = QLabel(hint)
    h.setProperty("muted", "true")
    h.setWordWrap(True)
    h.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lay.addWidget(t)
    lay.addWidget(h)
    lay.addStretch(1)
    return box


MAX_DROPPED_FILE = 1_000_000  # bytes; a URL list is a few KB


def links_from_mime(mime: QMimeData) -> list[YouTubeUrl]:
    """YouTube links in something dragged onto the window: links, text, or
    .txt files with one link per line (or links anywhere in the text)."""
    chunks: list[str] = []
    for url in mime.urls():
        if url.isLocalFile():
            path = Path(url.toLocalFile())
            is_list = path.suffix.lower() == ".txt" and path.is_file()
            if is_list and path.stat().st_size <= MAX_DROPPED_FILE:
                chunks.append(path.read_text(encoding="utf-8", errors="replace"))
        else:
            chunks.append(url.toString())
    if mime.hasText():
        chunks.append(mime.text())
    return find_youtube_urls("\n".join(chunks))


def card(object_name: str) -> QFrame:
    frame = QFrame()
    frame.setObjectName("card")
    frame.setProperty("area", object_name)
    frame.setAccessibleName(object_name)
    lay = QVBoxLayout(frame)
    lay.setContentsMargins(14, 12, 14, 12)
    return frame


class MainWindow(QMainWindow):
    url_submitted = Signal(object)  # YouTubeUrl
    remove_requested = Signal()  # Del in the queue/history area
    pause_toggle_requested = Signal()  # Space in the queue area
    settings_requested = Signal()  # the Settings button or Ctrl+,
    log_requested = Signal()  # Ctrl+Shift+L: the app log (M3.9)
    links_dropped = Signal(list)  # [YouTubeUrl] dragged onto the window (M3.8)
    activity_changed = Signal(int, int)  # running, queued (for the tray tooltip)
    hidden_to_tray = Signal()  # the window was closed but the app keeps running

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(1100, 760)
        self.setMinimumSize(760, 480)  # fits 1366x768 at 150% scaling

        central = QWidget()
        central.setObjectName("central")
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(16, 14, 16, 8)
        root.setSpacing(10)

        root.addLayout(self._build_header())
        self.url_error = QLabel()
        self.url_error.setProperty("role", "error")
        self.url_error.setWordWrap(True)
        self.url_error.hide()
        root.addWidget(self.url_error)

        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(self._build_video_area())
        self.splitter.addWidget(self._build_jobs_area())
        # The video area gets the extra height: Advanced options need room, and
        # the queue is usually a few rows.
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 2)
        self.splitter.setSizes([420, 300])
        root.addWidget(self.splitter, 1)

        self._build_status_bar()
        self._build_shortcuts()
        self.url_bar.setFocus()
        # Drops anywhere on the window, the URL bar included, go through links_dropped.
        self.setAcceptDrops(True)
        self.url_bar.setAcceptDrops(False)
        # Set by the app (M3.8): True means closing hides the window to the tray.
        self.close_to_tray: Callable[[], bool] = lambda: False
        self.quitting = False

    # --- building ---------------------------------------------------------------------

    def _build_header(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        title = QLabel(APP_NAME)
        title.setObjectName("appTitle")
        row.addWidget(title)
        row.addSpacing(12)

        self.url_bar = QLineEdit()
        self.url_bar.setObjectName("urlBar")
        self.url_bar.setPlaceholderText("Paste a YouTube link: a video, Short, playlist or channel")
        self.url_bar.setClearButtonEnabled(True)
        self.url_bar.setAccessibleName("YouTube link")
        self.url_bar.returnPressed.connect(self.submit_url)
        self.url_bar.textEdited.connect(self._clear_url_error)
        row.addWidget(self.url_bar, 1)

        self.paste_button = QPushButton("Paste")
        self.paste_button.setToolTip("Paste the copied link and get it (Ctrl+V)")
        self.paste_button.clicked.connect(self.paste_link)
        row.addWidget(self.paste_button)

        self.get_button = QPushButton("Get video")
        self.get_button.setProperty("role", "primary")
        self.get_button.setToolTip("Look up the link (Enter)")
        self.get_button.clicked.connect(self.submit_url)
        row.addWidget(self.get_button)

        self.settings_button = QPushButton("Settings")
        self.settings_button.setToolTip("Settings (Ctrl+,)")
        self.settings_button.clicked.connect(self.settings_requested)
        row.addWidget(self.settings_button)
        return row

    def _build_video_area(self) -> QWidget:
        area = QWidget()
        row = QHBoxLayout(area)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)

        self.preview_card = card("preview")
        self.preview_card.setMinimumWidth(320)
        self.preview_card.setMaximumWidth(420)
        self.preview_card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        self.preview = PreviewCard()
        self.preview_card.layout().addWidget(self.preview)
        row.addWidget(self.preview_card, 2)

        self.options_card = card("options")
        opts = self.options_card.layout()
        seg_row = QHBoxLayout()
        seg_row.setSpacing(0)
        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        for idx, label in ((SIMPLE, "Simple"), (ADVANCED, "Advanced")):
            b = QPushButton(label)
            b.setCheckable(True)
            b.setProperty("role", "segment")
            b.setAccessibleName(f"{label} options")
            self.mode_group.addButton(b, idx)
            seg_row.addWidget(b)
        self.mode_group.button(SIMPLE).setChecked(True)
        seg_row.addStretch(1)
        opts.addLayout(seg_row)

        self.options_stack = QStackedWidget()
        self.options_stack.addWidget(
            empty_state("Choose what to download",
                        "Presets like Best, 1080p or MP3 appear here once a video is loaded.",
                        "simpleEmpty")
        )  # fmt: skip
        self.options_stack.addWidget(
            empty_state("Every option",
                        "Resolution, codec, audio track, subtitles and clip range appear here.",
                        "advancedEmpty")
        )  # fmt: skip
        self.mode_group.idClicked.connect(self.options_stack.setCurrentIndex)
        opts.addWidget(self.options_stack, 1)
        row.addWidget(self.options_card, 3)
        return area

    def _build_jobs_area(self) -> QWidget:
        self.jobs_tabs = QTabWidget()
        self.jobs_tabs.setDocumentMode(False)
        self.jobs_tabs.addTab(
            empty_state("Nothing in the queue",
                        "Downloads you start appear here, with progress, pause and cancel.",
                        "queueEmpty"),
            "Queue",
        )  # fmt: skip
        self.jobs_tabs.addTab(
            empty_state("No downloads yet",
                        "Finished downloads are listed here, so you can open or find them later.",
                        "historyEmpty"),
            "History",
        )  # fmt: skip
        return self.jobs_tabs

    def _build_status_bar(self) -> None:
        bar = self.statusBar()
        bar.setSizeGripEnabled(True)
        self.activity_label = QLabel()
        self.activity_label.setObjectName("activity")
        bar.addPermanentWidget(self.activity_label)
        self.set_activity(0, 0)

    def _build_shortcuts(self) -> None:
        paste = QShortcut(QKeySequence(QKeySequence.StandardKey.Paste), self)
        paste.activated.connect(self.paste_link)
        focus = QShortcut(QKeySequence("Ctrl+L"), self)
        focus.activated.connect(self.focus_url_bar)
        # Scoped to the jobs area, so Space keeps pressing focused buttons elsewhere.
        ctx = Qt.ShortcutContext.WidgetWithChildrenShortcut
        remove = QShortcut(QKeySequence(QKeySequence.StandardKey.Delete), self.jobs_tabs)
        remove.setContext(ctx)
        remove.activated.connect(self.remove_requested)
        pause = QShortcut(QKeySequence(Qt.Key.Key_Space), self.jobs_tabs)
        pause.setContext(ctx)
        pause.activated.connect(self.pause_toggle_requested)
        settings = QShortcut(QKeySequence("Ctrl+,"), self)
        settings.activated.connect(self.settings_requested)
        app_log = QShortcut(QKeySequence("Ctrl+Shift+L"), self)
        app_log.activated.connect(self.log_requested)
        self.shortcuts = {
            "paste": paste,
            "focus_url": focus,
            "remove": remove,
            "pause": pause,
            "settings": settings,
            "log": app_log,
        }

    # --- link handling ------------------------------------------------------------------

    def submit_url(self) -> YouTubeUrl | None:
        """Parse the URL bar. Emits ``url_submitted`` or shows why the link is bad."""
        try:
            url = parse_youtube_url(self.url_bar.text())
        except UrlError as exc:
            self.show_url_error(str(exc))
            return None
        self._clear_url_error()
        self.url_submitted.emit(url)
        return url

    def open_url(self, text: str) -> YouTubeUrl | None:
        """Put *text* in the URL bar and submit it (command line, second launch)."""
        self.url_bar.setText(text.strip())
        return self.submit_url()

    def paste_link(self) -> YouTubeUrl | None:
        text = QGuiApplication.clipboard().text().strip()
        if not text:
            self.show_url_error("The clipboard is empty. Copy a YouTube link first.")
            return None
        return self.open_url(text)

    def focus_url_bar(self) -> None:
        self.url_bar.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.url_bar.selectAll()

    def show_url_error(self, message: str) -> None:
        self.url_error.setText(message)
        self.url_error.show()
        _set_prop(self.url_bar, "invalid", "true")

    def _clear_url_error(self) -> None:
        if self.url_error.isVisible():
            self.url_error.hide()
            _set_prop(self.url_bar, "invalid", "false")

    # --- areas for later milestones ---------------------------------------------------

    @staticmethod
    def _replace(container: QWidget, widget: QWidget) -> None:
        lay = container.layout()
        while lay.count():
            old = lay.takeAt(0).widget()
            if old is not None:
                old.deleteLater()
        lay.addWidget(widget)

    def set_preview_widget(self, widget: QWidget) -> None:
        self._replace(self.preview_card, widget)

    def set_options_widgets(
        self, simple: QWidget, advanced: QWidget, footer: QWidget | None = None
    ) -> None:
        """Put the Simple and Advanced pages in, plus an optional *footer* shown
        under both (M3.3: the plan line and the Download button)."""
        for idx, w in ((SIMPLE, simple), (ADVANCED, advanced)):
            old = self.options_stack.widget(idx)
            self.options_stack.insertWidget(idx, w)
            self.options_stack.removeWidget(old)
            old.deleteLater()
        self.options_stack.setCurrentIndex(self.mode_group.checkedId())
        if footer is not None:
            self.options_card.layout().addWidget(footer)

    def _set_tab(self, index: int, widget: QWidget) -> None:
        label = self.jobs_tabs.tabText(index)
        old = self.jobs_tabs.widget(index)
        current = self.jobs_tabs.currentIndex()  # removing a tab would move it
        self.jobs_tabs.removeTab(index)
        self.jobs_tabs.insertTab(index, widget, label)
        self.jobs_tabs.setCurrentIndex(current)
        old.deleteLater()

    def set_queue_widget(self, widget: QWidget) -> None:
        self._set_tab(0, widget)

    def set_history_widget(self, widget: QWidget) -> None:
        self._set_tab(1, widget)

    @property
    def mode(self) -> int:
        return self.mode_group.checkedId()

    # --- status ---------------------------------------------------------------------------

    # --- drag and drop, closing (M3.8) ------------------------------------------------------

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        mime = event.mimeData()
        if mime.hasUrls() or mime.hasText():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        urls = links_from_mime(event.mimeData())
        if not urls:
            self.show_url_error(
                "There are no YouTube links in what you dropped. Drop a link, or a .txt file "
                "with one link per line."
            )
            return
        event.acceptProposedAction()
        self._clear_url_error()
        self.links_dropped.emit(urls)

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self.quitting and self.close_to_tray():
            event.ignore()
            self.hide()
            self.hidden_to_tray.emit()
            return
        super().closeEvent(event)

    def set_activity(self, running: int, queued: int) -> None:
        parts = []
        if running:
            parts.append(f"{running} downloading")
        if queued:
            parts.append(f"{queued} queued")
        self.activity_label.setText(" · ".join(parts) if parts else "Idle")
        self.activity_changed.emit(running, queued)

    def bring_to_front(self) -> None:
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()
