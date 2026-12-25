"""App logging, job logs, scrubbing and the diagnostics report (M3.9)."""

from __future__ import annotations

import logging

import pytest

from getthatvid.config import Settings
from getthatvid.core.errors import ErrorCode, ErrorInfo
from getthatvid.services.applog import (
    DIAGNOSTIC_LINES,
    JobLogs,
    MemoryLog,
    Scrubber,
    diagnostics_report,
    scrub_settings,
    set_level,
    setup_logging,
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


def test_memory_log_keeps_the_last_lines_and_filters_by_level():
    mem = MemoryLog(capacity=3)
    logger = logging.getLogger("test.memory")
    logger.handlers[:] = [mem]
    logger.propagate = False
    logger.setLevel(logging.DEBUG)
    for i in range(5):
        logger.info("line %d", i)
    logger.warning("careful")
    assert [line.rsplit(": ", 1)[1] for line in mem.lines()] == ["line 3", "line 4", "careful"]
    assert len(mem.lines(min_level=logging.WARNING)) == 1
    assert mem.lines(last=1)[0].endswith("careful")
    assert mem.count == 6


def test_memory_log_splits_tracebacks_into_lines():
    mem = MemoryLog()
    logger = logging.getLogger("test.tb")
    logger.handlers[:] = [mem]
    logger.propagate = False
    try:
        raise ValueError("boom")
    except ValueError:
        logger.exception("it broke")
    lines = mem.lines(min_level=logging.ERROR)
    assert lines[0].endswith("it broke")
    assert any("ValueError: boom" in line for line in lines)


def test_setup_logging_writes_the_file_and_memory(tmp_path, app_logger):
    mem = setup_logging(tmp_path / "logs", "WARNING")
    logging.getLogger("getthatvid.something").info("hidden")
    logging.getLogger("getthatvid.something").warning("shown")
    assert [line.split(": ", 1)[1] for line in mem.lines()] == ["shown"]
    for h in app_logger.handlers:
        h.flush()
    text = (tmp_path / "logs" / "app.log").read_text(encoding="utf-8")
    assert "shown" in text and "hidden" not in text

    set_level("DEBUG")
    logging.getLogger("getthatvid.something").debug("now visible")
    assert mem.lines()[-1].endswith("now visible")

    again = setup_logging(tmp_path / "logs", "INFO")  # replaces, doesn't double up
    logging.getLogger("getthatvid").info("once")
    assert sum(line.endswith("once") for line in again.lines()) == 1
    ours = [h for h in app_logger.handlers if getattr(h, "_getthatvid", False)]
    assert len(ours) == 2


def test_job_logs_record_states_warnings_and_errors(app_logger):
    mem = setup_logging(None, "INFO")
    jobs = JobLogs()
    jobs.on_event(7, "state", {"state": "running", "error": None})
    jobs.on_event(7, "progress", {"pct": 10})
    jobs.on_event(7, "state", {"state": "running", "error": None})  # repeat: once only
    jobs.on_event(7, "log", {"level": "warning", "message": "nsig extraction failed"})
    error = ErrorInfo.from_dict({"code": ErrorCode.UNKNOWN.value, "detail": "Traceback..."})
    jobs.on_event(7, "state", {"state": "failed", "error": error})
    lines = jobs.lines(7)
    assert [line.split(None, 2)[1:] for line in lines] == [
        ["INFO", "Started"],
        ["WARNING", "nsig extraction failed"],
        ["ERROR", f"Failed: {error.title}"],
        ["ERROR", "Traceback..."],
    ]
    assert len(jobs.lines(7, logging.WARNING)) == 3
    assert jobs.lines(8) == [] and not jobs.has(8) and jobs.has(7)
    assert any("job 7: nsig extraction failed" in line for line in mem.lines())

    jobs.on_event(7, "state", {"state": "queued", "error": {"title": "No connection",
                               "message": "timed out"}, "retry_in": 30})  # fmt: skip
    assert jobs.lines(7)[-2].split(None, 2)[2] == "No connection. Trying again in 30 s"
    jobs.forget([7])
    assert jobs.lines(7) == []


def test_scrubber_hides_home_folder_and_user_name():
    scrub = Scrubber(home=r"C:\Users\Jane Doe", user="Jane Doe")
    assert scrub(r"C:\Users\Jane Doe\Downloads\x.mp4") == r"%USERPROFILE%\Downloads\x.mp4"
    assert scrub("c:/users/jane doe/AppData") == "%USERPROFILE%/AppData"
    assert scrub("signed in as Jane Doe") == "signed in as <user>"
    assert scrub("Janet Doe is fine") == "Janet Doe is fine"


def test_scrub_settings_hides_private_values():
    scrub = Scrubber(home=r"C:\Users\jane", user="jane")
    data = Settings(
        download_folder=r"C:\Users\jane\Videos\YT",
        cookies_file=r"C:\Users\jane\cookies.txt",
        binaries_dir="",
    ).to_dict()
    data["secret_from_newer_version"] = "token"
    rows = dict(scrub_settings(data, scrub))
    assert rows["download_folder"] == r"%USERPROFILE%\Videos\YT"
    assert rows["cookies_file"] == "(set)"
    assert rows["binaries_dir"] == "(default)"
    assert rows["secret_from_newer_version"] == "<hidden>"
    assert rows["parallel_downloads"] == "2"
    assert "jane" not in "".join(rows.values()).lower()


def test_diagnostics_report_has_all_sections_and_only_the_last_lines():
    scrub = Scrubber(home=r"C:\Users\jane", user="jane")
    log_lines = [f"line {i} C:\\Users\\jane\\x" for i in range(DIAGNOSTIC_LINES + 50)]
    text = diagnostics_report(
        [("Get That Vid", "1.0"), ("App folder", r"C:\Users\jane\AppData\Local\GetThatVid")],
        ["ffmpeg not found"],
        Settings().to_dict(),
        log_lines,
        scrub,
    )
    assert "== Versions and programs ==" in text
    assert "Problems:\n  - ffmpeg not found" in text
    assert "== Settings (private data hidden) ==" in text
    assert f"== Last {DIAGNOSTIC_LINES} log lines ==" in text
    assert "line 49 " not in text and "line 50 " in text
    assert "jane" not in text.lower()
    empty = diagnostics_report([("a", "b")], [], {}, [], scrub)
    assert "(the log is empty)" in empty


# --- structured fields (M5.1) -------------------------------------------------------


def test_format_fields_quotes_only_when_needed_and_skips_empty():
    from getthatvid.services.applog import format_fields

    text = format_fields({"job": 3, "video": "abc", "title": 'Two "words"', "none": None,
                          "empty": "", "line": "a\nb"})  # fmt: skip
    assert text == 'job=3 video=abc title="Two \\"words\\"" line="a b"'


def test_fields_go_after_the_message_and_before_the_traceback(app_logger):
    mem = setup_logging(None, "INFO")
    logger = logging.getLogger("getthatvid.test")
    try:
        raise ValueError("boom")
    except ValueError:
        logger.error("broke", exc_info=True, extra={"fields": {"job": 4}})
    logger.info("plain")
    lines = mem.lines()
    assert lines[0].endswith("broke  [job=4]")
    assert lines[1] == "Traceback (most recent call last):"
    assert lines[-1].endswith("plain")


def test_job_lines_in_the_app_log_carry_the_job_fields(app_logger):
    mem = setup_logging(None, "DEBUG")
    asked = []

    def describe(job_id):
        asked.append(job_id)
        return {"video": "dQw4w9WgXcQ", "playlist": None}

    jobs = JobLogs(describe=describe)
    jobs.on_event(5, "state", {"state": "running", "error": None})
    jobs.on_event(5, "progress", {"phase": "download"})
    jobs.on_event(5, "progress", {"phase": "download"})  # same phase: once only
    jobs.on_event(5, "progress", {"phase": "merge"})
    jobs.on_event(5, "log", {"level": "warning", "message": "slow"})
    error = ErrorInfo.from_dict({"code": ErrorCode.NETWORK.value})
    jobs.on_event(5, "state", {"state": "queued", "error": error, "retry_in": 12.4})
    lines = [line for line in mem.lines() if "job 5:" in line]
    assert lines[0].endswith("job 5: Started  [job=5 video=dQw4w9WgXcQ state=running]")
    assert [line for line in lines if "Phase" in line] == [
        lines[1],
        lines[2],
    ] and "phase=merge" in lines[2]
    assert lines[3].endswith("slow  [job=5 video=dQw4w9WgXcQ event=ytdlp]")
    assert "state=queued code=NETWORK retry_in=12s" in lines[4]
    assert asked == [5]  # described once, then cached
    # phases stay out of the job's own log
    assert not any("Phase" in line for line in jobs.lines(5))

    jobs.forget([5])
    jobs.on_event(5, "state", {"state": "running", "error": None})
    assert asked == [5, 5]


def test_a_failing_describe_never_breaks_logging(app_logger):
    mem = setup_logging(None, "INFO")

    def describe(job_id):
        raise RuntimeError("store closed")

    jobs = JobLogs(describe=describe)
    jobs.add(9, "info", "hello")
    assert mem.lines()[-1].endswith("job 9: hello  [job=9]")


def test_startup_fields_name_the_versions():
    from getthatvid import __version__
    from getthatvid.services.applog import startup_fields

    fields = startup_fields("6.9.0")
    assert fields["version"] == __version__
    assert fields["qt"] == "6.9.0"
    assert fields["build"] == "source"
    assert fields["python"] and fields["os"] and fields["pid"]
