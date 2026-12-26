"""M7.1: checking for a new yt-dlp in the background, and Settings > Updates."""

import threading

import pytest

from getthatvid.config import EngineChannel, Settings
from getthatvid.core.ytdlp_runtime import Engine
from getthatvid.services.ytdlp_updater import Outcome, Result
from getthatvid.ui.engine_updates import EngineUpdates, describe
from getthatvid.ui.settings_dialog import SettingsDialog


class FakeUpdater:
    root = None

    def __init__(self):
        self.calls = []
        self.is_due = True
        self.result = Result(Outcome.UPDATED, "2099.1.1")
        self.hold = threading.Event()
        self.hold.set()
        self.previous = "2026.12.06"

    def due(self, channel):
        return self.is_due

    def update(self, channel, cancel, *, manual=False):
        self.hold.wait(5)
        self.calls.append((channel, manual))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    def go_back(self):
        self.calls.append("back")

    def previous_version(self):
        return self.previous


@pytest.fixture
def updater():
    return FakeUpdater()


@pytest.fixture
def engine(qtbot, updater):
    e = EngineUpdates(updater, lambda: e.test_settings, activate=lambda *_: Engine("2099.1.1", "1"))
    e.test_settings = Settings()
    yield e
    e.stop()


def test_checks_when_due(qtbot, engine, updater):
    with qtbot.waitSignal(engine.finished) as done:
        engine.check_if_due()
        assert engine.busy
        engine.check_if_due()  # already running: ignored
    assert done.args[0].version == "2099.1.1" and not engine.busy
    assert updater.calls == [(EngineChannel.STABLE, False)]
    updater.is_due = False
    engine.check_if_due()
    assert not engine.busy


def test_turned_off_means_no_checks_by_itself(qtbot, engine, updater):
    engine.test_settings.ytdlp_auto_update = False
    engine.check_if_due()
    assert not engine.busy
    with qtbot.waitSignal(engine.finished):
        engine.check_now(EngineChannel.NIGHTLY)  # asked for: always
    assert updater.calls == [(EngineChannel.NIGHTLY, True)]


def test_a_bug_in_the_updater_does_not_get_stuck(qtbot, engine, updater):
    updater.result = RuntimeError("bug")
    with qtbot.waitSignal(engine.finished) as done:
        engine.check_if_due()
    assert done.args[0].outcome is Outcome.FAILED and not engine.busy


def test_stop_during_a_check(qtbot, engine, updater):
    updater.hold.clear()
    engine.check_now(EngineChannel.STABLE)
    updater.hold.set()
    engine.stop()
    engine.check_now(EngineChannel.STABLE)  # closing: nothing new starts
    assert len(updater.calls) == 1


def test_every_outcome_has_words():
    for outcome in Outcome:
        assert describe(Result(outcome, "1")) or outcome is Outcome.CANCELLED


def test_settings_check_now_and_go_back(qtbot, engine, updater):
    dialog = SettingsDialog(Settings(), engine=engine)
    qtbot.addWidget(dialog)
    assert dialog.engine_status.text().startswith("Version ")
    dialog.engine_channel_combo.setCurrentIndex(
        dialog.engine_channel_combo.findData(EngineChannel.NIGHTLY)
    )
    updater.hold.clear()
    with qtbot.waitSignal(engine.finished):
        dialog.engine_check_button.click()
        assert not dialog.engine_check_button.isEnabled()
        assert "Checking" in dialog.engine_status.text()
        updater.hold.set()
    assert updater.calls == [(EngineChannel.NIGHTLY, True)]
    assert dialog.engine_status.text() == "Now using version 2099.1.1."
    assert dialog.settings().ytdlp_channel is EngineChannel.NIGHTLY

    assert dialog.engine_back_button.text() == "Go back to 2026.12.06"
    updater.previous = None
    with qtbot.waitSignal(engine.finished):
        dialog.engine_back_button.click()
    assert updater.calls[-1] == "back"
    assert dialog.engine_back_button.isHidden()


def test_settings_without_the_updater(qtbot):
    dialog = SettingsDialog(Settings())
    qtbot.addWidget(dialog)
    assert dialog.settings().ytdlp_channel is EngineChannel.STABLE
