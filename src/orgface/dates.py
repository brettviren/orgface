# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""git-style date specifications for --since/--after/--until/--before.

Supports the forms people actually type at ``git log``: ISO dates and
timestamps, the ``N units ago`` family (with git's dotted spelling), and a
handful of named days.  It is deliberately a documented subset rather than
a re-implementation of git's ``approxidate``.

:func:`parse_when` extends that to the forms a due date needs -- the future,
weekday names, month and day -- and :func:`format_org` writes the result as
an org timestamp.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta


class DateError(Exception):
    """A date specification could not be understood."""


_UNITS = {
    "second": 1,
    "sec": 1,
    "s": 1,
    "minute": 60,
    "min": 60,
    "hour": 3600,
    "hr": 3600,
    "h": 3600,
    "day": 86400,
    "d": 86400,
    "week": 604800,
    "w": 604800,
    "fortnight": 1209600,
}

_MONTHS = {"month": 1, "year": 12}

_ISO_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%dT%H:%M",
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%Y%m%d",
    "%y%m%d",
)

_RELATIVE_RE = re.compile(r"^(?:(\d+)\s+)?([a-z]+)(?:\s+ago)?$")

_LAST_RE = re.compile(r"^last\s+([a-z]+)$")


def _seconds_per(unit: str) -> int | None:
    """Seconds in UNIT, tolerating a plural spelling."""
    if unit in _UNITS:
        return _UNITS[unit]
    if unit.endswith("s") and unit[:-1] in _UNITS:
        return _UNITS[unit[:-1]]
    return None


def _months_per(unit: str) -> int | None:
    """Months in UNIT, tolerating a plural spelling."""
    if unit in _MONTHS:
        return _MONTHS[unit]
    if unit.endswith("s") and unit[:-1] in _MONTHS:
        return _MONTHS[unit[:-1]]
    return None


def _shift_months(moment: datetime, months: int) -> datetime:
    """Move MOMENT back by MONTHS, clamping to the end of short months."""
    total = moment.year * 12 + (moment.month - 1) - months
    year, month = divmod(total, 12)
    month += 1
    day = min(moment.day, calendar.monthrange(year, month)[1])
    return moment.replace(year=year, month=month, day=day)


def parse(spec: str, now: datetime | None = None) -> datetime:
    """Parse a git-style date specification into a datetime."""
    now = now or datetime.now()
    text = " ".join(spec.strip().replace(".", " ").split()).lower()
    if not text:
        raise DateError("empty date")

    if text == "now":
        return now
    if text == "today":
        return now.replace(hour=0, minute=0, second=0, microsecond=0)
    if text == "yesterday":
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        return midnight - timedelta(days=1)

    for fmt in _ISO_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue

    last = _LAST_RE.match(text)
    if last:
        unit = last.group(1)
        seconds = _seconds_per(unit)
        if seconds is not None:
            return now - timedelta(seconds=seconds)
        months = _months_per(unit)
        if months is not None:
            return _shift_months(now, months)

    match = _RELATIVE_RE.match(text)
    if match:
        count_text, unit = match.groups()
        # A bare "week ago" means one unit back, as git accepts.
        count = int(count_text) if count_text else 1
        seconds = _seconds_per(unit)
        if seconds is not None:
            return now - timedelta(seconds=count * seconds)
        months = _months_per(unit)
        if months is not None:
            return _shift_months(now, count * months)

    raise DateError(
        f"unrecognised date: {spec!r}\n"
        "expected YYYY-MM-DD, 'today', 'yesterday', or "
        "'N days/weeks/months/years ago'"
    )


def parse_bound(
    spec: str | None, now: datetime | None = None, end_of_day: bool = False
) -> datetime | None:
    """Parse an optional bound, optionally extending bare dates to day end.

    ``--until 2026-07-30`` should include everything written that day, so an
    upper bound given without a time is pushed to 23:59:59.999999.
    """
    if spec is None:
        return None
    moment = parse(spec, now=now)
    if end_of_day and _is_bare_day(spec):
        return moment.replace(hour=23, minute=59, second=59, microsecond=999999)
    return moment


def _is_bare_day(spec: str) -> bool:
    """True when SPEC names a day without a time of day."""
    text = " ".join(spec.strip().replace(".", " ").split()).lower()
    if text in {"today", "yesterday"}:
        return True
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y%m%d", "%y%m%d"):
        try:
            datetime.strptime(text, fmt)
            return True
        except ValueError:
            continue
    return False


