"""M7.1: finding, checking and choosing yt-dlp versions, with tiny fake wheels.
Real yt-dlp copies are in tests/integration/test_ytdlp_update.py."""

import json
import sys
import threading

import pytest

from getthatvid import __version__
from getthatvid.config import EngineChannel
from getthatvid.core import ytdlp_runtime as runtime
from getthatvid.core.ytdlp_runtime import Engine, State, load_state, save_state, version_key
from getthatvid.services import ytdlp_updater
from getthatvid.services.ytdlp_updater import CHECK_EVERY_S, HealthTimeout, Outcome, Updater, wheels
from localpypi import LocalPyPI, make_wheel

STABLE, NIGHTLY = EngineChannel.STABLE, EngineChannel.NIGHTLY
OWN = "2026.12.06"  # the version that "came with the app" here
EJS = "Requires-Dist: yt-dlp-ejs==0.8.0; extra == 'default'\n"


@pytest.fixture
def pypi():
    server = LocalPyPI()
    for version in ("0.7.0", "0.8.0", "0.9.0"):
        server.add("yt_dlp_ejs", version, make_wheel("yt_dlp_ejs", version,
                                                     {"yt_dlp_ejs/__init__.py": b""}))  # fmt: skip
    yield server
    server.close()


def release(pypi, version, **fields):
    files = {"yt_dlp/__init__.py": f"v = {version!r}".encode(), "yt_dlp/a/b.py": b"1"}
    pypi.add("yt_dlp", version, make_wheel("yt_dlp", version, files, EJS), **fields)


class Setup:
    def __init__(self, root, pypi):
        self.root, self.pypi = root, pypi
        self.now = 1_000_000.0
        self.problem = None
        self.checked = []
        self.updater = Updater(root, index_url=pypi.url, check=self.check, clock=lambda: self.now)

    def check(self, folder, cancel):
        assert load_state(self.root).current != folder.name or runtime.problem_with(folder)
        assert runtime.damage(folder) is None
        self.checked.append(folder.name)
        if isinstance(self.problem, Exception):
            raise self.problem
        return self.problem

    def update(self, channel=STABLE, **kw):
        return self.updater.update(channel, **kw)

    @property
    def state(self):
        return load_state(self.root)


@pytest.fixture
def setup(tmp_path, pypi, monkeypatch):
    s = Setup(tmp_path / "yt-dlp", pypi)

    def active():
        state = s.state
        for version in (state.current, state.previous):
            if version and runtime.problem_with(s.root / version) is None:
                return Engine(version, "0.8.0", s.root / version)
        return Engine(OWN, "0.8.0")

    monkeypatch.setattr(runtime, "active", active)
    monkeypatch.setattr(runtime, "built_in", lambda: Engine(OWN, "0.8.0"))
    return s


# --- versions ---------------------------------------------------------------------------


def test_versions_are_ordered():
    order = ["2025.1.1", "2026.12.6", "2026.12.6.3813.dev0", "2026.12.12",
             "2026.12.12.235104.dev0", "2026.12.13.232732.dev0", "2027.01.02"]  # fmt: skip
    assert sorted(reversed(order), key=version_key) == order
    assert version_key("2026.12.06") == version_key("2026.12.6")
    for bad in ("", "..", "2026.12.6rc1", "../2026.1.1", "2026.1.1\n"):
        with pytest.raises(ValueError, match="version"):
            version_key(bad)


def test_unusable_files_are_left_out(pypi):
    release(pypi, "2026.12.12")
    release(pypi, "2026.12.20", yanked="broken")
    release(pypi, "2026.12.21", **{"requires-python": ">=9.0"})
    release(pypi, "2026.12.22", hashes={})
    page = {"files": [*pypi.pages["yt-dlp"], {"filename": "yt_dlp-2027.1.1.tar.gz"}]}
    assert [w.version for w in wheels(page)] == ["2026.12.12"]


# --- updating ---------------------------------------------------------------------------


def test_update_installs_the_newest_with_the_solver_it_asks_for(setup, pypi):
    release(pypi, "2026.12.10")
    release(pypi, "2026.12.12")
    release(pypi, "2026.12.13.1.dev0")
    result = setup.update()
    assert (result.outcome, result.version) == (Outcome.UPDATED, "2026.12.12")
    folder = setup.root / "2026.12.12"
    assert pypi.downloads() == [
        "yt_dlp-2026.12.12-py3-none-any.whl",
        "yt_dlp_ejs-0.8.0-py3-none-any.whl",  # not the newest one
    ]
    assert sorted(p.name for p in folder.iterdir()) == [
        "installed.json", "yt_dlp", "yt_dlp-2026.12.12.dist-info",
        "yt_dlp_ejs", "yt_dlp_ejs-0.8.0.dist-info",
    ]  # fmt: skip
    assert json.loads((folder / "installed.json").read_text())["ejs"] == "0.8.0"
    assert runtime.problem_with(folder) is None
    assert setup.state.current == "2026.12.12"
    again = setup.update()
    assert (again.outcome, len(pypi.downloads())) == (Outcome.CURRENT, 2)


