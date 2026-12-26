"""Opt-in crash reports: consent, scrubbing, and what really goes out (M5.2)."""

from __future__ import annotations

import gzip
import http.server
import importlib.util
import json
import socket
import subprocess
import sys
import threading
from pathlib import Path

import brotli
import pytest

from getthatvid.core.errors import ErrorCode, ErrorInfo, classify
from getthatvid.services import telemetry
from getthatvid.services.applog import Scrubber
from getthatvid.services.crashlog import install_crash_logging
from getthatvid.services.telemetry import (
    CrashReporter,
    build_dsn,
    code_path,
    is_harmless_fault,
    parse_traceback,
    scrub_message,
)

JANE = Scrubber(home=r"C:\Users\jane", user="jane")
VIDEO = "dQw4w9WgXcQ"


class FakeClient:
    def __init__(self, dsn):
        self.dsn, self.events, self.closed = dsn, [], None

    def capture_event(self, event):
        self.events.append(event)

    def close(self, timeout=None):
        self.closed = timeout


@pytest.fixture
def clients():
    return []


@pytest.fixture
def reporter(clients):
    def make(dsn):
        clients.append(FakeClient(dsn))
        return clients[-1]

    return CrashReporter("https://key@example.test/1", qt_version="6.12", make_client=make)


def boom(message="boom"):
    try:
        raise ValueError(message)
    except ValueError as exc:
        return exc


# --- consent ---------------------------------------------------------------------------


@pytest.mark.parametrize("answer", [None, False])
def test_nothing_happens_without_consent(reporter, clients, answer):
    reporter.set_enabled(answer)
    assert not reporter.active
    assert not reporter.report_exception(boom())
    assert not reporter.report_error(classify("odd"), "download")
    assert not reporter.report_previous_crash("Windows fatal exception: access violation")
    assert clients == []


def test_no_dsn_means_off_even_with_consent(clients):
    reporter = CrashReporter("", make_client=clients.append)
    reporter.set_enabled(True)
    assert not reporter.active and clients == []


def test_withdrawing_consent_drops_what_is_waiting(reporter, clients):
    reporter.set_enabled(True)
    reporter.set_enabled(True)  # saving the settings again changes nothing
    assert len(clients) == 1 and reporter.report_exception(boom())
    reporter.set_enabled(False)
    assert clients[0].closed == 0.0
    assert not reporter.report_exception(boom("other"))
    reporter.set_enabled(True)
    assert len(clients) == 2


def test_the_sdk_is_only_imported_after_consent():
    code = (
        "import sys\n"
        "from getthatvid.services.telemetry import CrashReporter\n"
        "r = CrashReporter('https://key@example.test/1')\n"
        "r.set_enabled(False); assert 'sentry_sdk' not in sys.modules\n"
        "r.set_enabled(True); assert 'sentry_sdk' in sys.modules and r.active\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)


def test_a_bad_dsn_or_a_failing_client_never_raises(monkeypatch):
    bad = CrashReporter("not a dsn")
    bad.set_enabled(True)
    assert not bad.active

    class Broken(FakeClient):
        def capture_event(self, event):
            raise RuntimeError("no")

    broken = CrashReporter("x", make_client=Broken)
    broken.set_enabled(True)
    assert broken.report_exception(boom()) is False


def test_dsn_comes_from_the_build_not_from_sentrys_own_variable(monkeypatch):
    monkeypatch.delenv(telemetry.DSN_ENV, raising=False)
    monkeypatch.setenv("SENTRY_DSN", "https://someone-elses@example.test/9")
    monkeypatch.setitem(sys.modules, "getthatvid._build_info", None)  # no such file
    monkeypatch.delattr("getthatvid._build_info", raising=False)
    assert build_dsn() == ""
    monkeypatch.setenv(telemetry.DSN_ENV, " https://mine@example.test/1 ")
    assert build_dsn() == "https://mine@example.test/1"


def test_build_script_writes_a_readable_module(tmp_path):
    script = Path(__file__).parents[2] / "scripts" / "write_build_info.py"
    spec = importlib.util.spec_from_file_location("write_build_info", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.write("https://key@example.test/1", tmp_path / "info.py")
    scope = {}
    exec((tmp_path / "info.py").read_text(encoding="utf-8"), scope)
    assert scope["SENTRY_DSN"] == "https://key@example.test/1"


# --- scrubbing -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (f"[youtube] {VIDEO}: Something odd", "[youtube] <video>: Something odd"),
        (f"Can't open https://www.youtube.com/watch?v={VIDEO}&t=3", "Can't open <url>"),
        (f"see youtu.be/{VIDEO} now", "see <url> now"),
        (f"no formats for {VIDEO}", "no formats for <video>"),
        ("list PLrAXtmErZgOeiKm4sgNOknGvNjby9efdf gone", "list <id> gone"),
        (
            r"[Errno 2] No such file: 'C:\\Users\\jane\\Videos\\It is mine.mp4'",
            "[Errno 2] No such file: '<path>",
        ),
        (r"can't read D:\Jane's films\My day\clip one", "can't read <path>"),
        (r"can't read \\nas\films\My day", "can't read <path>"),
        ("bad file 'My day/clip one'", "bad file <path>"),
        ("Unable to rename: My secret holiday.mp4", "Unable to rename: <file>"),
        ("hello jane, mail jane.d@example.com", "hello <user>, mail <email>"),
        ("channel @SomeOne from 81.2.69.142", "channel <channel> from <ip>"),
        # ordinary 11-letter words and versions stay readable
        ("Unavailable: unsupported unavailable STRING_DATA", None),
        ("needs yt-dlp 2026.12.6", "needs yt-dlp 2026.12.6"),
    ],
)
def test_messages_are_scrubbed(message, expected):
    text = scrub_message(message, scrub=JANE)
    if expected is None:
        assert text.startswith("Unavailable: unsupported unavailable")
    else:
        assert text == expected