def day_bounds(day: date) -> tuple[datetime, datetime]:
    """The half-open-feeling inclusive [start, end] of a calendar day."""
    start = datetime(day.year, day.month, day.day)
    end = start.replace(hour=23, minute=59, second=59, microsecond=999999)
    return start, end


# -- dates that may lie ahead ------------------------------------------------

_WEEKDAYS = {
    "monday": 0, "mon": 0,
    "tuesday": 1, "tue": 1, "tues": 1,
    "wednesday": 2, "wed": 2,
    "thursday": 3, "thu": 3, "thur": 3, "thurs": 3,
    "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
}  # fmt: skip

_MONTH_NAMES = (
    "january february march april may june july "
    "august september october november december"
).split()

_MONTH_NUMBER = {name: n for n, name in enumerate(_MONTH_NAMES, 1)}
_MONTH_NUMBER.update({name[:3]: n for name, n in list(_MONTH_NUMBER.items())})
_MONTH_NUMBER["sept"] = 9

#: Org writes weekdays by name in a timestamp; English, whatever the locale.
_DAY_ABBR = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

_COUNT = r"(\d+|an?)"
_FUTURE_IN_RE = re.compile(rf"^in {_COUNT} ([a-z]+)$")
_FUTURE_FROM_RE = re.compile(rf"^{_COUNT} ([a-z]+) (?:from now|hence|later)$")
_NEXT_UNIT_RE = re.compile(r"^next ([a-z]+)$")
# Org's own shorthand: +3d, ++1w, -2m.  The unit letters are org's.
_ORG_OFFSET_RE = re.compile(r"^(\+{1,2}|-)(\d+)([hdwmy])$")
_ORG_UNITS = {"h": "hour", "d": "day", "w": "week", "m": "month", "y": "year"}
_WEEKDAY_RE = re.compile(r"^(?:(next|last|this) )?([a-z]+)$")
_MONTH_DAY_RE = re.compile(
    r"^([a-z]+)\.? (\d{1,2})(?:st|nd|rd|th)?(?:,? (\d{4}))?$"
)
_DAY_MONTH_RE = re.compile(
    r"^(\d{1,2})(?:st|nd|rd|th)? ([a-z]+)\.?(?:,? (\d{4}))?$"
)
_TIME_SUFFIX_RE = re.compile(
    r"^(.*?)\s*(?:\bat\s+)?\b(?:(\d{1,2}):(\d{2})(?:\s*(am|pm))?|(\d{1,2})\s*(am|pm)|(noon))$"
)

_DATE_ONLY_FORMATS = tuple(f for f in _ISO_FORMATS if "%H" not in f)


@dataclass(frozen=True)
class Moment:
    """A point in time and whether the person named a time of day for it."""

    value: datetime
    timed: bool = False


def _midnight(moment: datetime) -> datetime:
    return moment.replace(hour=0, minute=0, second=0, microsecond=0)


def _count(text: str) -> int:
    return 1 if text in {"a", "an"} else int(text)


def _ahead(now: datetime, count: int, unit: str) -> Moment | None:
    """NOW moved forward by COUNT UNITs, or None if UNIT is not one."""
    seconds = _seconds_per(unit)
    if seconds is not None:
        return Moment(now + timedelta(seconds=count * seconds), timed=seconds < 86400)
    months = _months_per(unit)
    if months is not None:
        return Moment(_shift_months(now, -count * months))
    return None


def _weekday(today: date, which: str | None, name: str) -> date | None:
    """The day WHICH (next, last, this, or None) names for weekday NAME.

    A bare or ``next`` weekday is the first one *after* today and ``last``
    the most recent one *before* it, so that "friday" said on a friday
    means a week away rather than today; ``this`` allows today.
    """
    target = _WEEKDAYS.get(name)
    if target is None:
        return None
    ahead = (target - today.weekday()) % 7
    if which == "last":
        return today - timedelta(days=(today.weekday() - target) % 7 or 7)
    if which == "this":
        return today + timedelta(days=ahead)
    return today + timedelta(days=ahead or 7)


def _month_day(today: date, month: str, day: str, year: str | None) -> date | None:
    number = _MONTH_NUMBER.get(month)
    if number is None:
        return None
    try:
        if year:
            return date(int(year), number, int(day))
        found = date(today.year, number, int(day))
        # With no year, the day is the next one, today included.
        return found if found >= today else date(today.year + 1, number, int(day))
    except ValueError:
        return None


