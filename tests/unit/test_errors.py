"""M1.10: real yt-dlp error strings map to plain-language errors."""

import errno
import json
from pathlib import Path

import pytest
from yt_dlp.utils import DownloadError, GeoRestrictedError, PostProcessingError

from getthatvid.core.errors import TEXTS, Action, ErrorCode, ErrorInfo, classify, clean

CASES = json.loads((Path(__file__).parents[1] / "fixtures" / "errors.json").read_text("utf-8"))


@pytest.mark.parametrize("case", CASES, ids=[f"{c['code']}-{i}" for i, c in enumerate(CASES)])
def test_real_messages_map_to_expected_code(case):
    assert classify(case["message"]).code is ErrorCode(case["code"])


def test_every_code_has_a_fixture_and_text():
    covered = {ErrorCode(c["code"]) for c in CASES}
    assert covered == set(ErrorCode)
    assert set(TEXTS) == set(ErrorCode)


@pytest.mark.parametrize("code", list(ErrorCode))
def test_texts_are_plain_language(code):
    text = TEXTS[code]
    assert text.title and len(text.title) <= 45
    assert text.explanation.endswith(".")
    jargon = ("yt-dlp", "--", "exit code", "errno", "stderr", "extractor", "http")
    assert not any(j in (text.title + text.explanation).lower() for j in jargon)


def test_cookie_problems_offer_cookies_and_transient_ones_retry():
    for code in (ErrorCode.PRIVATE, ErrorCode.AGE_RESTRICTED, ErrorCode.MEMBERS_ONLY,
                 ErrorCode.SIGN_IN_BOT_CHECK):  # fmt: skip
        assert TEXTS[code].action is Action.USE_COOKIES
    retryable = {c for c, t in TEXTS.items() if t.retryable}
    assert retryable == {ErrorCode.NETWORK, ErrorCode.RATE_LIMITED}


def test_clean_strips_prefix_and_cli_advice():
    case = next(c for c in CASES if c["code"] == "PRIVATE")
    assert clean(case["message"]) == (
        "Private video. If the owner of this video has granted you access, please sign in."
    )
    assert clean("\x1b[0;31mERROR:\x1b[0m [youtube] aaaaaaaaaaa: This video is unavailable") == (
        "This video is unavailable"
    )
    assert clean("plain text") == "plain text"


def test_classify_keeps_original_detail():
    info = classify("ERROR: Did not get any data blocks", detail="Traceback ...")
    assert info.message == "Did not get any data blocks"
    assert info.detail == "Traceback ..."
    assert classify("x").detail == "x"


# --- exception types win over wording ---------------------------------------------


def test_os_errors_by_errno():
    assert classify(OSError(errno.ENOSPC, "whatever")).code is ErrorCode.DISK_FULL
    assert classify(PermissionError(13, "nope")).code is ErrorCode.PERMISSION_DENIED


def test_geo_restricted_error_type():
    assert classify(GeoRestrictedError("Some odd wording")).code is ErrorCode.GEO_BLOCKED


def test_download_error_unwraps_its_cause():
    try:
        raise OSError(errno.ENOSPC, "write failed")
    except OSError:
        import sys

        wrapped = DownloadError("ERROR: unable to write data", exc_info=sys.exc_info())
    assert classify(wrapped).code is ErrorCode.DISK_FULL


def test_postprocessing_error_by_message():
    exc = PostProcessingError("ffmpeg failed to convert to MP4 (exit code 1)")
    assert classify(exc).code is ErrorCode.FFMPEG_FAILED


def test_empty_exception_message_uses_type_name():
    assert classify(RuntimeError()).message == "RuntimeError"


# --- serialisation (the worker sends ErrorInfo as JSON) ----------------------------


def test_error_info_round_trip():
    info = classify("ERROR: unable to download video data: HTTP Error 429: Too Many Requests")
    data = json.loads(json.dumps(info.to_dict()))
    assert data["code"] == "RATE_LIMITED" and data["retryable"] is True
    assert ErrorInfo.from_dict(data) == info


def test_from_dict_fills_texts_for_bare_codes():
    info = ErrorInfo.from_dict({"code": "DISK_FULL"})
    assert info.title == TEXTS[ErrorCode.DISK_FULL].title
    assert info.action is Action.FREE_SPACE
    assert ErrorInfo.from_dict({"code": "SOMETHING_NEW"}).code is ErrorCode.UNKNOWN
