"""M1.9: clip times and display helpers (fixes F05, F14)."""

import math

import pytest
from hypothesis import given
from hypothesis import strategies as st

from getthatvid.core.times import (
    TimeError,
    format_date,
    format_duration,
    format_eta,
    format_size,
    format_speed,
    format_time,
    format_views,
    parse_clip,
    parse_time,
)

# --- the property ---------------------------------------------------------------------

times = st.floats(min_value=0, max_value=100 * 3600, allow_nan=False, allow_infinity=False)


@given(times)
def test_parse_inverts_format_to_the_millisecond(x):
    assert parse_time(format_time(x)) == pytest.approx(round(x, 3), abs=1e-9)


@given(st.integers(min_value=0, max_value=10**7))
def test_whole_seconds_round_trip_exactly(n):
    assert parse_time(format_time(n)) == n


@given(st.one_of(st.none(), st.floats(allow_nan=True, allow_infinity=True)))
def test_display_helpers_never_crash_on_floats(x):
    # F05: the old code did f"{duration:02d}" on floats and crashed.
    assert isinstance(format_duration(x), str)
    assert isinstance(format_eta(x), str)
    assert isinstance(format_size(x), str)
    assert isinstance(format_speed(x), str)


# --- parsing ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        ("90", 90),
        ("90.5", 90.5),
        ("1:30", 90),
        ("01:30", 90),
        ("75:00", 4500),  # leading field may be large
        ("1:02:03", 3723),
        ("1:02:03.25", 3723.25),
        ("0:00:00,5", 0.5),  # comma decimal
        ("  2:00  ", 120),
        ("0", 0),
    ],
)
def test_parse_time(text, seconds):
    assert parse_time(text) == seconds


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("00:75", "seconds must be below 60"),  # F14
        ("1:60:00", "minutes must be below 60"),
        ("1:00:60", "seconds must be below 60"),
        ("", "Enter a time"),
        ("abc", "isn't a time"),
        ("-5", "isn't a time"),
        ("1:-2", "isn't a time"),
        ("1:2:3:4", "too many parts"),
        ("1.5:00", "isn't a time"),
        ("1::30", "isn't a time"),
    ],
)
def test_parse_time_rejects(text, message):
    with pytest.raises(TimeError, match=message):
        parse_time(text)


# --- clips ----------------------------------------------------------------------------


def test_parse_clip_basic():
    clip = parse_clip("1:23", "2:10", 212.48)
    assert (clip.start, clip.end) == (83, 130)


def test_parse_clip_defaults_to_whole_video():
    clip = parse_clip("", "", 212.48)
    assert (clip.start, clip.end) == (0, 212.48)
    assert parse_clip("3:00", "", 212.48).end == 212.48


def test_end_past_video_is_refused():  # F14
    with pytest.raises(TimeError, match="past the end of the video"):
        parse_clip("0", "5:00", 212.48)


def test_end_within_rounding_is_nudged_back():
    assert parse_clip("0", "3:33", 212.6).end == 212.6


def test_start_past_video_is_refused():
    with pytest.raises(TimeError, match="start"):
        parse_clip("4:00", "", 212)


def test_end_before_start_is_refused():
    with pytest.raises(TimeError, match="after the start"):
        parse_clip("2:00", "1:00", 212)
    with pytest.raises(TimeError, match="after the start"):
        parse_clip("1:00", "1:00", 212)


def test_unknown_duration_needs_an_end():
    assert parse_clip("10", "20", None).end == 20
    with pytest.raises(TimeError, match="length isn't known"):
        parse_clip("10", "", None)


# --- display ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        (0, "0:00"),
        (59.4, "0:59"),
        (59.6, "1:00"),
        (212.48, "3:32"),
        (4500, "1:15:00"),  # F05: was "75:00"
        (36000, "10:00:00"),
        (None, "—"),
        (-1, "—"),
        (math.nan, "—"),
    ],
)
def test_format_duration(seconds, text):
    assert format_duration(seconds) == text


@pytest.mark.parametrize(
    ("seconds", "text"),
    [(83, "1:23"), (3723.5, "1:02:03.5"), (0.25, "0:00.25"), (59.9996, "1:00")],
)
def test_format_time(seconds, text):
    assert format_time(seconds) == text


def test_format_time_rejects_nonsense():
    for bad in (-1, math.inf, math.nan):
        with pytest.raises(ValueError):
            format_time(bad)


@pytest.mark.parametrize(
    ("num", "text"),
    [
        (0, "0 B"),
        (1023, "1023 B"),
        (1536, "1.5 KB"),
        (5 * 1024**2, "5.0 MB"),
        (150 * 1024**2, "150 MB"),
        (int(2.25 * 1024**3), "2.2 GB"),
        (3 * 1024**5, "3072 TB"),
        (None, "—"),
    ],
)
def test_format_size(num, text):
    assert format_size(num) == text


def test_speed_and_eta():
    assert format_speed(2.5 * 1024**2) == "2.5 MB/s"
    assert format_speed(None) == "" and format_speed(0) == ""
    assert format_eta(65) == "1:05 left"
    assert format_eta(None) == ""


@pytest.mark.parametrize(
    ("count", "text"),
    [
        (0, "0 views"),
        (1, "1 view"),
        (999, "999 views"),
        (1_000, "1K views"),
        (1_234, "1.2K views"),
        (56_789, "57K views"),
        (1_234_567, "1.2M views"),
        (2_000_000_000, "2B views"),
        (None, ""),
    ],
)
def test_format_views(count, text):
    assert format_views(count) == text


@pytest.mark.parametrize(
    ("raw", "text"),
    [("20240131", "31 Jan 2024"), ("20050423", "23 Apr 2005"), ("20241341", ""), ("", ""),
     (None, ""), ("2024-01-31", "")],
)  # fmt: skip
def test_format_date(raw, text):
    assert format_date(raw) == text
