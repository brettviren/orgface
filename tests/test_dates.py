# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""git-style date specification parsing."""

from __future__ import annotations

from datetime import datetime

import pytest

from orgface.dates import DateError, Moment, day_bounds, format_org, parse, parse_bound, parse_when

NOW = datetime(2026, 7, 31, 14, 30, 0)


@pytest.mark.parametrize(
    "spec,expected",
    [
        ("2026-07-01", datetime(2026, 7, 1)),
        ("2026/07/01", datetime(2026, 7, 1)),
        ("20260701", datetime(2026, 7, 1)),
        ("260701", datetime(2026, 7, 1)),
        ("2026-07-01 09:15", datetime(2026, 7, 1, 9, 15)),
        ("2026-07-01T09:15:30", datetime(2026, 7, 1, 9, 15, 30)),
    ],
)
def test_iso_forms(spec, expected):
    assert parse(spec, now=NOW) == expected


@pytest.mark.parametrize(
    "spec,expected",
    [
        ("now", NOW),
        ("today", datetime(2026, 7, 31)),
        ("yesterday", datetime(2026, 7, 30)),
    ],
)
def test_named_days(spec, expected):
    assert parse(spec, now=NOW) == expected


@pytest.mark.parametrize(
    "spec,expected",
    [
        ("2 days ago", datetime(2026, 7, 29, 14, 30)),
        ("2 weeks ago", datetime(2026, 7, 17, 14, 30)),
        ("1 week ago", datetime(2026, 7, 24, 14, 30)),
        ("3 hours ago", datetime(2026, 7, 31, 11, 30)),
        ("2.weeks.ago", datetime(2026, 7, 17, 14, 30)),
        ("last week", datetime(2026, 7, 24, 14, 30)),
        ("week ago", datetime(2026, 7, 24, 14, 30)),
    ],
)
def test_relative_forms(spec, expected):
    assert parse(spec, now=NOW) == expected


def test_month_arithmetic_is_calendar_aware():
    assert parse("1 month ago", now=NOW) == datetime(2026, 6, 30, 14, 30)
    assert parse("last year", now=NOW) == datetime(2025, 7, 31, 14, 30)


def test_month_arithmetic_clamps_short_months():
    assert parse("1 month ago", now=datetime(2026, 3, 31)) == datetime(2026, 2, 28)


@pytest.mark.parametrize("spec", ["", "   ", "next tuesday", "2026-13-01", "banana"])
def test_rejected(spec):
    with pytest.raises(DateError):
        parse(spec, now=NOW)


class TestBounds:
    def test_upper_bound_on_a_bare_day_covers_the_whole_day(self):
        bound = parse_bound("2026-07-30", now=NOW, end_of_day=True)
        assert bound == datetime(2026, 7, 30, 23, 59, 59, 999999)

    def test_upper_bound_with_a_time_is_exact(self):
        bound = parse_bound("2026-07-30 09:00", now=NOW, end_of_day=True)
        assert bound == datetime(2026, 7, 30, 9, 0)

    def test_lower_bound_on_a_bare_day_starts_at_midnight(self):
        assert parse_bound("2026-07-30", now=NOW) == datetime(2026, 7, 30)

    def test_none_passes_through(self):
        assert parse_bound(None, now=NOW) is None

    def test_yesterday_as_an_upper_bound_covers_all_of_it(self):
        bound = parse_bound("yesterday", now=NOW, end_of_day=True)
        assert bound == datetime(2026, 7, 30, 23, 59, 59, 999999)


def test_day_bounds():
    start, end = day_bounds(NOW.date())
    assert start == datetime(2026, 7, 31)
    assert end == datetime(2026, 7, 31, 23, 59, 59, 999999)


