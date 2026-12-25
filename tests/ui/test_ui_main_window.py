"""M3.1: the main window, the themes and the single-instance lock."""

import subprocess
import sys
from dataclasses import fields

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication, QPalette
from PySide6.QtWidgets import QLabel, QPushButton

from getthatvid.config import Theme
from getthatvid.core.urls import UrlKind
from getthatvid.instance import SingleInstance, instance_key
from getthatvid.paths import app_paths
from getthatvid.ui.main_window import ADVANCED, SIMPLE, MainWindow
from getthatvid.ui.theme import DARK, LIGHT, ThemeManager, _contrast, stylesheet


@pytest.fixture
def app(qapp):
    from getthatvid.app import create_app

    return create_app()


@pytest.fixture
def window(qtbot, app):
    w = MainWindow()
    qtbot.addWidget(w)
    w.show()
    qtbot.waitExposed(w)
    w.activateWindow()
    qtbot.waitUntil(w.isActiveWindow)  # shortcuts fire in the active window only
    return w


# --- theme -------------------------------------------------------------------------------


@pytest.mark.parametrize("tokens", [LIGHT, DARK], ids=["light", "dark"])
def test_stylesheet_uses_every_token_and_leaves_none_unfilled(tokens):
    qss = stylesheet(tokens)
    assert "@" not in qss
    used = {f.name for f in fields(tokens) if getattr(tokens, f.name) in qss}
    assert used >= {"bg", "surface", "text", "text_muted", "accent", "on_accent", "danger"}


@pytest.mark.parametrize("t", [LIGHT, DARK], ids=["light", "dark"])
def test_colours_are_readable(t):
    """WCAG AA: 4.5:1 for text, 3:1 for borders of focused/primary controls."""
    pairs = [(t.text, t.bg), (t.text, t.surface), (t.text, t.surface_alt),
             (t.text_muted, t.bg), (t.text_muted, t.surface), (t.on_accent, t.accent),
             (t.on_accent, t.accent_hover), (t.danger, t.bg), (t.text, t.selection)]  # fmt: skip
    for fg, bg in pairs:
        assert _contrast(fg, bg) >= 4.5, (fg, bg)
    assert _contrast(t.accent, t.surface) >= 3


def test_theme_manager_applies_and_switches(app):
    tm = ThemeManager(app, Theme.LIGHT)
    window_colour = lambda: app.palette().color(QPalette.ColorRole.Window).name()  # noqa: E731
    assert not tm.is_dark and window_colour() == LIGHT.bg
    changes = []
    tm.changed.connect(changes.append)
    tm.apply(Theme.DARK)
    assert tm.is_dark and window_colour() == DARK.bg and changes == [True]
    assert DARK.surface in app.styleSheet()
    tm.apply(Theme.LIGHT)


def test_system_theme_follows_windows_only_when_chosen(app):
    tm = ThemeManager(app, Theme.SYSTEM)
    tm._system_changed(Qt.ColorScheme.Dark)
    assert tm.is_dark
    tm._system_changed(Qt.ColorScheme.Light)
    assert not tm.is_dark
    tm.apply(Theme.DARK)  # an explicit choice ignores Windows
    tm._system_changed(Qt.ColorScheme.Light)
    assert tm.is_dark
    tm.apply(Theme.LIGHT)


# --- layout -------------------------------------------------------------------------------


def test_window_has_every_area(window):
    assert window.windowTitle() == "Get That Vid"
    assert window.url_bar.placeholderText().startswith("Paste a YouTube link")
    assert window.preview_card.property("area") == "preview"
    assert window.options_card.property("area") == "options"
    assert [window.jobs_tabs.tabText(i) for i in range(2)] == ["Queue", "History"]
    assert window.findChild(QLabel, "appTitle").text() == "Get That Vid"
    assert window.activity_label.text() == "Idle"
    assert window.get_button.property("role") == "primary"


def test_minimum_size_fits_a_small_laptop_at_150_percent(window):
    # 1366x768 at 150% is about 910x512 logical pixels, minus the taskbar.
    assert window.minimumWidth() <= 900 and window.minimumHeight() <= 480
    window.resize(window.minimumSize())
    assert window.minimumSizeHint().height() <= 480


