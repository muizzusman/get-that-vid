"""M3.7: the Settings dialog, the first-run welcome, and applying changes."""

from pathlib import Path

import pytest
from PySide6.QtWidgets import QDialog

from getthatvid.config import (
    CollisionPolicy,
    CookieSource,
    LogLevel,
    Settings,
    Theme,
    UpdateChannel,
    UpdateMode,
    load_settings,
    save_settings,
)
from getthatvid.ui.first_run import FirstRunDialog, needs_first_run
from getthatvid.ui.main_window import MainWindow
from getthatvid.ui.settings_dialog import SettingsController, SettingsDialog, apply_to


def set_combo(box, value):
    box.setCurrentIndex(box.findData(value))


@pytest.fixture
def dialog(qtbot):
    picks = []

    def pick(_parent, caption, start):
        picks.append((caption, start))
        return "D:/Videos"

    d = SettingsDialog(Settings(), pick_folder=pick, pick_file=lambda *_: "C:/c/cookies.txt")
    qtbot.addWidget(d)
    d.picks = picks
    return d


def test_tabs_and_unchanged_result(dialog):
    names = [dialog.tabs.tabText(i) for i in range(dialog.tabs.count())]
    assert names == ["General", "Downloads", "Cookies", "Updates", "Privacy", "Advanced"]
    # crash_reports was None (not asked); the dialog's answer is an explicit "no"
    assert dialog.settings() == Settings(crash_reports=False)
    assert dialog.save_button.isEnabled()


def test_every_field_round_trips(dialog):
    set_combo(dialog.theme_combo, Theme.DARK)
    dialog.clipboard_check.setChecked(True)
    dialog.tray_check.setChecked(False)
    dialog.notify_check.setChecked(False)
    dialog.folder_field.browse.click()
    set_combo(dialog.collision_combo, CollisionPolicy.SKIP)
    dialog.parallel_spin.setValue(4)
    dialog.delay_min.setValue(1)
    dialog.delay_max.setValue(9.5)
    set_combo(dialog.cookies_combo, CookieSource.FIREFOX)
    dialog.ytdlp_update_check.setChecked(False)
    set_combo(dialog.app_update_combo, UpdateMode.AUTO)
    set_combo(dialog.channel_combo, UpdateChannel.PRERELEASE)
    dialog.crash_check.setChecked(True)
    dialog.binaries_field.edit.setText("C:/tools")
    set_combo(dialog.log_combo, LogLevel.DEBUG)
    s = dialog.settings()
    assert s.theme is Theme.DARK and s.clipboard_watch and not s.close_to_tray
    assert not s.notifications
    assert s.download_folder == str(Path("D:/Videos"))
    assert dialog.picks[0][1]  # starts in the current (default) folder
    assert s.collision_policy is CollisionPolicy.SKIP and s.parallel_downloads == 4
    assert (s.playlist_delay_min_s, s.playlist_delay_max_s) == (1.0, 9.5)
    assert s.cookies_source is CookieSource.FIREFOX
    assert not s.ytdlp_auto_update and s.app_update_mode is UpdateMode.AUTO
    assert s.update_channel is UpdateChannel.PRERELEASE
    assert s.crash_reports is True and s.binaries_dir == "C:/tools"
    assert s.log_level is LogLevel.DEBUG


def test_file_name_presets_custom_and_preview(dialog):
    assert dialog.name_combo.currentText() == "Title [id]"
    assert dialog.template_edit.isHidden()
    assert dialog.name_preview.text() == "My Video： Part 1⧸2 [dQw4w9WgXcQ].mp4"
    i = dialog.name_combo.findText("Channel - Title [id]")
    dialog.name_combo.setCurrentIndex(i)
    dialog.name_combo.activated.emit(i)
    assert dialog.settings().filename_template == "%(channel)s - %(title)s [%(id)s]"
    assert dialog.name_preview.text().startswith("Some Channel - My Video")
    custom = dialog.name_combo.count() - 1
    dialog.name_combo.setCurrentIndex(custom)
    dialog.name_combo.activated.emit(custom)
    assert not dialog.template_edit.isHidden()
    dialog.template_edit.setText("%(title)s.%(ext)s")
    assert not dialog.save_button.isEnabled()
    assert dialog.name_error.text() == "Leave out the extension; the app adds it."
    dialog.template_edit.setText("%(uploader)s/%(title)s")
    assert dialog.save_button.isEnabled() and dialog.name_preview.text().startswith("Some Channel/")
    dialog.template_edit.setText("%(title)s")  # while typing a custom one, it stays custom
    assert dialog.name_combo.currentText() == "Custom…"


def test_custom_template_opens_as_custom(qtbot):
    d = SettingsDialog(Settings(filename_template="%(id)s"))
    qtbot.addWidget(d)
    assert d.name_combo.currentText() == "Custom…" and not d.template_edit.isHidden()