def test_private_texts_are_removed_whatever_their_case():
    text = scrub_message("Bad title: MY (Secret) Day!", ["My (secret) day", None, ""], JANE)
    assert text == "Bad title: <private>!"
    assert len(scrub_message("word " * 500, scrub=JANE)) <= telemetry.MAX_MESSAGE


def test_code_paths_say_nothing_about_the_install_folder():
    assert code_path(r"C:\Users\jane\app\src\getthatvid\core\worker.py") == (
        "getthatvid/core/worker.py"
    )
    assert code_path(r"C:\Users\jane\getthatvid\.venv\Lib\site-packages\yt_dlp\YoutubeDL.py") == (
        "yt_dlp/YoutubeDL.py"
    )
    assert code_path(
        r"C:\Users\jane\GetThatVid\runtime\yt-dlp\2026.12.12\yt_dlp\utils\_utils.py"
    ) == ("yt_dlp/utils/_utils.py")
    assert code_path(r"C:\Users\jane\Python\Lib\json\decoder.py") == "decoder.py"
    assert code_path("<frozen runpy>") == "<frozen runpy>"
    assert code_path(r"C:\Users\jane\My secret") == "<file>"


# --- reading tracebacks ----------------------------------------------------------------

CHAIN = r"""Traceback (most recent call last):
  File "C:\Users\jane\getthatvid\core\probe.py", line 12, in probe
    secret = "source lines stay out"
KeyError: 'formats'

During handling of the above exception, another exception occurred:

Traceback (most recent call last):
  File "C:\x\site-packages\yt_dlp\YoutubeDL.py", line 99, in wrapper
    ~~~~^^^^
yt_dlp.utils.DownloadError: ERROR: odd
second line of the message
"""

FAULT = r"""Windows fatal exception: access violation

Thread 0x00001 (most recent call first):
  File "C:\p\threading.py", line 5 in wait

Current thread 0x00002 (most recent call first):
  File "C:\x\getthatvid\ui\tray.py", line 7 in show
  File "C:\x\getthatvid\app.py", line 3 in run_gui

Extension modules: PySide6.QtCore (total: 1)
"""


def test_chained_errors_are_read_oldest_first_without_source_lines():
    first, second = parse_traceback(CHAIN)
    assert (first["type"], first["value"]) == ("KeyError", "'formats'")
    assert first["frames"] == [
        {"filename": "getthatvid/core/probe.py", "function": "probe", "lineno": 12, "in_app": True}
    ]
    assert (second["type"], second["value"]) == ("yt_dlp.utils.DownloadError", "ERROR: odd")
    assert not second["frames"][0]["in_app"]
    assert "source lines" not in repr((first, second))
    assert parse_traceback("nothing here") == []


def test_hard_crash_dump_uses_the_crashed_thread():
    (error,) = parse_traceback(FAULT)
    assert (error["type"], error["value"]) == ("HardCrash", "access violation")
    assert [f["function"] for f in error["frames"]] == ["run_gui", "show"]


