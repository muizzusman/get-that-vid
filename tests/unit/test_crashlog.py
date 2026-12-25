"""Crash logging: unhandled errors, thread errors and hard crashes (M5.1)."""

from __future__ import annotations

import logging
import subprocess
import sys
import threading

import pytest

from getthatvid.services.applog import setup_logging
from getthatvid.services.crashlog import (
    CRASH_FILE,
    install_crash_logging,
    read_previous_crash,
)


@pytest.fixture
def app_logger():
    root = logging.getLogger("getthatvid")
    saved = (list(root.handlers), root.level, root.propagate)
    yield root
    for h in list(root.handlers):
        if getattr(h, "_getthatvid", False):
            root.removeHandler(h)
            h.close()
    root.handlers[:] = saved[0]
    root.setLevel(saved[1])
    root.propagate = saved[2]


@pytest.fixture
def crash(tmp_path, app_logger):
    """Installs crash logging into tmp_path, and takes it out again after."""
    import faulthandler

    was_enabled = faulthandler.is_enabled()
    states = []

    def install(logs_dir=tmp_path):
        state = install_crash_logging(logs_dir)
        states.append(state)
        return state

    yield install
    for state in states:
        state.uninstall()
    if was_enabled:  # pytest's own faulthandler
        faulthandler.enable(file=sys.__stderr__)


def test_unhandled_error_is_logged_and_passed_on(crash, monkeypatch):
    mem = setup_logging(None, "INFO")
    seen = []
    monkeypatch.setattr(sys, "excepthook", lambda *args: seen.append(args[0]))
    crash()
    try:
        raise ZeroDivisionError("oops")
    except ZeroDivisionError:
        sys.excepthook(*sys.exc_info())
    lines = mem.lines()
    assert any(line.endswith("Unhandled error  [thread=main error=ZeroDivisionError]")
               for line in lines)  # fmt: skip
    assert any("ZeroDivisionError: oops" in line for line in lines)
    assert seen == [ZeroDivisionError]  # the earlier hook still runs


def test_keyboard_interrupt_is_not_logged_as_a_crash(crash, monkeypatch):
    mem = setup_logging(None, "INFO")
    monkeypatch.setattr(sys, "excepthook", lambda *args: None)
    crash()
    sys.excepthook(KeyboardInterrupt, KeyboardInterrupt(), None)
    assert mem.lines() == []


def test_error_in_a_thread_is_logged(crash, monkeypatch):
    mem = setup_logging(None, "INFO")
    monkeypatch.setattr(threading, "excepthook", lambda args: None)
    crash()

    def boom():
        raise RuntimeError("in a thread")

    t = threading.Thread(target=boom, name="fetcher")
    t.start()
    t.join()
    lines = mem.lines()
    assert any("Unhandled error in thread fetcher" in line and "thread=fetcher" in line
               for line in lines)  # fmt: skip
    assert any("RuntimeError: in a thread" in line for line in lines)


def test_uninstall_puts_the_hooks_back(crash):
    before = (sys.excepthook, threading.excepthook)
    state = crash()
    assert sys.excepthook is not before[0]
    state.uninstall()
    assert (sys.excepthook, threading.excepthook) == before


def test_previous_crash_is_copied_into_the_log_and_emptied(crash, tmp_path):
    mem = setup_logging(None, "INFO")
    (tmp_path / CRASH_FILE).write_text(
        "Windows fatal exception: access violation\n\nCurrent thread:\n  File x.py\n",
        encoding="utf-8",
    )
    state = crash()
    assert state.previous_crash.startswith("Windows fatal exception")
    assert any(line.endswith("The last session crashed:") for line in mem.lines())
    assert any("access violation" in line for line in mem.lines())
    state.uninstall()
    assert (tmp_path / CRASH_FILE).read_text(encoding="utf-8") == ""
    assert read_previous_crash(tmp_path) is None


def test_long_crash_files_are_cut_to_the_end(tmp_path):
    (tmp_path / CRASH_FILE).write_text("\n".join(f"l{i}" for i in range(500)), encoding="utf-8")
    text = read_previous_crash(tmp_path)
    lines = text.splitlines()
    assert lines[0] == "(first 300 lines left out)"
    assert lines[-1] == "l499" and len(lines) == 201
    assert read_previous_crash(tmp_path / "missing") is None


def test_a_hard_crash_lands_in_crash_log(tmp_path):
    """A real access violation in a child process ends up in crash.log."""
    code = (
        "import ctypes, sys, logging\n"
        "from pathlib import Path\n"
        "from getthatvid.services.crashlog import install_crash_logging\n"
        "install_crash_logging(Path(sys.argv[1]))\n"
        "ctypes.string_at(0)\n"
    )
    proc = subprocess.run([sys.executable, "-c", code, str(tmp_path)], capture_output=True,
                          timeout=60)  # fmt: skip
    assert proc.returncode != 0
    text = read_previous_crash(tmp_path)
    assert text is not None
    assert "Fatal Python error" in text or "fatal exception" in text.lower()
