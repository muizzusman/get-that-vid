"""Integration test setup.

* When YouTube itself refuses to answer, a network test is skipped, not failed.
* ``--frozen-exe dist\\GetThatVid\\GetThatVid.exe`` runs every worker from the
  built app instead of from the source (M6.1).
* ffmpeg is taken off PATH, as on a user's PC: the app must always use the one it
  was told to use.
"""

import os
from pathlib import Path

import pytest

from getthatvid.core import worker_client
from getthatvid.core.errors import ErrorCode, classify

# YouTube often asks servers (like CI's) to sign in. That says nothing about the app.
BLOCKED = (ErrorCode.SIGN_IN_BOT_CHECK, ErrorCode.RATE_LIMITED)


def blocked(message: str) -> bool:
    return classify(message).code in BLOCKED


@pytest.hookimpl(wrapper=True)
def pytest_pyfunc_call(pyfuncitem):
    try:
        return (yield)
    except Exception as exc:
        if pyfuncitem.get_closest_marker("network") and blocked(str(exc)):
            pytest.skip(f"blocked by YouTube: {classify(str(exc)).title}")
        raise


@pytest.fixture(scope="session")
def frozen_exe(request) -> Path | None:
    given = request.config.getoption("--frozen-exe")
    if given is None:
        return None
    exe = Path(given).resolve()
    assert exe.is_file(), f"--frozen-exe: no such file: {exe}"
    return exe


@pytest.fixture(autouse=True)
def frozen_workers(frozen_exe, monkeypatch):
    if frozen_exe is not None:
        monkeypatch.setattr(
            worker_client, "worker_command", lambda job: [str(frozen_exe), "--worker", str(job)]
        )


@pytest.fixture(autouse=True)
def no_ffmpeg_on_path(monkeypatch):
    folders = os.environ.get("PATH", "").split(os.pathsep)
    kept = [f for f in folders if f and not (Path(f) / "ffmpeg.exe").is_file()]
    monkeypatch.setenv("PATH", os.pathsep.join(kept))
