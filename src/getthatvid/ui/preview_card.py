"""The preview card (sweep_01.md M3.2): thumbnail with the duration on it,
title, channel, views and date, and badges (Short, Live, 4K, HDR, audio
tracks, CC, 18+).

States: empty (no link yet), loading (a link is being looked up), video, and
error. Every ``show_*`` call starts a new "generation"; a thumbnail or result
from an older one is ignored, so a slow fetch can never put an old video's
picture on a new one (F02).
"""

from __future__ import annotations

from PySide6.QtCore import QObject, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QFont, QFontMetrics, QImage, QPainter, QPainterPath, QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from getthatvid import APP_NAME, __version__
from getthatvid.core.models import VideoInfo
from getthatvid.core.options import VideoOptions
from getthatvid.core.preview import Badge, describe, thumbnail_candidates

THUMB_ASPECT = 16 / 9
THUMB_TIMEOUT_MS = 15_000
CACHE_SIZE = 32


# --- thumbnails ------------------------------------------------------------------------


class ThumbnailLoader(QObject):
    """Fetches the first of several thumbnail URLs that works.

    ``load(urls, token)`` -> ``loaded(token, QImage)`` or ``failed(token)``.
    The token lets the caller drop results for things it no longer shows.
    A small in-memory cache makes going back to a video instant.
    """

    loaded = Signal(int, QImage)
    failed = Signal(int)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._nam = QNetworkAccessManager(self)
        self._nam.setTransferTimeout(THUMB_TIMEOUT_MS)
        self._cache: dict[str, QImage] = {}
        self._pending: dict[QNetworkReply, tuple[str, list[str], int]] = {}

    def load(self, urls: list[str], token: int) -> None:
        for url in urls:
            if url in self._cache:
                image = self._cache[url]
                QTimer.singleShot(0, lambda img=image: self.loaded.emit(token, img))
                return
        self._try(list(urls), token)

    def cancel_all(self) -> None:
        for reply in list(self._pending):
            reply.abort()

    def _try(self, urls: list[str], token: int) -> None:
        if not urls:
            self.failed.emit(token)
            return
        request = QNetworkRequest(QUrl(urls[0]))
        request.setHeader(QNetworkRequest.KnownHeaders.UserAgentHeader,
                          f"{APP_NAME.replace(' ', '')}/{__version__}")  # fmt: skip
        reply = self._nam.get(request)
        # A bound method and a table, not a lambda: a lambda holding the reply
        # and the loader makes a reference cycle that crashes when collected.
        self._pending[reply] = (urls[0], urls[1:], token)
        reply.finished.connect(self._finished)

    def _finished(self) -> None:
        reply = self.sender()
        if not isinstance(reply, QNetworkReply) or reply not in self._pending:
            return
        url, rest, token = self._pending.pop(reply)
        reply.deleteLater()
        if reply.error() == QNetworkReply.NetworkError.OperationCanceledError:
            return
        image = QImage()
        if reply.error() == QNetworkReply.NetworkError.NoError:
            image.loadFromData(bytes(reply.readAll().data()))
        # YouTube answers a missing maxresdefault with a tiny grey placeholder
        # (120x90), not an error: treat that as missing too.
        if image.isNull() or image.width() <= 120:
            self._try(rest, token)
            return
        if len(self._cache) >= CACHE_SIZE:
            self._cache.pop(next(iter(self._cache)))
        self._cache[url] = image
        self.loaded.emit(token, image)


def cover(image: QImage, size: QSize, radius: float, dpr: float) -> QPixmap:
    """*image* scaled to fill *size* (cropping the overflow), with rounded corners."""
    w, h = max(1, round(size.width() * dpr)), max(1, round(size.height() * dpr))
    scaled = image.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                          Qt.TransformationMode.SmoothTransformation)  # fmt: skip
    x, y = (scaled.width() - w) // 2, (scaled.height() - h) // 2
    out = QPixmap(w, h)
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, w, h), radius * dpr, radius * dpr)
    painter.setClipPath(path)
    painter.drawImage(0, 0, scaled, x, y, w, h)
    painter.end()
    out.setDevicePixelRatio(dpr)
    return out


