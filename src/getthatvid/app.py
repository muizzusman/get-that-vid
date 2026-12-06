"""Qt application bootstrap.

For now this only shows an empty main window. M3.1 replaces the placeholder
with the real window, adds the single-instance lock and the crash handler.
"""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication, QLabel, QMainWindow

from getthatvid import APP_ID, APP_NAME, __version__


class MainWindow(QMainWindow):
    """Placeholder main window (replaced in M3.1)."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(980, 700)
        self.setMinimumSize(800, 560)
        placeholder = QLabel(f"{APP_NAME} {__version__}")
        placeholder.setObjectName("placeholder")
        placeholder.setMargin(24)
        self.setCentralWidget(placeholder)


def create_app(argv: list[str] | None = None) -> QApplication:
    """Return the QApplication, creating it on first use."""
    app = QApplication.instance()
    if app is None:
        app = QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setOrganizationName(APP_ID)
    app.setStyle("Fusion")
    return app


def run_gui(initial_url: str | None = None) -> int:
    app = create_app()
    window = MainWindow()
    window.show()
    # initial_url is accepted now so the CLI is stable; used from M3.1.
    del initial_url
    return app.exec()
