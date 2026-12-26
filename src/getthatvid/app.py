"""Qt application bootstrap (sweep_01.md M3.1).

``run_gui`` makes sure only one copy runs per user: a second launch hands its
URL to the first copy and exits. The first copy applies the theme from the
settings and shows the main window.
"""

from __future__ import annotations

import atexit
import logging
import sys
from pathlib import Path
from typing import Any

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


def quit_running() -> int:
    """``--quit``: close the running copy. Returns 0 once it is gone (M6.3)."""
    from PySide6.QtCore import QCoreApplication

    from getthatvid.instance import SingleInstance, instance_key
    from getthatvid.paths import app_paths

    app = QCoreApplication.instance() or QCoreApplication(sys.argv[:1])
    assert app is not None
    return 0 if SingleInstance(instance_key(app_paths().root)).quit_running() else 1


def run_gui(initial_url: str | None = None) -> int:
    from PySide6 import __version__ as qt_version
    from PySide6.QtWidgets import QSystemTrayIcon

    from getthatvid.config import load_settings, save_settings
    from getthatvid.core import ytdlp_runtime
    from getthatvid.core.binaries import find_binaries
    from getthatvid.core.cookies import cookie_options
    from getthatvid.core.urls import YouTubeUrl
    from getthatvid.instance import QUIT, SingleInstance, instance_key
    from getthatvid.paths import app_paths
    from getthatvid.services.applog import JobLogs, set_level, setup_logging, startup_fields
    from getthatvid.services.crashlog import install_crash_logging
    from getthatvid.services.history import History
    from getthatvid.services.scheduler import Scheduler
    from getthatvid.services.store import JobState, Store
    from getthatvid.services.telemetry import CrashReporter
    from getthatvid.services.ytdlp_updater import Updater
    from getthatvid.ui.clipboard import ClipboardWatcher, LinkToast
    from getthatvid.ui.controller import MainController
    from getthatvid.ui.engine_updates import EngineUpdates
    from getthatvid.ui.fetch import PlaylistFetcher, VideoFetcher, default_lister, default_probe
    from getthatvid.ui.first_run import FirstRunDialog, needs_first_run
    from getthatvid.ui.history_view import HistoryModel, attach_history
    from getthatvid.ui.log_viewer import LogController
    from getthatvid.ui.qt_log import install_qt_log
    from getthatvid.ui.queue_model import QueueBridge, QueueModel, overall
    from getthatvid.ui.queue_view import attach_queue
    from getthatvid.ui.settings_dialog import SettingsController
    from getthatvid.ui.taskbar import TaskbarProgress
    from getthatvid.ui.theme import ThemeManager
    from getthatvid.ui.tray import DownloadNotifier, Tray, app_icon

    app = create_app()
    paths = app_paths().ensure()
    instance = SingleInstance(instance_key(paths.root))
    if not instance.acquire():
        instance.send(initial_url or "")
        return 0

    settings = load_settings(paths.settings_file)
    memory_log = setup_logging(paths.logs_dir, settings.log_level)
    ytdlp_runtime.activate()  # an updated yt-dlp, before anything loads it (M7.1)
    logging.getLogger("getthatvid").info(
        "%s %s starting", APP_NAME, __version__, extra={"fields": startup_fields(qt_version)}
    )
    reporter = CrashReporter(qt_version=qt_version)  # sends nothing without consent (M5.2)
    reporter.set_enabled(settings.crash_reports)
    atexit.register(reporter.close)  # also after a crash during startup
    crashes = install_crash_logging(paths.logs_dir, on_crash=reporter.report_exception)
    reporter.report_previous_crash(crashes.previous_crash)
    install_qt_log()
    app.setWindowIcon(app_icon())
    themes = ThemeManager(app, settings.theme)
    window = MainWindow()
    binaries = find_binaries(
        Path(settings.binaries_dir) if settings.binaries_dir else None, probe_versions=False
    )

    def ytdlp_options() -> dict[str, Any]:
        """Programs plus the cookie source, read fresh for every download and lookup."""
        return {
            **binaries.ytdlp_options(),
            **cookie_options(settings.cookies_source, settings.cookies_file),
        }

    store = Store(paths.db_file)

    def describe_job(job_id: int) -> dict[str, Any]:
        """The fields every app log line about a job carries (M5.1)."""
        job = store.get_job(job_id)
        if job is None:
            return {}
        return {"video": job.spec.video_id, "playlist": job.spec.playlist_id}

    job_logs = JobLogs(describe=describe_job)
    bridge = QueueBridge()  # scheduler events arrive on its threads
    scheduler = Scheduler(
        store,
        paths.runtime_dir,
        settings=lambda: settings,
        ytdlp_options=ytdlp_options,
        listener=bridge.post,
    )
    model = QueueModel(store)
    bridge.event.connect(model.apply)
    bridge.event.connect(job_logs.on_event)

    def report_failed_job(job_id: int, kind: str, data: dict[str, Any]) -> None:
        if not reporter.active or kind != "state" or data.get("state") != JobState.FAILED:
            return
        job = store.get_job(job_id)
        private = (
            (job.spec.title, job.spec.video_id, job.spec.playlist_id, job.spec.playlist_title)
            if job is not None
            else ()
        )
        reporter.report_error(data.get("error"), "download", private)

    bridge.event.connect(report_failed_job)

    def diagnostics() -> str:
        from getthatvid.diagnose import collect
        from getthatvid.services.applog import diagnostics_report

        rows, problems = collect()  # probes the program versions too
        return diagnostics_report(rows, problems, settings.to_dict(), memory_log.lines())

    logs = LogController(
        window,
        memory_log,
        job_logs,
        diagnostics=diagnostics,
        logs_dir=paths.logs_dir,
        rows=model.get,
    )
    scheduler.start()  # interrupted downloads come back as paused
    model.reload()
    queue = attach_queue(window, model, scheduler, show_log=logs.show_job_log)
    queue.removed.connect(logs.forget)
    history_model = HistoryModel(store)
    history_model.reload()
    history = attach_history(
        window, history_model, History(store), enqueue=lambda spec: scheduler.add([spec])
    )
    bridge.event.connect(history.on_event)
    videos = VideoFetcher(default_probe(ytdlp_options), window)
    playlists = PlaylistFetcher(default_lister(ytdlp_options), window)
    videos.failed.connect(lambda _token, error: reporter.report_error(error, "lookup"))
    playlists.failed.connect(lambda _token, error: reporter.report_error(error, "lookup"))
    MainController(
        window,
        videos,
        enqueue=lambda spec: scheduler.add([spec]),
        lister=playlists,
        filename_template=lambda: settings.filename_template,
        link_probe=default_probe(ytdlp_options),  # several dropped links
        download_dir=settings.download_dir,  # free space check (M4.5)
    )

    # Tray, notifications and the clipboard (M3.8)
    tray = None
    if QSystemTrayIcon.isSystemTrayAvailable():
        tray = Tray(
            window,
            quit_app=app.quit,
            pause_all=scheduler.pause_all,
            resume_all=scheduler.resume_all,
        )
        window.close_to_tray = lambda: settings.close_to_tray

        def show_queue() -> None:
            tray.show_window()
            window.jobs_tabs.setCurrentIndex(0)

        notifier = DownloadNotifier(
            tray,
            model,
            enabled=lambda: settings.notifications,
            in_view=lambda: window.isVisible() and window.isActiveWindow(),
            show_queue=show_queue,
        )
        bridge.event.connect(notifier.on_event)  # after model.apply: rows are current
    toast = LinkToast(window)
    toast.add_requested.connect(lambda url: window.open_url(url.canonical_url))
    watcher = ClipboardWatcher(
        app.clipboard(),
        lambda: settings.clipboard_watch,
        current_url=window.url_bar.text,
        parent=window,
    )

    def link_copied(url: YouTubeUrl) -> None:
        if tray is not None and not (window.isVisible() and window.isActiveWindow()):
            tray.notify(
                "YouTube link copied",
                "Click here to add it.",
                lambda: (tray.show_window(), window.open_url(url.canonical_url)),
            )
        else:
            toast.show_link(url)

    watcher.link_copied.connect(link_copied)

    def on_message(url: str) -> None:
        if url == QUIT:
            window.quitting = True  # close for real, not to the tray
            app.quit()
            # Qt ignores quit() until app.exec() runs, which is after the welcome dialog.
            if (dialog := app.activeModalWidget()) is not None:
                dialog.close()
            return
        window.bring_to_front()
        if url:
            window.open_url(url)

    instance.message_received.connect(on_message)
    engine = EngineUpdates(
        Updater(ytdlp_runtime.engine_root()), settings=lambda: settings, parent=window
    )
    prefs = SettingsController(
        window,
        settings,
        lambda s: save_settings(s, paths.settings_file),
        apply_theme=themes.apply,
        dialog_kw={
            "show_log": logs.show_app_log,
            "copy_diagnostics": logs.copy_diagnostics,
            "engine": engine,
        },
    )
    prefs.applied.connect(lambda _s: scheduler.settings_changed())
    prefs.applied.connect(lambda _s: engine.check_if_due())  # the channel may have changed
    prefs.applied.connect(lambda s: set_level(s.log_level))
    prefs.applied.connect(lambda s: reporter.set_enabled(s.crash_reports))
    window.show()
    if needs_first_run(settings):
        welcome = FirstRunDialog(settings, window, preview_theme=themes.apply)
        welcome.exec()  # closing it counts as "Get started" (crash reports stay off)
        if not window.quitting:
            prefs.apply(welcome.settings())
    queue.taskbar = TaskbarProgress(int(window.winId()))
    queue._totals(overall(model.rows))
    if initial_url:
        window.open_url(initial_url)
    engine.start()
    try:
        # Asked to quit during the welcome dialog: only that dialog's loop has ended.
        return 0 if window.quitting else app.exec()
    finally:
        scheduler.shutdown()  # running downloads are saved as paused
        engine.stop()
        if tray is not None:
            tray.hide()
        if queue.taskbar is not None:
            queue.taskbar.close()
        store.close()
        instance.close()