def test_nothing_newer(setup, pypi):
    release(pypi, "2026.12.6")
    release(pypi, "2026.12.6.99.dev0")
    assert setup.update() == ytdlp_updater.Result(Outcome.CURRENT, OWN)
    assert not pypi.downloads() and setup.state.current is None


def test_nightly_and_back_to_stable(setup, pypi):
    release(pypi, "2026.12.12")
    release(pypi, "2026.12.20.1.dev0")
    assert setup.update(NIGHTLY).version == "2026.12.20.1.dev0"
    assert setup.update(STABLE).version == "2026.12.12"
    assert (setup.state.current, setup.state.previous) == ("2026.12.12", "2026.12.20.1.dev0")


def test_back_to_stable_can_mean_the_apps_own_copy(setup, pypi):
    release(pypi, "2026.12.6")
    release(pypi, "2026.12.20.1.dev0")
    setup.update(NIGHTLY)
    result = setup.update(STABLE)
    assert (result.outcome, result.version) == (Outcome.UPDATED, OWN)
    assert setup.state.current is None


@pytest.mark.parametrize("damage", ["yt_dlp", "yt_dlp_ejs"])
def test_a_wrong_checksum_changes_nothing(setup, pypi, damage):
    release(pypi, "2026.12.12")
    for name in pypi.files:
        if name.startswith(f"{damage}-"):
            pypi.files[name] += b"x"
    result = setup.update()
    assert result.outcome is Outcome.FAILED and "SHA-256" in result.detail
    assert setup.state.current is None and not setup.checked


def test_no_network(setup, pypi):
    pypi.close()
    before = setup.updater.due(STABLE)
    assert setup.update().outcome is Outcome.FAILED
    assert before and setup.updater.due(STABLE)  # tries again soon, not tomorrow


def test_an_answer_that_is_not_pypis(setup, pypi, monkeypatch):
    pypi.files["yt-dlp"] = b"<html>Sign in to the hotel's Wi-Fi</html>"
    del pypi.pages["yt-dlp"]
    assert setup.update().outcome is Outcome.FAILED


def test_only_secure_addresses(setup, pypi):
    release(pypi, "2026.12.12", url="http://example.com/yt_dlp.whl")
    result = setup.update()
    assert result.outcome is Outcome.FAILED and "secure" in result.detail


@pytest.mark.parametrize("name", ["yt_dlp/../../evil.py", "yt_dlp/C:evil.py", "yt_dlp/..\\e.py"])
def test_a_download_can_not_write_elsewhere(name, tmp_path):
    # zipfile itself turns "\\" into "/" on Windows, so ask the filter directly too
    with pytest.raises(ValueError, match="Unsafe"):
        ytdlp_updater._wanted(name)
    if "\\" not in name:
        with pytest.raises(ValueError, match="Unsafe"):
            ytdlp_updater.unpack(make_wheel("yt_dlp", "1.0", {name: b"x"}), tmp_path / "new")
    assert not list(tmp_path.rglob("*evil*"))


def test_a_version_that_fails_the_check_is_set_aside(setup, pypi):
    release(pypi, "2026.12.10")
    setup.update()
    release(pypi, "2026.12.12")
    setup.problem = "ImportError: nope"
    result = setup.update()
    assert (result.outcome, result.version) == (Outcome.REJECTED, "2026.12.12")
    assert setup.state.current == "2026.12.10"  # still the one before
    assert runtime.problem_with(setup.root / "2026.12.12")  # can't be used by accident

    assert setup.update().outcome is Outcome.CURRENT  # not tried every day
    assert setup.checked == ["2026.12.10", "2026.12.12"]
    setup.problem = None
    assert setup.update(manual=True).outcome is Outcome.UPDATED  # "Check now" tries again
    assert setup.state.skipped == {}


def test_a_check_that_never_ends_says_nothing_about_the_version(setup, pypi):
    release(pypi, "2026.12.12")
    setup.problem = HealthTimeout("slow")
    assert setup.update().outcome is Outcome.FAILED
    assert setup.state.current is None and setup.state.skipped == {}
    setup.problem = None
    assert setup.update().outcome is Outcome.UPDATED
    assert len(pypi.downloads()) == 2  # what was unpacked is used again


def test_cancel(setup, pypi):
    release(pypi, "2026.12.12")
    cancel = threading.Event()
    cancel.set()
    assert setup.update(cancel=cancel).outcome is Outcome.CANCELLED
    assert setup.state.current is None


