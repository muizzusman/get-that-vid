"""Qt application bootstrap (sweep_01.md M3.1).

``run_gui`` makes sure only one copy runs per user: a second launch hands its
URL to the first copy and exits. The first copy applies the theme from the
settings and shows the main window.
"""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication

from getthatvid import APP_ID, APP_NAME, __version__
from getthatvid.ui.main_window import MainWindow

__all__ = ["MainWindow", "create_app", "run_gui"]


def create_app(argv: list[str] | None = None) -> QApplication:
    """Return the QApplication, creating it on first use."""
    app = QApplication.instance()
    if app is None:
        # Qt 6 scales for high DPI by itself; PassThrough keeps 125%/150%
        # exact instead of rounding to 100%/200%.
        QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )
        app = QApplication(argv if argv is not None else sys.argv)
    assert isinstance(app, QApplication)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setOrganizationName(APP_ID)
    app.setStyle("Fusion")
    return app


def run_gui(initial_url: str | None = None) -> int:
    from getthatvid.config import load_settings, save_settings
    from getthatvid.core.binaries import find_binaries
    from getthatvid.instance import SingleInstance, instance_key
    from getthatvid.paths import app_paths
    from getthatvid.services.history import History
    from getthatvid.services.scheduler import Scheduler
    from getthatvid.services.store import Store
    from getthatvid.ui.controller import MainController
    from getthatvid.ui.fetch import PlaylistFetcher, VideoFetcher, default_lister, default_probe
    from getthatvid.ui.first_run import FirstRunDialog, needs_first_run
    from getthatvid.ui.history_view import HistoryModel, attach_history
    from getthatvid.ui.queue_model import QueueBridge, QueueModel, overall
    from getthatvid.ui.queue_view import attach_queue
    from getthatvid.ui.settings_dialog import SettingsController
    from getthatvid.ui.taskbar import TaskbarProgress
    from getthatvid.ui.theme import ThemeManager

    app = create_app()
    paths = app_paths().ensure()
    instance = SingleInstance(instance_key(paths.root))
    if not instance.acquire():
        instance.send(initial_url or "")
        return 0

    settings = load_settings(paths.settings_file)
    themes = ThemeManager(app, settings.theme)
    window = MainWindow()
    binaries = find_binaries(
        Path(settings.binaries_dir) if settings.binaries_dir else None, probe_versions=False
    )
    store = Store(paths.db_file)
    bridge = QueueBridge()  # scheduler events arrive on its threads
    scheduler = Scheduler(
        store,
        paths.runtime_dir,
        settings=lambda: settings,
        ytdlp_options=binaries.ytdlp_options,
        listener=bridge.post,
    )
    model = QueueModel(store)
    bridge.event.connect(model.apply)
    scheduler.start()  # interrupted downloads come back as paused
    model.reload()
    queue = attach_queue(window, model, scheduler)
    history_model = HistoryModel(store)
    history_model.reload()
    history = attach_history(
        window, history_model, History(store), enqueue=lambda spec: scheduler.add([spec])
    )
    bridge.event.connect(history.on_event)
    MainController(
        window,
        VideoFetcher(default_probe(binaries.ytdlp_options()), window),
        enqueue=lambda spec: scheduler.add([spec]),
        lister=PlaylistFetcher(default_lister(binaries.ytdlp_options()), window),
        filename_template=lambda: settings.filename_template,
    )

    def on_message(url: str) -> None:
        window.bring_to_front()
        if url:
            window.open_url(url)

    instance.message_received.connect(on_message)
    prefs = SettingsController(
        window,
        settings,
        lambda s: save_settings(s, paths.settings_file),
        apply_theme=themes.apply,
    )
    prefs.applied.connect(lambda _s: scheduler.settings_changed())
    window.show()
    if needs_first_run(settings):
        welcome = FirstRunDialog(settings, window, preview_theme=themes.apply)
        welcome.exec()  # closing it counts as "Get started" (crash reports stay off)
        prefs.apply(welcome.settings())
    queue.taskbar = TaskbarProgress(int(window.winId()))
    queue._totals(overall(model.rows))
    if initial_url:
        window.open_url(initial_url)
    try:
        return app.exec()
    finally:
        scheduler.shutdown()  # running downloads are saved as paused
        if queue.taskbar is not None:
            queue.taskbar.close()
        store.close()
        instance.close()