def test_simple_and_advanced_switch(window, qtbot):
    assert window.mode == SIMPLE and window.options_stack.currentIndex() == SIMPLE
    qtbot.mouseClick(window.mode_group.button(ADVANCED), Qt.MouseButton.LeftButton)
    assert window.mode == ADVANCED and window.options_stack.currentIndex() == ADVANCED


def test_later_milestones_can_fill_the_areas(window):
    simple, advanced, queue, history, preview = (QLabel(n) for n in "SAQHP")
    window.set_options_widgets(simple, advanced)
    window.set_queue_widget(queue)
    window.set_history_widget(history)
    window.set_preview_widget(preview)
    assert window.options_stack.widget(SIMPLE) is simple
    assert window.options_stack.widget(ADVANCED) is advanced
    assert window.jobs_tabs.widget(0) is queue and window.jobs_tabs.tabText(0) == "Queue"
    assert window.jobs_tabs.widget(1) is history and window.jobs_tabs.tabText(1) == "History"
    assert window.preview_card.layout().itemAt(0).widget() is preview


def test_activity_text(window):
    window.set_activity(2, 3)
    assert window.activity_label.text() == "2 downloading · 3 queued"
    window.set_activity(0, 4)
    assert window.activity_label.text() == "4 queued"


# --- links --------------------------------------------------------------------------------


def test_enter_submits_a_valid_link(window, qtbot):
    window.url_bar.setText("https://youtu.be/dQw4w9WgXcQ?t=42")
    with qtbot.waitSignal(window.url_submitted) as sig:
        qtbot.keyClick(window.url_bar, Qt.Key.Key_Return)
    url = sig.args[0]
    assert url.kind is UrlKind.VIDEO and url.video_id == "dQw4w9WgXcQ" and url.start_time == 42
    assert window.url_error.isHidden()


def test_bad_link_shows_why_and_editing_clears_it(window, qtbot):
    with qtbot.assertNotEmitted(window.url_submitted):
        window.open_url("https://vimeo.com/123")
    assert not window.url_error.isHidden()
    assert "only downloads from YouTube" in window.url_error.text()
    assert window.url_bar.property("invalid") == "true"
    qtbot.keyClick(window.url_bar, Qt.Key.Key_Backspace)
    assert window.url_error.isHidden() and window.url_bar.property("invalid") == "false"


def test_empty_link(window):
    assert window.submit_url() is None
    assert "Paste a YouTube link first" in window.url_error.text()


def test_paste_button_uses_the_clipboard(window, qtbot):
    QGuiApplication.clipboard().setText("  https://www.youtube.com/playlist?list=PLabc123  ")
    with qtbot.waitSignal(window.url_submitted) as sig:
        qtbot.mouseClick(window.paste_button, Qt.MouseButton.LeftButton)
    assert sig.args[0].kind is UrlKind.PLAYLIST
    assert window.url_bar.text() == "https://www.youtube.com/playlist?list=PLabc123"


def test_paste_with_empty_clipboard(window):
    QGuiApplication.clipboard().setText("")
    assert window.paste_link() is None
    assert "clipboard is empty" in window.url_error.text()


# --- shortcuts ----------------------------------------------------------------------------


def test_ctrl_v_outside_text_boxes_adds_the_copied_link(window, qtbot):
    QGuiApplication.clipboard().setText("https://youtu.be/dQw4w9WgXcQ")
    window.get_button.setFocus()
    with qtbot.waitSignal(window.url_submitted):
        qtbot.keyClick(window.get_button, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)


