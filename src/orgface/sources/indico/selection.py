# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Which Indico sites there are, and which parts of them to slurp.

Two kinds of table in the config file say it.  An *instance* is a site and
the user's identity there::

    [slurp.indico.instance.fnal]
    url = "https://indico.fnal.gov"
    email = "bv@bnl.gov"
    username = "bv"
    token_passname = "indico/fnal"

A *view* is a piece of a site to keep, and how much of it::

    [slurp.indico.view.fnal-experiments]
    instance = "fnal"
    category = [10]            # this category and everything below it
    detail = "events"          # just the events; "agenda" adds the timetable
    since = "incremental"      # from where the last slurp of this view left off

Running a view adds to what earlier runs of any view kept; see
:mod:`.core`.  This module only reads the tables, completely and
strictly: a misspelt key is an error, not something quietly ignored.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from ...config import ConfigError, parse_size

#: How much of an event a view keeps.
DETAILS = ("events", "agenda")

#: Which of the attachments a view downloads.
MATERIALS = ("none", "mine", "all")

_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")

_INSTANCE_KEYS = (
    "url", "email", "username", "names", "user_agent", "pause",
    "token", "token_passname", "dashboard_token", "dashboard_token_passname", "api_key", "api_key_passname", "secret_key", "secret_key_passname",
)
_VIEW_KEYS = (
    "instance", "category", "event", "favorites", "managing", "mine", "title", "detail", "materials", "types",
    "max_size", "since", "first", "until", "lookback", "window", "settle",
)


@dataclass(frozen=True)
class Instance:
    """One Indico site, and who the user is there."""

    name: str
    url: str
    #: Email addresses, any of which may be the user's on this site.
    emails: tuple[str, ...] = ()
    username: str | None = None
    #: Names as the site writes them, such as ``Viren, Brett``, for an event that hides emails.
    names: tuple[str, ...] = ()
    user_agent: str | None = None
    #: Milliseconds between requests, in place of the general setting.
    pause: int | None = None
    token: str | None = None
    token_passname: str | None = None
    #: A token with the scope ``read:everything``, for looking up the user's favorite and
    #: managed categories only, so that the token for the rest can stay narrow.
    dashboard_token: str | None = None
    dashboard_token_passname: str | None = None
    api_key: str | None = None
    api_key_passname: str | None = None
    secret_key: str | None = None
    secret_key_passname: str | None = None


@dataclass(frozen=True)
class View:
    """A piece of one or more sites to slurp."""

    name: str
    #: Sites it applies to; none named means every site.
    instances: tuple[str, ...] = ()
    #: Categories, each with everything below it.  None named and no events: the whole site.
    categories: tuple[int, ...] = ()
    #: Single events, wherever they are.
    events: tuple[int, ...] = ()
    #: Also the categories the user has favorited on the site (looked up each time).
    favorites: bool = False
    #: Also the categories the user has management rights in on the site.
    managing: bool = False
    #: Keep only events the user chairs, speaks at or authors.
    mine: bool = False
    #: Keep only events with a title that matches (a regular expression, anywhere in it).
    title: str | None = None
    detail: str = "events"
    materials: str = "none"
    #: Download only files of these kinds: extensions (``pdf``) or media types.
    types: tuple[str, ...] = ()
    #: Download no file bigger than this many bytes.
    max_size: int | None = 50_000_000
    since: str = "all"
    #: Where ``since = "incremental"`` starts when the view has not been run before.
    first: str = "all"
    until: str = "+1y"
    #: Days before where the last slurp left off that ``since = "incremental"`` starts from.
    lookback: int = 14
    #: Days of events asked for at a time.
    window: int = 366
    #: An event that ended this many days before its agenda was last fetched is not asked
    #: for again; None asks for every agenda in the span, every time.
    settle: int | None = None

    @property
    def scoped(self) -> bool:
        """Whether the view says where to look; if not, it means the whole site."""
        return bool(self.categories or self.events or self.favorites or self.managing)

    @property
    def needs_agenda(self) -> bool:
        """Whether the events must be fetched with their timetables."""
        return self.detail == "agenda" or self.mine or self.materials != "none"


