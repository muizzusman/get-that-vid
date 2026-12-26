"""M7.1: a real update with real yt-dlp copies, checked and used by real processes.

A local PyPI offers the installed yt-dlp under a newer version number. With
``--frozen-exe`` the check and the downloads run from the built app.
"""

import json
import shutil
import subprocess
import sys

import pytest

from getthatvid.config import EngineChannel
from getthatvid.core import worker_client, ytdlp_runtime
from getthatvid.core.jobspec import JobSpec
from getthatvid.services.ytdlp_updater import Outcome, Updater
from localpypi import LocalPyPI, repack
from localyt import VID, make_info, needs_ffmpeg
from test_worker import _job, _run

NEW, NEWER = "2099.1.1", "2099.1.2"
STABLE = EngineChannel.STABLE


@pytest.fixture(scope="module")
def good_wheels():
    return repack("yt_dlp", NEW), repack("yt_dlp_ejs", "0.0.0")


@pytest.fixture
def pypi(good_wheels):
    from importlib import metadata

    server = LocalPyPI()
    server.add("yt_dlp", NEW, good_wheels[0])
    server.add("yt_dlp_ejs", metadata.version("yt-dlp-ejs"), good_wheels[1])
    yield server
    server.close()


@pytest.fixture
def updater(pypi):
    modules, finders = dict(sys.modules), list(sys.meta_path)
    yield Updater(ytdlp_runtime.engine_root(), index_url=pypi.url)
    # Back to the installed yt-dlp, and to the very same modules: other test files
    # imported them at the top, and CI runs every file in one process.
    ytdlp_runtime._use(None)
    sys.modules.update(modules)
    sys.meta_path[:] = finders


def diagnose() -> str:
    result = subprocess.run(worker_client.app_command("--diagnose"), capture_output=True,
                            text=True, encoding="utf-8", timeout=60)  # fmt: skip
    return next(line for line in result.stdout.splitlines() if line.startswith("yt-dlp "))


def test_the_check_explains_a_bad_folder(tmp_path):
    def check(folder):
        result = subprocess.run(worker_client.app_command("--check-ytdlp", str(folder)),
                                capture_output=True, text=True, timeout=120)  # fmt: skip
        return result.returncode, json.loads(result.stdout)

    code, answer = check(tmp_path / "missing")
    assert code == 1 and not answer["ok"] and "yt_dlp" in answer["error"]


@needs_ffmpeg
def test_update_then_download_then_damage(updater, server, media, tmp_path):
    result = updater.update(STABLE)
    assert (result.outcome, result.version) == (Outcome.UPDATED, NEW), result
    assert NEW in diagnose() and "[updated]" in diagnose()

    # Workers load it: yt-dlp only caches compiled code for modules it loads.
    folder = updater.root / NEW
    shutil.rmtree(folder / "yt_dlp" / "__pycache__")
    job = _job(JobSpec(video_id=VID, title="One"), tmp_path / "out", make_info(server, media))
    events, code = _run(job, tmp_path)
    assert code == 0, events
    assert (folder / "yt_dlp" / "__pycache__").is_dir()

    # Something deletes a file: the next download uses the built-in copy.
    (folder / "yt_dlp" / "YoutubeDL.py").unlink()
    assert "[came with the app]" in diagnose()
    job = _job(JobSpec(video_id=VID, title="Two"), tmp_path / "out", make_info(server, media))
    events, code = _run(job, tmp_path)
    assert code == 0, events


@pytest.mark.parametrize(
    ("file", "content"),
    [
        ("yt_dlp/YoutubeDL.py", b"raise RuntimeError('broken release')"),
        # Loads fine, but lacks the private value the app sets for clips (cookies.py)
        ("yt_dlp/postprocessor/ffmpeg.py", None),
    ],
    ids=["doesn't load", "changed inside"],
)
def test_a_broken_release_is_never_used(updater, pypi, file, content):
    if content is None:
        from pathlib import Path

        import yt_dlp.postprocessor.ffmpeg as module

        text = Path(module.__file__).read_bytes()
        content = text.replace(b"_ffmpeg_location", b"_renamed_location")
        assert content != text
    pypi.pages["yt-dlp"].clear()
    pypi.add("yt_dlp", NEWER, repack("yt_dlp", NEWER, {file: content}))
    result = updater.update(STABLE)
    assert result.outcome is Outcome.REJECTED, result
    assert ytdlp_runtime.load_state(updater.root).current is None
    assert "[came with the app]" in diagnose()


def test_the_running_app_switches_too(updater, pypi, caplog):
    import yt_dlp

    from getthatvid.core.cookies import youtube_dl
    from getthatvid.core.filenames import preview, validate_template
    from getthatvid.core.probe import build_opts

    url = pypi.url.replace("127.0.0.1", "localhost")  # the failure needs a host name

    def request():
        """yt-dlp patches urllib3 when it loads; a second copy must not break it."""
        with youtube_dl(build_opts()) as ydl:
            assert b"files" in ydl.urlopen(f"{url}yt-dlp/?a=%2f").read()
        # it would still get an answer, through its fallback, but log an error
        assert not [r for r in caplog.records if r.levelname == "ERROR"]

    old = yt_dlp
    request()
    assert updater.update(STABLE).outcome is Outcome.UPDATED
    engine = ytdlp_runtime.activate()
    assert engine.version == NEW and engine.updated
    with youtube_dl(build_opts()) as ydl:
        assert type(ydl).__module__ == "yt_dlp.YoutubeDL"
        assert not isinstance(ydl, old.YoutubeDL)
    request()
    import yt_dlp.version

    assert yt_dlp.version.__version__ == NEW
    assert validate_template("%(title)s") is None and preview("%(title)s")

    updater.go_back()
    assert not ytdlp_runtime.activate().updated
    request()
    import yt_dlp.version

    assert yt_dlp.version.__version__ != NEW


def test_a_copy_that_stops_loading_falls_back_to_the_one_before(updater, pypi):
    updater.update(STABLE)
    pypi.add("yt_dlp", NEWER, repack("yt_dlp", NEWER))
    ytdlp_runtime.activate()
    assert updater.update(STABLE).version == NEWER
    broken = updater.root / NEWER / "yt_dlp" / "version.py"
    broken.write_bytes(b"#" * broken.stat().st_size)  # same size, so only loading finds out
    assert NEW in diagnose()


@pytest.mark.network
def test_the_real_pypi(tmp_path):
    """Downloads the newest nightly, the one most likely to differ from ours."""
    updater = Updater(ytdlp_runtime.engine_root())
    result = updater.update(EngineChannel.NIGHTLY)
    assert result.outcome in (Outcome.UPDATED, Outcome.CURRENT), result
    if result.outcome is Outcome.UPDATED:
        assert result.version in diagnose()