class TestParseWhen:
    """NOW is a Friday, so weekday arithmetic has something to bite on."""

    @pytest.mark.parametrize(
        "spec,expected",
        [
            ("tomorrow", datetime(2026, 8, 1)),
            ("day after tomorrow", datetime(2026, 8, 2)),
            ("in 3 days", datetime(2026, 8, 3, 14, 30)),
            ("in a week", datetime(2026, 8, 7, 14, 30)),
            ("2 weeks from now", datetime(2026, 8, 14, 14, 30)),
            ("next week", datetime(2026, 8, 7, 14, 30)),
            ("next month", datetime(2026, 8, 31, 14, 30)),
            ("in 6 months", datetime(2027, 1, 31, 14, 30)),
            ("+2d", datetime(2026, 8, 2, 14, 30)),
            ("++1w", datetime(2026, 8, 7, 14, 30)),
            ("-1d", datetime(2026, 7, 30, 14, 30)),
            ("3 days ago", datetime(2026, 7, 28, 14, 30)),
            ("2026-12-01", datetime(2026, 12, 1)),
        ],
    )
    def test_days(self, spec, expected):
        found = parse_when(spec, now=NOW)
        assert found.value == expected
        assert not found.timed

    @pytest.mark.parametrize(
        "spec,expected",
        [
            ("saturday", datetime(2026, 8, 1)),
            ("next sat", datetime(2026, 8, 1)),
            ("friday", datetime(2026, 8, 7)),
            ("next friday", datetime(2026, 8, 7)),
            ("this friday", datetime(2026, 7, 31)),
            ("last friday", datetime(2026, 7, 24)),
            ("last monday", datetime(2026, 7, 27)),
            ("THURSDAY", datetime(2026, 8, 6)),
        ],
    )
    def test_weekdays(self, spec, expected):
        assert parse_when(spec, now=NOW).value == expected

    @pytest.mark.parametrize(
        "spec,expected",
        [
            ("dec 25", datetime(2026, 12, 25)),
            ("December 25th", datetime(2026, 12, 25)),
            ("25 dec", datetime(2026, 12, 25)),
            ("25 Dec 2027", datetime(2027, 12, 25)),
            ("dec 25, 2027", datetime(2027, 12, 25)),
            # With no year, today still counts and a passed day means next year.
            ("jul 31", datetime(2026, 7, 31)),
            ("jan 5", datetime(2027, 1, 5)),
        ],
    )
    def test_month_and_day(self, spec, expected):
        assert parse_when(spec, now=NOW).value == expected

    @pytest.mark.parametrize(
        "spec,expected",
        [
            ("tomorrow 3pm", datetime(2026, 8, 1, 15, 0)),
            ("tomorrow at 3:30 pm", datetime(2026, 8, 1, 15, 30)),
            ("fri 14:30", datetime(2026, 8, 7, 14, 30)),
            ("dec 25 noon", datetime(2026, 12, 25, 12, 0)),
            ("12am", datetime(2026, 7, 31, 0, 0)),
            ("2026-12-01 9am", datetime(2026, 12, 1, 9, 0)),
            ("2026-12-01 14:30", datetime(2026, 12, 1, 14, 30)),
            ("in 2 hours", datetime(2026, 7, 31, 16, 30)),
            ("now", NOW),
        ],
    )
    def test_with_a_time(self, spec, expected):
        found = parse_when(spec, now=NOW)
        assert found.value == expected
        assert found.timed

    @pytest.mark.parametrize(
        "spec",
        ["", "banana", "feb 30", "tomorrow 25:00", "tomorrow 13pm", "in 3 bananas", "next tuesdya"],
    )
    def test_rejected(self, spec):
        with pytest.raises(DateError, match="unrecognised date|empty date"):
            parse_when(spec, now=NOW)


class TestFormatOrg:
    def test_active_day(self):
        assert format_org(Moment(datetime(2026, 12, 25))) == "<2026-12-25 Fri>"

    def test_inactive_with_time(self):
        moment = Moment(datetime(2026, 12, 25, 9, 5), timed=True)
        assert format_org(moment, active=False) == "[2026-12-25 Fri 09:05]"