# -- reading the tables -------------------------------------------------------


def _table(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConfigError(f"{where} must be a table")
    return value


def _names(table: Mapping[str, Any], where: str) -> None:
    for name in table:
        if not _NAME.fullmatch(name) or "~" in name:
            raise ConfigError(f"{where}: {name!r} is not a usable name; use letters, digits, _ . -")


def _strings(value: Any, where: str) -> tuple[str, ...]:
    """A string or a list of strings, as a tuple."""
    if isinstance(value, str):
        return (value,)
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return tuple(value)
    raise ConfigError(f"{where} must be a string or a list of strings")


def _numbers(value: Any, where: str) -> tuple[int, ...]:
    """A number or a list of numbers; an event or category is given by its number."""
    items = value if isinstance(value, list) else [value]
    try:
        if any(isinstance(item, bool) for item in items):
            raise ValueError
        return tuple(int(item) for item in items)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{where} must be a number or a list of numbers") from exc


def _scalar(value: Any, kind: type, where: str) -> Any:
    if isinstance(value, bool) is not (kind is bool) or not isinstance(value, kind):
        raise ConfigError(f"{where} must be {'true or false' if kind is bool else 'a ' + kind.__name__}")
    return value


def parse_instances(value: Any) -> dict[str, Instance]:
    """The ``instance`` table: one sub-table for each site."""
    if value is None:
        return {}
    table = _table(value, "[slurp.indico.instance]")
    _names(table, "[slurp.indico.instance]")
    found: dict[str, Instance] = {}
    for name, raw in table.items():
        where = f"[slurp.indico.instance.{name}]"
        raw = _table(raw, where)
        for key in set(raw) - set(_INSTANCE_KEYS):
            raise ConfigError(f"{where}: unknown key {key!r}; known keys: {', '.join(_INSTANCE_KEYS)}")
        if "url" not in raw:
            raise ConfigError(f"{where}: url is needed")
        url = _scalar(raw["url"], str, f"{where} url").rstrip("/")
        if not url.startswith(("https://", "http://")):
            raise ConfigError(f"{where}: url must start with https://")
        strings = {
            key: _scalar(raw[key], str, f"{where} {key}")
            for key in _INSTANCE_KEYS
            if key in raw and key not in ("url", "email", "names", "pause")
        }
        found[name] = Instance(
            name=name,
            url=url,
            emails=tuple(e.strip().lower() for e in _strings(raw.get("email", []), f"{where} email")),
            names=_strings(raw.get("names", []), f"{where} names"),
            pause=_scalar(raw["pause"], int, f"{where} pause") if "pause" in raw else None,
            **strings,
        )
    return found


def parse_views(value: Any, instances: Mapping[str, Instance] | None = None) -> dict[str, View]:
    """The ``view`` table: one sub-table for each view.

    ``instances``, if given, are the sites the views may name.
    """
    if value is None:
        return {}
    table = _table(value, "[slurp.indico.view]")
    _names(table, "[slurp.indico.view]")
    found: dict[str, View] = {}
    for name, raw in table.items():
        where = f"[slurp.indico.view.{name}]"
        raw = _table(raw, where)
        for key in set(raw) - set(_VIEW_KEYS):
            raise ConfigError(f"{where}: unknown key {key!r}; known keys: {', '.join(_VIEW_KEYS)}")
        found[name] = _view(name, raw, where, instances)
    return found


def _view(name: str, raw: Mapping[str, Any], where: str, instances: Mapping[str, Instance] | None) -> View:
    chosen = _strings(raw.get("instance", []), f"{where} instance")
    for site in chosen:
        if instances is not None and site not in instances:
            raise ConfigError(
                f"{where}: no instance {site!r}; the instances are {', '.join(instances) or 'none'}"
            )
    detail = _scalar(raw.get("detail", "events"), str, f"{where} detail")
    if detail not in DETAILS:
        raise ConfigError(f"{where}: detail must be one of {', '.join(DETAILS)}, not {detail!r}")
    materials = raw.get("materials", "none")
    if materials is True:
        materials = "all"
    elif materials is False:
        materials = "none"
    if materials not in MATERIALS:
        raise ConfigError(f"{where}: materials must be one of {', '.join(MATERIALS)}, not {materials!r}")
    title = raw.get("title")
    if title is not None:
        try:
            re.compile(_scalar(title, str, f"{where} title"))
        except re.error as exc:
            raise ConfigError(f"{where}: title is not a regular expression: {exc}") from exc
    try:
        max_size = parse_size(raw["max_size"]) if "max_size" in raw else View.max_size
    except ConfigError as exc:
        raise ConfigError(f"{where} max_size: {exc}") from exc
    view = View(
        name=name,
        instances=chosen,
        categories=_numbers(raw["category"], f"{where} category") if "category" in raw else (),
        events=_numbers(raw["event"], f"{where} event") if "event" in raw else (),
        favorites=_scalar(raw.get("favorites", False), bool, f"{where} favorites"),
        managing=_scalar(raw.get("managing", False), bool, f"{where} managing"),
        mine=_scalar(raw.get("mine", False), bool, f"{where} mine"),
        title=title,
        detail=detail,
        materials=materials,
        types=tuple(t.lower().lstrip(".") for t in _strings(raw.get("types", []), f"{where} types")),
        max_size=max_size,
        since=_scalar(raw.get("since", "all"), str, f"{where} since"),
        first=_scalar(raw.get("first", "all"), str, f"{where} first"),
        until=_scalar(raw.get("until", "+1y"), str, f"{where} until"),
        lookback=_scalar(raw.get("lookback", 14), int, f"{where} lookback"),
        window=_scalar(raw.get("window", 366), int, f"{where} window"),
        settle=_days(raw.get("settle"), f"{where} settle"),
    )
    if view.window < 1 or view.lookback < 0:
        raise ConfigError(f"{where}: window must be at least 1 day and lookback at least 0")
    for key, spec in (("since", view.since), ("first", view.first), ("until", view.until)):
        try:
            when(spec, date(2000, 1, 1), None, incremental=key == "since")
        except ConfigError as exc:
            raise ConfigError(f"{where} {key}: {exc}") from exc
    return view


def _days(value: Any, where: str) -> int | None:
    """A number of days given as ``30d``, ``4w``, ``1y`` or a bare number; ``never`` or None for none."""
    if value is None or value is False or (isinstance(value, str) and value.strip().lower() in {"never", "none", ""}):
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    found = _RELATIVE.fullmatch(str(value).strip().lower())
    if not found or found.group(1) == "-":
        raise ConfigError(f"{where} must be a span such as 30d, 4w or 1y, or never")
    return int(found.group(2)) * _UNIT_DAYS[found.group(3)]


# -- days ---------------------------------------------------------------------

_RELATIVE = re.compile(r"([+-]?)(\d+)\s*([dwmy])")
_UNIT_DAYS = {"d": 1, "w": 7, "m": 30, "y": 365}


def when(spec: str, today: date, last: date | None, *, incremental: bool = False) -> date | None:
    """The day a ``since`` or ``until`` means; None means no bound.

    ``spec`` is ``all`` (no bound), ``today``, a date such as ``2025-03-01``,
    or a number of days, weeks, months or years from today: ``-90d`` is
    ninety days ago (a bare ``90d`` too, for ``since``), ``+1y`` a year from now.
    ``incremental`` (for ``since``) is where ``last``, the day of the last
    slurp, left off, or no bound if there was none.
    """
    text = spec.strip().lower()
    if text == "all":
        return None
    if text == "today":
        return today
    if text == "incremental":
        if not incremental:
            raise ConfigError("incremental only makes sense for since")
        return last
    found = _RELATIVE.fullmatch(text)
    if found:
        sign, number, unit = found.groups()
        delta = timedelta(days=int(number) * _UNIT_DAYS[unit])
        return today + delta if sign == "+" else today - delta
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ConfigError(
            f"{spec!r} is not all, today, incremental, a date such as 2025-03-01, or a span such as -90d or +1y"
        ) from exc
