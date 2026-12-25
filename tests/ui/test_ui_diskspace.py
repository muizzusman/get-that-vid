"""M4.5: the free space warning in the options panel."""

import pytest

from getthatvid.core import diskspace
from test_ui_options import ui  # noqa: F401  (the ui fixture)

GB = 1024**3


@pytest.fixture
def space(ui, tmp_path, monkeypatch):  # noqa: F811
    state = {"free": 10 * GB, "asked": [], "answer": True}
    monkeypatch.setattr(diskspace, "free_bytes", lambda folder: state["free"])
    ui.panel.download_dir = lambda: tmp_path
    ui.panel.confirm_space = lambda message: state["asked"].append(message) or state["answer"]
    ui.show()
    return state


def _size(u) -> float:
    u.panel.refresh()
    size = u.panel.current_plan.size_bytes
    assert size, "the fixture video should have file sizes"
    return size


def test_enough_space_says_nothing(ui, space):  # noqa: F811
    _size(ui)
    assert ui.footer.space_warning.isHidden()
    ui.footer.download_button.click()
    assert space["asked"] == [] and not ui.queued[0].skip_space_check


def test_too_little_space_warns_and_asks(ui, space):  # noqa: F811
    space["free"] = int(_size(ui) / 2)
    ui.panel.refresh()
    assert not ui.footer.space_warning.isHidden()
    assert ui.footer.space_warning.text().startswith("Not enough free space")
    assert ui.footer.download_button.isEnabled()  # a warning, not a block
    space["answer"] = False
    ui.footer.download_button.click()
    assert len(space["asked"]) == 1 and ui.queued == []
    space["answer"] = True
    ui.footer.download_button.click()
    assert ui.queued[0].skip_space_check


def test_a_smaller_choice_clears_the_warning(ui, space):  # noqa: F811
    space["free"] = int(_size(ui) / 2)
    ui.panel.refresh()
    assert not ui.footer.space_warning.isHidden()
    space["free"] = 10**15
    ui.panel.refresh()
    assert ui.footer.space_warning.isHidden()


def test_no_check_without_a_folder(ui):  # noqa: F811
    ui.show()
    ui.panel.refresh()
    assert ui.panel.space is None and ui.footer.space_warning.isHidden()