def test_delay_range_and_switch(dialog):
    dialog.delay_min.setValue(10)
    dialog.delay_max.setValue(3)
    assert not dialog.save_button.isEnabled()
    assert "shortest pause" in dialog.save_button.toolTip()
    dialog.delay_check.setChecked(False)
    assert dialog.save_button.isEnabled() and not dialog.delay_row.isEnabled()


def test_cookie_file_row(dialog):
    form = dialog.cookies_file.parentWidget().layout()
    assert not form.isRowVisible(dialog.cookies_file)
    set_combo(dialog.cookies_combo, CookieSource.FILE)
    assert form.isRowVisible(dialog.cookies_file) and not dialog.save_button.isEnabled()
    dialog.cookies_file.browse.click()
    assert dialog.save_button.isEnabled()
    assert dialog.settings().cookies_file == str(Path("C:/c/cookies.txt"))


def test_update_channel_needs_updates(dialog):
    set_combo(dialog.app_update_combo, UpdateMode.OFF)
    assert not dialog.channel_combo.isEnabled()


def test_restore_defaults_keeps_crash_consent(qtbot):
    custom = Settings(theme=Theme.DARK, parallel_downloads=5, filename_template="%(id)s",
                      crash_reports=True, download_folder="D:/x")  # fmt: skip
    d = SettingsDialog(custom)
    qtbot.addWidget(d)
    d.restore_defaults()
    assert d.settings() == Settings(crash_reports=True)


def test_start_tab(qtbot):
    d = SettingsDialog(Settings(), start_tab="Cookies")
    qtbot.addWidget(d)
    assert d.tabs.tabText(d.tabs.currentIndex()) == "Cookies"


# --- applying -------------------------------------------------------------------------------


def test_apply_to_changes_the_same_object():
    live = Settings()
    holder = lambda: live  # noqa: E731  # what the scheduler keeps
    apply_to(live, Settings(parallel_downloads=5, theme=Theme.DARK))
    assert holder().parallel_downloads == 5 and holder().theme is Theme.DARK


class FakeDialog:
    def __init__(self, result, accepted=True):
        self.result, self.accepted, self.args = result, accepted, None

    def __call__(self, settings, parent, start_tab=None):
        self.args = (settings, parent, start_tab)
        return self

    def exec(self):
        return QDialog.DialogCode.Accepted if self.accepted else QDialog.DialogCode.Rejected

    def settings(self):
        return self.result


def test_controller_applies_saves_and_rethemes(qtbot, tmp_path):
    window = MainWindow()
    qtbot.addWidget(window)
    live = Settings()
    path = tmp_path / "settings.json"
    themes, applied = [], []
    fake = FakeDialog(Settings(theme=Theme.DARK, parallel_downloads=3))
    ctl = SettingsController(window, live, lambda s: save_settings(s, path),
                             apply_theme=themes.append, make_dialog=fake)  # fmt: skip
    ctl.applied.connect(applied.append)
    window.settings_button.click()
    assert fake.args[0] is live and fake.args[1] is window
    assert live.theme is Theme.DARK and live.parallel_downloads == 3
    assert themes == [Theme.DARK] and applied == [live]
    assert load_settings(path).parallel_downloads == 3
    assert window.statusBar().currentMessage() == "Settings saved"


def test_controller_cancel_changes_nothing(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    live = Settings()
    saved = []
    fake = FakeDialog(Settings(theme=Theme.DARK), accepted=False)
    ctl = SettingsController(window, live, saved.append, make_dialog=fake)
    assert not ctl.open()
    assert live == Settings() and saved == []


def test_controller_messages(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    ctl = SettingsController(window, Settings(), lambda s: False)
    ctl.apply(Settings())
    assert "couldn't be saved" in window.statusBar().currentMessage()
    ctl.save = lambda s: True
    ctl.apply(Settings(binaries_dir="C:/tools"))
    assert "Restart the app" in window.statusBar().currentMessage()


def test_ctrl_comma_opens_settings(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    assert window.shortcuts["settings"].key().toString() == "Ctrl+,"


# --- first run ------------------------------------------------------------------------------


def test_first_run_only_until_crash_reports_are_answered():
    assert needs_first_run(Settings())
    assert not needs_first_run(Settings(crash_reports=False))
    assert not needs_first_run(Settings(crash_reports=True))


def test_first_run_choices(qtbot):
    previews = []
    d = FirstRunDialog(Settings(), preview_theme=previews.append,
                       pick_folder=lambda *_: "E:/Clips")  # fmt: skip
    qtbot.addWidget(d)
    assert not d.crash_check.isChecked()  # opt-in
    assert d.settings().crash_reports is False  # closing it answers "no"
    d.theme_buttons[Theme.DARK].setChecked(True)
    assert previews == [Theme.DARK]
    d.folder_field.browse.click()
    d.clipboard_check.setChecked(True)
    d.crash_check.setChecked(True)
    s = d.settings()
    assert s.theme is Theme.DARK and s.download_folder == str(Path("E:/Clips"))
    assert s.clipboard_watch and s.crash_reports is True
    assert s.parallel_downloads == Settings().parallel_downloads  # the rest untouched