def test_faults_the_app_survives_are_not_reported(reporter, clients):
    harmless = FAULT.replace("access violation", "code 0x8001010d")
    assert is_harmless_fault(harmless) and not is_harmless_fault(FAULT)
    assert not is_harmless_fault(FAULT.replace("access violation", "code 0xc0000374"))
    reporter.set_enabled(True)
    assert not reporter.report_previous_crash(harmless)
    assert not reporter.report_previous_crash(None)
    assert reporter.report_previous_crash(FAULT)
    assert clients[0].events[0]["tags"]["origin"] == "previous-session"


# --- what is reported ------------------------------------------------------------------


def test_only_unexplained_errors_are_reported(reporter, clients):
    reporter.set_enabled(True)
    network = ErrorInfo.from_dict({"code": ErrorCode.NETWORK.value, "detail": CHAIN})
    assert not reporter.report_error(network, "download")
    assert not reporter.report_error(None, "download")
    unknown = classify("very odd: My secret day", detail="")
    assert unknown.code is ErrorCode.UNKNOWN
    assert reporter.report_error(unknown, "download", ["My secret day"])
    (value,) = clients[0].events[0]["exception"]["values"]
    assert (value["type"], value["value"]) == ("UnknownError", "very odd: <private>")


def test_the_same_error_is_sent_once_and_a_session_has_a_limit(reporter, clients):
    reporter.set_enabled(True)
    assert reporter.report_exception(boom("a"))
    assert not reporter.report_exception(boom("b"))  # same type, same line
    sent = [reporter.report_error(classify(f"odd {i * 'x'}"), "lookup") for i in range(1, 30)]
    assert sum(sent) + 1 == telemetry.MAX_REPORTS == len(clients[0].events)


def test_crash_hooks_hand_errors_to_the_reporter(monkeypatch):
    monkeypatch.setattr(sys, "excepthook", lambda *a: None)
    monkeypatch.setattr(threading, "excepthook", lambda a: None)
    seen = []

    def on_crash(exc):
        seen.append(str(exc))
        raise RuntimeError("a broken reporter must not matter")

    state = install_crash_logging(None, on_crash)
    try:
        exc = boom("main")
        sys.excepthook(type(exc), exc, exc.__traceback__)
        sys.excepthook(KeyboardInterrupt, KeyboardInterrupt(), None)
        thread = threading.Thread(target=lambda: (_ for _ in ()).throw(ValueError("thread")))
        thread.start()
        thread.join()
    finally:
        state.uninstall()
    assert seen == ["main", "thread"]


# --- the real SDK, against a local server ------------------------------------------------


@pytest.fixture
def sentry_server():
    bodies = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            decode = {"gzip": gzip.decompress, "br": brotli.decompress}
            body = decode.get(self.headers.get("Content-Encoding"), bytes)(body)
            bodies.append(body.decode("utf-8"))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://key@127.0.0.1:{server.server_port}/1", bodies
    server.shutdown()
    server.server_close()


def test_what_goes_over_the_wire_has_no_personal_data(sentry_server, monkeypatch):
    dsn, bodies = sentry_server
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setenv("SENTRY_ENVIRONMENT", "from-the-users-pc")
    reporter = CrashReporter(dsn, qt_version="6.12")
    reporter.set_enabled(True)
    secret_local = "a-local-variable"
    try:
        raise OSError(2, "No such file", rf"C:\Users\{Path.home().name}\Videos\My day.mp4")
    except OSError as exc:
        assert reporter.report_exception(exc)
    reporter.close()

    assert len(bodies) == 1  # one report, and no sessions or statistics
    _header, item, payload = bodies[0].strip().split("\n")
    assert json.loads(item)["type"] == "event"
    event = json.loads(payload)
    assert set(event) <= telemetry._EVENT_KEYS | {"sdk"}
    assert event["environment"] == "development"
    assert event["release"].startswith("getthatvid@")
    assert event["sdk"]["settings"] == {"infer_ip": "never"}
    (value,) = event["exception"]["values"]
    assert value["type"] == "FileNotFoundError"
    assert value["stacktrace"]["frames"][-1]["filename"] == "test_telemetry.py"
    for private in (secret_local, "My day", socket.gethostname(), str(Path.cwd()), "Videos"):
        assert private.lower() not in bodies[0].lower()
