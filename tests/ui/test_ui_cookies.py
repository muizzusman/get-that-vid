"""M4.3: Settings > Cookies."""

import pytest

from getthatvid.config import CookieSource, Settings
from getthatvid.core.cookies import CookieCheck
from getthatvid.core.errors import classify
from getthatvid.ui.settings_dialog import SettingsDialog


def set_combo(box, data):
    box.setCurrentIndex(box.findData(data))


@pytest.fixture
def cookies_dialog(qtbot):
    calls = []

    def fake_check(source, file):
        calls.append((source, file))
        if source is CookieSource.EDGE:
            return CookieCheck(error=classify("Failed to decrypt with DPAPI."))
        return CookieCheck(youtube_cookies=12, signed_in=True)

    d = SettingsDialog(
        Settings(), pick_file=lambda *_: "C:/c/cookies.txt", check_cookies=fake_check
    )
    qtbot.addWidget(d)
    d.calls = calls
    return d


def test_check_button_only_when_there_is_something_to_check(cookies_dialog):
    d = cookies_dialog
    assert not d.cookies_check_button.isEnabled()  # "Don't use cookies"
    set_combo(d.cookies_combo, CookieSource.FILE)
    assert not d.cookies_check_button.isEnabled()  # no file yet
    d.cookies_file.browse.click()
    assert d.cookies_check_button.isEnabled()
    set_combo(d.cookies_combo, CookieSource.FIREFOX)
    assert d.cookies_check_button.isEnabled()


def test_chromium_note(cookies_dialog):
    d = cookies_dialog
    for source, shown in ((CookieSource.FIREFOX, False), (CookieSource.CHROME, True),
                          (CookieSource.EDGE, True), (CookieSource.BRAVE, True),
                          (CookieSource.FILE, False)):  # fmt: skip
        set_combo(d.cookies_combo, source)
        assert d.cookies_note.isHidden() is not shown, source


def test_check_shows_the_result_and_clears_on_change(cookies_dialog, qtbot):
    d = cookies_dialog
    set_combo(d.cookies_combo, CookieSource.FIREFOX)
    d.check_cookies()
    qtbot.waitUntil(lambda: "sign-in" in d.cookies_result.text())
    assert d.calls == [(CookieSource.FIREFOX, "")]
    assert d.cookies_result.property("role") == ""
    assert d.cookies_check_button.isEnabled()

    set_combo(d.cookies_combo, CookieSource.EDGE)
    assert d.cookies_result.isHidden()  # old answer gone
    d.check_cookies()
    qtbot.waitUntil(lambda: "locked" in d.cookies_result.text())
    assert d.cookies_result.property("role") == "error"
    assert "Firefox" in d.cookies_result.text()  # the guidance
    assert d.cookies_note.isHidden()  # not said twice


def test_stale_check_result_is_ignored(cookies_dialog, qtbot):
    d = cookies_dialog
    set_combo(d.cookies_combo, CookieSource.FIREFOX)
    d.check_cookies()
    set_combo(d.cookies_combo, CookieSource.CHROME)  # changed before the answer came
    qtbot.wait(200)
    assert d.cookies_result.isHidden()