def elide_lines(text: str, font: QFont, width: int, max_lines: int) -> str:
    """Wrap *text* at word boundaries into at most *max_lines* lines of *width*
    pixels, ending with "…" when it doesn't fit."""
    fm = QFontMetrics(font)
    words, lines, current = text.split(), [], ""
    for i, word in enumerate(words):
        candidate = f"{current} {word}".strip()
        if fm.horizontalAdvance(candidate) <= width or not current:
            current = candidate
            continue
        lines.append(current)
        current = word
        if len(lines) == max_lines - 1:
            current = " ".join(words[i:])
            break
    lines.append(fm.elidedText(current, Qt.TextElideMode.ElideRight, width))
    return "\n".join(lines[:max_lines])


# --- the card --------------------------------------------------------------------------


class MessagePage(QWidget):
    """A centred title and hint: the empty, loading, notice and error states."""

    def __init__(self, title: str, hint: str) -> None:
        super().__init__()
        lay = QVBoxLayout(self)
        lay.addStretch(1)
        self.title = QLabel(title)
        self.title.setObjectName("emptyTitle")
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title.setWordWrap(True)
        self.hint = QLabel(hint)
        self.hint.setProperty("muted", "true")
        self.hint.setWordWrap(True)
        self.hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hint.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.title)
        lay.addWidget(self.hint)
        lay.addStretch(1)

    def set_text(self, title: str, hint: str, *, error: bool = False) -> None:
        self.title.setText(title)
        self.hint.setText(hint)
        self.hint.setVisible(bool(hint))
        self.title.setProperty("role", "error" if error else "")
        self.title.style().unpolish(self.title)
        self.title.style().polish(self.title)


class Thumbnail(QLabel):
    """A 16:9 picture that keeps its shape as the card resizes."""

    RADIUS = 6

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("thumbnail")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(200)
        self._image: QImage | None = None
        self.duration = QLabel(self)
        self.duration.setObjectName("durationOverlay")
        self.duration.hide()

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return round(width / THUMB_ASPECT)

    def sizeHint(self) -> QSize:
        return QSize(360, self.heightForWidth(360))

    def set_image(self, image: QImage | None) -> None:
        self._image = image
        self._render()

    @property
    def has_image(self) -> bool:
        return self._image is not None

    def set_duration(self, text: str) -> None:
        self.duration.setText(text)
        self.duration.setVisible(bool(text))
        self.duration.adjustSize()
        self._place_duration()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.setFixedHeight(self.heightForWidth(self.width()))
        self._render()
        self._place_duration()

    def _place_duration(self) -> None:
        d = self.duration
        d.move(self.width() - d.width() - 8, self.height() - d.height() - 8)

    def _render(self) -> None:
        if self._image is None or self.width() < 2:
            self.clear()
            return
        self.setPixmap(cover(self._image, self.size(), self.RADIUS, self.devicePixelRatioF()))


class BadgeLabel(QLabel):
    def __init__(self, badge: Badge) -> None:
        super().__init__(badge.label)
        self.badge = badge
        self.setProperty("role", "badge")
        self.setProperty("tone", badge.tone.value)
        self.setToolTip(badge.tooltip)
        self.setAccessibleName(f"{badge.label}: {badge.tooltip}")