def test_ctrl_v_inside_the_url_bar_is_a_normal_paste(window, qtbot):
    QGuiApplication.clipboard().setText("dQw4w9WgXcQ")
    window.url_bar.setFocus()
    with qtbot.assertNotEmitted(window.url_submitted):
        qtbot.keyClick(window.url_bar, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
    assert window.url_bar.text() == "dQw4w9WgXcQ"


def test_ctrl_l_focuses_and_selects_the_url_bar(window, qtbot):
    window.url_bar.setText("abc")
    window.get_button.setFocus()
    qtbot.keyClick(window.get_button, Qt.Key.Key_L, Qt.KeyboardModifier.ControlModifier)
    assert window.url_bar.hasFocus() and window.url_bar.selectedText() == "abc"


def test_del_and_space_act_in_the_jobs_area(window, qtbot):
    tabs = window.jobs_tabs
    tabs.setFocus()
    with qtbot.waitSignal(window.remove_requested):
        qtbot.keyClick(tabs, Qt.Key.Key_Delete)
    with qtbot.waitSignal(window.pause_toggle_requested):
        qtbot.keyClick(tabs, Qt.Key.Key_Space)


def test_space_still_presses_buttons_elsewhere(window, qtbot):
    advanced = window.mode_group.button(ADVANCED)
    assert isinstance(advanced, QPushButton)
    advanced.setFocus()
    with qtbot.assertNotEmitted(window.pause_toggle_requested):
        qtbot.keyClick(advanced, Qt.Key.Key_Space)
    assert window.mode == ADVANCED


def test_del_and_space_in_the_url_bar_edit_text(window, qtbot):
    window.url_bar.setText("ab")
    window.url_bar.setFocus()
    window.url_bar.home(False)
    with qtbot.assertNotEmitted(window.remove_requested):
        qtbot.keyClick(window.url_bar, Qt.Key.Key_Delete)
    with qtbot.assertNotEmitted(window.pause_toggle_requested):
        qtbot.keyClick(window.url_bar, Qt.Key.Key_Space)
    assert window.url_bar.text() == " b"


# --- single instance ----------------------------------------------------------------------


def test_instance_key_is_per_folder(tmp_path):
    a, b = instance_key(tmp_path / "a"), instance_key(tmp_path / "b")
    assert a != b and a.startswith("GetThatVid-")
    assert instance_key(tmp_path / "A") == a  # Windows paths ignore case


_SENDER = """
import sys
from PySide6.QtCore import QCoreApplication
from getthatvid.instance import SingleInstance
app = QCoreApplication([])
second = SingleInstance(sys.argv[1])
assert not second.acquire(), "second copy got the lock"
sys.exit(0 if second.send(sys.argv[2], timeout_s=10) else 3)
"""


def _send_from_child(key: str, message: str) -> subprocess.Popen:
    """Send as a real second copy does: from another process. (A pipe write
    completes only once the first copy reads it, in this test's event loop.)"""
    return subprocess.Popen(
        [sys.executable, "-c", _SENDER, key, message],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def test_second_copy_hands_its_url_to_the_first(app, qtbot, tmp_path):
    key = instance_key(tmp_path)
    first = SingleInstance(key)
    assert first.acquire() and first.is_primary
    try:
        assert not SingleInstance(key).acquire()
        for message in ("https://youtu.be/dQw4w9WgXcQ", ""):  # "" = "just show yourself"
            with qtbot.waitSignal(first.message_received, timeout=20_000) as sig:
                proc = _send_from_child(key, message)
            assert proc.wait(20) == 0, proc.stderr.read()
            assert sig.args == [message]
    finally:
        first.close()
    third = SingleInstance(key)
    assert third.acquire()  # released on close (and by Windows if the app dies)
    third.close()


def test_send_gives_up_when_nobody_listens(app, tmp_path):
    lonely = SingleInstance(instance_key(tmp_path / "nobody"))
    assert not lonely.send("x", timeout_s=0.3)


def test_second_launch_from_the_command_line(app, qtbot, isolated_app_home):
    """``getthatvid <url>`` while the app runs: the new process hands the URL
    over and exits at once, without opening a window."""
    first = SingleInstance(instance_key(app_paths().root))
    assert first.acquire()
    try:
        with qtbot.waitSignal(first.message_received, timeout=20_000) as sig:
            proc = subprocess.Popen(
                [sys.executable, "-m", "getthatvid", "https://youtu.be/dQw4w9WgXcQ"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        assert proc.wait(20) == 0, proc.stderr.read()
        assert sig.args == ["https://youtu.be/dQw4w9WgXcQ"]
    finally:
        first.close()