def _iso_date(text: str) -> date | None:
    for fmt in _DATE_ONLY_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _named_day(text: str, today: date) -> date | None:
    """A day named without a time: ``tomorrow``, ``fri``, ``dec 25``, ISO."""
    if text == "today":
        return today
    if text == "tomorrow":
        return today + timedelta(days=1)
    if text == "yesterday":
        return today - timedelta(days=1)
    if text == "day after tomorrow":
        return today + timedelta(days=2)

    found = _iso_date(text)
    if found:
        return found

    match = _WEEKDAY_RE.match(text)
    if match:
        found = _weekday(today, match.group(1), match.group(2))
        if found:
            return found

    match = _MONTH_DAY_RE.match(text)
    if match:
        return _month_day(today, match.group(1), match.group(2), match.group(3))
    match = _DAY_MONTH_RE.match(text)
    if match:
        return _month_day(today, match.group(2), match.group(1), match.group(3))
    return None


def _time_of_day(match: re.Match[str]) -> tuple[int, int] | None:
    """Hour and minute out of a ``_TIME_SUFFIX_RE`` match, if they are sane."""
    if match.group(7):
        return 12, 0
    if match.group(2):
        hour, minute, meridian = int(match.group(2)), int(match.group(3)), match.group(4)
    else:
        hour, minute, meridian = int(match.group(5)), 0, match.group(6)
    if meridian:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if meridian == "pm" else 0)
    if hour > 23 or minute > 59:
        return None
    return hour, minute


def parse_when(spec: str, now: datetime | None = None) -> Moment:
    """Parse a free-form date that may be past or future.

    Everything :func:`parse` takes, plus ``tomorrow``, ``in 3 days``,
    ``2 weeks from now``, ``next week``, org's ``+3d``, a weekday
    (``friday``, ``next friday``, ``last friday``, ``this friday``), a month
    and day (``dec 25``, ``25 December 2026``), and any of the day forms
    followed by a time: ``tomorrow 3pm``, ``fri 14:30``, ``dec 25 noon``.
    """
    now = now or datetime.now()
    text = " ".join(spec.strip().lower().split())
    if not text:
        raise DateError("empty date")

    offset = _ORG_OFFSET_RE.match(text)
    if offset:
        sign, count, letter = offset.groups()
        moment = _ahead(now, -int(count) if sign == "-" else int(count), _ORG_UNITS[letter])
        assert moment is not None
        return moment

    for pattern in (_FUTURE_IN_RE, _FUTURE_FROM_RE):
        match = pattern.match(text)
        if match:
            moment = _ahead(now, _count(match.group(1)), match.group(2))
            if moment:
                return moment

    match = _NEXT_UNIT_RE.match(text)
    if match:
        moment = _ahead(now, 1, match.group(1))
        if moment:
            return moment

    day = _named_day(text, now.date())
    if day:
        return Moment(datetime(day.year, day.month, day.day))

    suffix = _TIME_SUFFIX_RE.match(text)
    if suffix:
        clock = _time_of_day(suffix)
        # A bare time of day means today.
        day = _named_day(suffix.group(1) or "today", now.date()) if clock else None
        if day and clock:
            return Moment(datetime(day.year, day.month, day.day, *clock), timed=True)

    try:
        value = parse(spec, now=now)
    except DateError:
        raise DateError(
            f"unrecognised date: {spec!r}\n"
            "expected YYYY-MM-DD, 'tomorrow', 'friday', 'dec 25', "
            "'in 3 days', 'next week', '+2d', 'N days ago', "
            "optionally followed by a time such as '3pm' or '14:30'"
        ) from None
    return Moment(value, timed=_names_a_time(text))


def _names_a_time(text: str) -> bool:
    """Whether a spec :func:`parse` accepted carries a time of day."""
    text = " ".join(text.replace(".", " ").split())
    if text == "now" or ":" in text:
        return True
    match = _RELATIVE_RE.match(text) or _LAST_RE.match(text)
    if match:
        seconds = _seconds_per(match.group(match.lastindex))
        return seconds is not None and seconds < 86400
    return False


def format_org(moment: Moment, active: bool = True) -> str:
    """MOMENT as an org timestamp: ``<2026-11-12 Thu>``, or ``[...]`` if inactive."""
    value = moment.value
    inside = f"{value:%Y-%m-%d} {_DAY_ABBR[value.weekday()]}"
    if moment.timed:
        inside += f" {value:%H:%M}"
    return f"<{inside}>" if active else f"[{inside}]"
