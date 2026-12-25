"""The whole app: ``run_gui`` puts every part together (M5.3).

It runs in its own process, because it installs crash hooks, a tray icon and
the single-instance lock.
"""

import json
import os
import subprocess
import sys

import getthatvid

RUN = """
import sys
from PySide6.QtCore import QTimer
from getthatvid.app import create_app, run_gui
from getthatvid.ui.first_run import FirstRunDialog

app = create_app([])
seen = []

def look():
    for w in app.topLevelWidgets():
        if w.isVisible():
            seen.append(type(w).__name__)
            if isinstance(w, FirstRunDialog):
                QTimer.singleShot(300, look)  # the main window is behind it
                w.accept()
                return
    print(",".join(seen))
    app.quit()

QTimer.singleShot(300, look)
code = run_gui()
print("sentry" if "sentry_sdk" in sys.modules else "no sentry")
sys.exit(code)
"""


def _start(home):
    # A DSN, to show that it alone turns nothing on. Nothing listens there.
    env = {**os.environ, "GETTHATVID_SENTRY_DSN": "http://key@127.0.0.1:9/1"}
    result = subprocess.run(
        [sys.executable, "-c", RUN], capture_output=True, text=True, timeout=60, env=env
    )
    assert result.returncode == 0, result.stderr
    log = (home / "logs" / "app.log").read_text(encoding="utf-8")
    assert "Unhandled error" not in log and " ERROR " not in log, log
    assert (home / "logs" / "crash.log").read_text(encoding="utf-8") == ""
    return result.stdout.split("\n")[:2], log


def test_main_window_opens(qtbot):
    from getthatvid.app import MainWindow, create_app

    app = create_app()
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)

    assert window.windowTitle() == "Get That Vid"
    assert app.applicationVersion() == getthatvid.__version__


def test_the_app_starts_and_quits_cleanly(isolated_app_home):
    isolated_app_home.mkdir(parents=True)
    settings = isolated_app_home / "settings.json"
    settings.write_text(json.dumps({"crash_reports": False}), encoding="utf-8")
    (windows, sentry), log = _start(isolated_app_home)
    assert windows == "MainWindow"
    assert sentry == "no sentry"
    assert f"starting  [version={getthatvid.__version__}" in log
    assert (isolated_app_home / "getthatvid.db").exists()


def test_first_run_asks_once_and_crash_reports_stay_off(isolated_app_home):
    (windows, sentry), _ = _start(isolated_app_home)
    assert "FirstRunDialog" in windows and "MainWindow" in windows
    assert sentry == "no sentry"
    saved = json.loads((isolated_app_home / "settings.json").read_text(encoding="utf-8"))
    assert saved["crash_reports"] is False
    (windows, _), _ = _start(isolated_app_home)
    assert windows == "MainWindow"