class PreviewCard(QWidget):
    """Shows one video. ``thumbnail_ready`` fires when the picture is in."""

    thumbnail_ready = Signal()

    EMPTY, LOADING, VIDEO, ERROR = range(4)
    TITLE_LINES = 3

    def __init__(self, loader: ThumbnailLoader | None = None) -> None:
        super().__init__()
        self.setObjectName("previewCard")
        self._loader = loader or ThumbnailLoader(self)
        self._loader.loaded.connect(self._thumb_loaded)
        self._loader.failed.connect(self._thumb_failed)
        self._token = 0
        self._full_title = ""
        self.info: VideoInfo | None = None

        self.stack = QStackedWidget()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.stack)
        self.stack.addWidget(
            self._message_page("No video yet", "Paste a YouTube link above to see it here.")
        )
        self.loading_page = self._message_page("Looking up the video…", "")
        self.stack.addWidget(self.loading_page)
        self.stack.addWidget(self._video_page())
        self.error_page = self._message_page("Couldn't load this video", "")
        self.stack.addWidget(self.error_page)

    # --- pages ---------------------------------------------------------------------------

    @staticmethod
    def _message_page(title: str, hint: str) -> MessagePage:
        return MessagePage(title, hint)

    def _video_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.thumbnail = Thumbnail()
        lay.addWidget(self.thumbnail)
        lay.addSpacing(4)
        self.title_label = QLabel()
        self.title_label.setObjectName("videoTitle")
        self.title_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.title_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lay.addWidget(self.title_label)
        self.channel_label = QLabel()
        self.channel_label.setObjectName("videoChannel")
        lay.addWidget(self.channel_label)
        self.meta_label = QLabel()
        self.meta_label.setProperty("muted", "true")
        lay.addWidget(self.meta_label)
        self.badge_row = QHBoxLayout()
        self.badge_row.setSpacing(6)
        self.badge_row.addStretch(1)
        lay.addLayout(self.badge_row)
        lay.addStretch(1)
        return page

    # --- states ----------------------------------------------------------------------------

    @property
    def state(self) -> int:
        return self.stack.currentIndex()

    def _next(self) -> int:
        self._token += 1
        self._loader.cancel_all()
        return self._token

    def clear(self) -> None:
        self._next()
        self.info = None
        self.stack.setCurrentIndex(self.EMPTY)

    def show_loading(self, what: str = "") -> None:
        self._next()
        self.info = None
        self.loading_page.set_text("Looking up the video…", what)
        self.stack.setCurrentIndex(self.LOADING)

    def show_error(self, title: str, explanation: str = "") -> None:
        self._show_message(title, explanation, error=True)

    def show_notice(self, title: str, explanation: str = "") -> None:
        """A neutral message in place of a video (e.g. a playlist link)."""
        self._show_message(title, explanation, error=False)

    def _show_message(self, title: str, explanation: str, *, error: bool) -> None:
        self._next()
        self.info = None
        self.error_page.set_text(title, explanation, error=error)
        self.stack.setCurrentIndex(self.ERROR)

    def show_video(self, info: VideoInfo, options: VideoOptions | None = None) -> None:
        token = self._next()
        self.info = info
        p = describe(info, options)
        self._full_title = p.title
        self.title_label.setToolTip(p.title)
        self._fit_title()
        self.channel_label.setText(p.channel)
        self.channel_label.setVisible(bool(p.channel))
        self.meta_label.setText(p.meta)
        self.meta_label.setVisible(bool(p.meta))
        self.thumbnail.set_image(None)
        self.thumbnail.set_duration(p.duration)
        self._set_badges(p.badges)
        self.stack.setCurrentIndex(self.VIDEO)
        self._loader.load(thumbnail_candidates(info), token)

    @property
    def badges(self) -> list[Badge]:
        out = []
        for i in range(self.badge_row.count()):
            w = self.badge_row.itemAt(i).widget()
            if isinstance(w, BadgeLabel):
                out.append(w.badge)
        return out

    def _set_badges(self, badges: tuple[Badge, ...]) -> None:
        while self.badge_row.count() > 1:  # keep the trailing stretch
            item = self.badge_row.takeAt(0)
            if (w := item.widget()) is not None:
                w.deleteLater()
        for i, b in enumerate(badges):
            self.badge_row.insertWidget(i, BadgeLabel(b))

    def _fit_title(self) -> None:
        width = max(80, self.title_label.width() or self.width() - 8)
        self.title_label.setText(
            elide_lines(self._full_title, self.title_label.font(), width, self.TITLE_LINES)
        )

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._full_title:
            self._fit_title()

    def _thumb_loaded(self, token: int, image: QImage) -> None:
        if token != self._token:
            return  # a thumbnail for a video we no longer show
        self.thumbnail.set_image(image)
        self.thumbnail_ready.emit()

    def _thumb_failed(self, token: int) -> None:
        if token == self._token:
            self.thumbnail.set_image(None)