def test_a_damaged_copy_is_repaired(setup, pypi):
    release(pypi, "2026.12.12")
    setup.update()
    file = setup.root / "2026.12.12" / "yt_dlp" / "a" / "b.py"
    file.unlink()
    assert setup.update().outcome is Outcome.UPDATED
    assert file.exists() and setup.state.current == "2026.12.12"


def test_a_new_app_version_checks_again_without_a_download(setup, pypi, monkeypatch):
    release(pypi, "2026.12.12")
    setup.update()
    for module in (runtime, ytdlp_updater):
        monkeypatch.setattr(module, "__version__", "99.0")
    assert "this version of the app" in runtime.problem_with(setup.root / "2026.12.12")
    assert setup.updater.due(STABLE)
    assert setup.update().outcome is Outcome.UPDATED
    assert runtime.problem_with(setup.root / "2026.12.12") is None
    assert len(pypi.downloads()) == 2 and len(setup.checked) == 2


# --- when --------------------------------------------------------------------------------


def test_once_a_day(setup, pypi):
    release(pypi, "2026.12.6")
    assert setup.updater.due(STABLE)
    setup.update()
    assert not setup.updater.due(STABLE)
    assert setup.updater.due(NIGHTLY)  # another channel: look now
    setup.now += CHECK_EVERY_S - 1
    assert not setup.updater.due(STABLE)
    setup.now += 1
    assert setup.updater.due(STABLE)
    setup.now -= 10 * CHECK_EVERY_S  # the PC's clock was ahead
    assert setup.updater.due(STABLE)


# --- going back, tidying up ----------------------------------------------------------------


def test_go_back(setup, pypi):
    assert setup.updater.previous_version() is None  # the app's own copy
    release(pypi, "2026.12.10")
    setup.update()
    assert setup.updater.previous_version() == OWN
    release(pypi, "2026.12.12")
    setup.update()
    assert setup.updater.previous_version() == "2026.12.10"
    setup.updater.go_back()
    assert (setup.state.current, setup.state.previous) == ("2026.12.10", None)
    assert setup.update().outcome is Outcome.CURRENT  # doesn't undo it
    setup.updater.go_back()
    assert setup.state.current is None


def test_old_versions_are_deleted_only_at_the_start_of_a_session(setup, pypi):
    for day in (10, 11, 12):
        release(pypi, f"2026.12.{day}")
        setup.update()
    (setup.root / "my notes").mkdir()

    def folders():
        return sorted(p.name for p in setup.root.iterdir() if p.is_dir())

    assert folders() == ["2026.12.10", "2026.12.11", "2026.12.12", "my notes"]
    Updater(setup.root, index_url=pypi.url, check=setup.check).update(STABLE)
    assert folders() == ["2026.12.11", "2026.12.12", "my notes"]


# --- the state file --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    ["", "{", "[]", '{"current": "../..", "previous": 5, "checked_at": "x", "skipped": []}'],
)
def test_a_damaged_state_file_means_nothing_installed(tmp_path, text):
    (tmp_path / "state.json").write_text(text)
    assert load_state(tmp_path) == State()


def test_state_round_trip(tmp_path):
    state = State("2026.12.12", "2026.12.10", 5.0, "nightly", __version__, {"2026.12.13": "bad"})
    save_state(tmp_path, state)
    assert load_state(tmp_path) == state
    assert [p.name for p in tmp_path.iterdir()] == ["state.json"]


# --- choosing at startup -----------------------------------------------------------------------


def test_nothing_installed_leaves_the_process_alone(tmp_path):
    import yt_dlp

    before = list(sys.path)
    engine = runtime.activate(tmp_path / "none")
    assert not engine.updated and engine.version == runtime.built_in().version
    assert sys.modules["yt_dlp"] is yt_dlp and sys.path == before


def test_a_switch_waits_until_yt_dlp_is_idle(tmp_path):
    done = threading.Event()
    thread = threading.Thread(target=lambda: (runtime.activate(tmp_path), done.set()))
    with runtime.in_use(), runtime.in_use():
        thread.start()
        assert not done.wait(0.3)
    assert done.wait(5)
    with runtime.in_use():
        cancel = threading.Event()
        cancel.set()
        runtime.activate(tmp_path, cancel)  # gives up at exit instead of hanging


def test_app_modules_do_not_hold_on_to_yt_dlp():
    """A module the app loads must not import yt_dlp at the top (see ytdlp_runtime)."""
    import subprocess

    code = (
        "import sys, getthatvid.app, getthatvid.ui.fetch, getthatvid.ui.controller\n"
        "import getthatvid.ui.settings_dialog, getthatvid.ui.engine_updates\n"
        "import getthatvid.ui.log_viewer, getthatvid.ui.queue_view, getthatvid.ui.history_view\n"
        "print([m for m in sys.modules if m.startswith('yt_dlp') or m.endswith('.postprocess')])"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"
