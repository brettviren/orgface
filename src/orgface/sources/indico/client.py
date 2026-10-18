# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""A barebones client of the HTTP API of an Indico site.

Indico (https://getindico.io) is the event system of CERN and of many
laboratories and universities.  Each site is its own server with its own
users, so a client is made for one site, and a slurp makes several.

Not to be confused with ``indico-client`` on PyPI, which is the client of
indico.io, a machine learning company.  CERN's Indico has no maintained
Python client that returns the records as the API gives them, which is what
a slurp wants to keep, so this does just enough by itself.

What the site offers is the "legacy" export API, ``/export/...``:

``export/categ/ID.json``
    The events in a category *and all below it*.  ``detail`` says how much
    of each: ``events``, ``contributions``, ``subcontributions`` or
    ``sessions`` (the most: sessions with their contributions, and the
    contributions with their sub-contributions and attachments).
    ``from``/``to`` bound the days, ``limit``/``offset`` page.
``export/event/ID.json``
    One event, with the same ``detail``.
``api/user/``
    Who the credentials are for; ``null`` for no credentials.

**A page may be short and a later one not.**  The site applies ``limit``
before it removes the events the caller may not see, so on a site with many
protected events a page of 1000 may hold 40 and the next 300.  Only
a few empty pages in a row mean the end.  See :meth:`Client.events`.

**Credentials** come in two flavours, and a site may offer either or both:

``token``
    A personal access token, ``indp_...``, sent as a bearer token.  It has
    *scopes*; ``read:legacy_api`` is what the export API needs.
``api_key``
    The older key, sent as ``apikey=``.  With its ``secret_key`` too every
    request is signed, which a site can require.

Without either the site shows only what is public.  Some sites (FNAL's) put
a gateway before Indico that refuses the user agents of programs it does not
know, so the user agent is a setting.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import time
from collections.abc import Callable, Iterable, Iterator
from datetime import date, timedelta
from html.parser import HTMLParser
from typing import Any
from urllib.parse import quote_plus, urlsplit

from ...httpclient import JsonClient, RequestError

log = logging.getLogger(__name__)

__all__ = ["DETAILS", "Client", "IndicoError", "parse_dashboard_categories", "windows"]

#: The levels of ``detail`` this client uses, least first.
DETAILS = ("events", "subcontributions", "sessions")

#: The most events a page can ask for, by ``detail``; the site refuses more.
MAX_PAGE = {"events": 1000, "contributions": 500, "subcontributions": 500, "sessions": 100}

#: How many events to ask for at once by their numbers.
BATCH = 10

#: Pages in a row with nothing in them that mean there is nothing more.
EMPTY_PAGES = 3


class IndicoError(RequestError):
    """The site could not be asked, or did not answer in a way that makes sense."""


class Client(JsonClient):
    """Asks one Indico site for JSON, and for the files attached to events."""

    Error = IndicoError
    retry_gateway_403 = True

    def __init__(
        self,
        base: str,
        *,
        token: str | None = None,
        dashboard_token: str | None = None,
        api_key: str | None = None,
        secret_key: str | None = None,
        clock: Callable[[], float] = time.time,
        **options: Any,
    ) -> None:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        super().__init__(base, headers=headers, **options)
        self.token = token
        self.dashboard_token = dashboard_token
        self._options = options
        self.api_key = api_key
        self.secret_key = secret_key
        self._clock = clock
        #: Events that could not be had even by themselves, by number, and why.
        self.denied: dict[str, str] = {}

    @property
    def authenticated(self) -> bool:
        return bool(self.headers or self.api_key)

    # -- one request

    def url(self, path: str, **params: Any) -> str:
        """The URL of ``path`` below the site, with the credentials added.

        An API key is a parameter, and with a secret key the request is
        also timestamped and signed: the HMAC-SHA1 of the path and the
        sorted query.
        """
        url = self._url(path, **params)
        if path.endswith("/"):  # `api/user/` is not `api/user` to the site
            head, mark, query = url.partition("?")
            url = head + "/" + mark + query
        return url

    def _url(self, path: str, **params: Any) -> str:
        if not self.api_key:
            return super().url(path, **params)
        wanted = {k: v for k, v in params.items() if v is not None}
        wanted["apikey"] = self.api_key
        if self.secret_key:
            wanted["timestamp"] = int(self._clock())
        query = _query(wanted)
        if self.secret_key:
            path_text = "/" + path.strip("/")
            signature = hmac.new(
                self.secret_key.encode(), f"{path_text}?{query}".encode(), hashlib.sha1
            ).hexdigest()
            query += f"&signature={signature}"
        return f"{self.base}/{path.strip('/')}?{query}"

    def download(self, url: str, target):
        """Download a file of this site; refuse a file of any other.

        The credentials go with the request, so they must go nowhere else.
        """
        if urlsplit(url).netloc != urlsplit(self.base).netloc:
            raise self.Error(f"{url}: not a file of {self.base}")
        if self.api_key:
            url += ("&" if "?" in url else "?") + "apikey=" + quote_plus(self.api_key)
        return super().download(url, target)

    # -- the things the site offers

    def dashboard(self) -> Client:
        """A client for the pages of the user's dashboard, which the export API does not have.

        They are web pages, which a token may be used for only with the scope
        ``read:everything``.  That is a broad scope, so a ``dashboard_token`` can
        be kept for these alone; without one the usual token is tried.
        """
        token = self.dashboard_token or self.token
        if not token:
            raise IndicoError(
                "the favorite and managed categories need a token (with the scope read:everything); "
                "an API key is not accepted for them"
            )
        return Client(self.base, token=token, clock=self._clock, **self._options)

    def favorite_categories(self) -> dict[int, str]:
        """The categories the user has favorited, by number, with their titles."""
        answer = self.get("user/api/favorites/categories")
        if not isinstance(answer, dict):
            raise IndicoError(f"{self.base}: the favorite categories are not what was expected")
        return {int(number): str(info.get("title", number)) for number, info in answer.items()}

    def managed_categories(self) -> dict[int, str]:
        """The categories the user has management rights in, by number, with their titles.

        Only the dashboard says so: a list of "Your categories" of the favorited
        and the managed, the managed marked with a medal where the favorited
        have a star.  So it is read from the page.
        """
        page = self.fetch_text(self.url("user/dashboard/"))
        found = parse_dashboard_categories(page)
        if found is None:
            raise IndicoError(
                f"{self.base}/user/dashboard/: no \"Your categories\" in the page; the token may not be "
                "accepted for web pages (it needs read:everything), or Indico's dashboard has changed"
            )
        return {number: title for number, (title, managed) in found.items() if managed}

    def category_path(self, number: int) -> list[int] | None:
        """The numbers of the categories from the root down to this one, if the site says."""
        try:
            answer = self.get(f"category/{number}/info")
        except IndicoError:
            return None
        path = answer.get("category", {}).get("path") if isinstance(answer, dict) else None
        return [int(step["id"]) for step in path] if path else None

    def who(self) -> dict | None:
        """Who the credentials are for, or None when there are none that work."""
        answer = self.get("api/user/")
        return answer if isinstance(answer, dict) else None

    def event(self, event_id: int | str, detail: str = "events") -> dict | None:
        """One event as the site gives it, or None if there is none to be seen."""
        return next(self.events_by_number([event_id], detail), None)

    def events_by_number(
        self, numbers: Iterable[int | str], detail: str = "events", batch: int = BATCH
    ) -> Iterator[dict]:
        """The events with these numbers, a few to a request.

        The site takes numbers joined by ``-``.  An event that does not
        exist, or that the credentials do not allow to be seen, is
        not in the answer, and the order of the answer is the site's.

        A request the site refuses is split in two, and again, until the
        events it will not give are alone; those are noted in :attr:`denied`
        and left out, so one event cannot stop the rest.
        """
        wanted = [str(n) for n in numbers]
        for start in range(0, len(wanted), batch):
            yield from self._some(wanted[start : start + batch], detail, self.retries)

    def _some(self, numbers: list[str], detail: str, retries: int) -> Iterator[dict]:
        url = self.url(f"export/event/{'-'.join(numbers)}.json", detail=detail)
        try:
            answer = self.fetch(url, retries)
        except IndicoError as exc:
            if exc.status is None:  # it did not answer at all; asking again in pieces will not help
                raise
            if len(numbers) == 1:
                log.warning("event %s: %s", numbers[0], exc)
                self.denied[numbers[0]] = str(exc)
                return
            middle = len(numbers) // 2
            # the pieces are tried only once more: a bad event should not take minutes
            yield from self._some(numbers[:middle], detail, min(retries, 1))
            yield from self._some(numbers[middle:], detail, min(retries, 1))
            return
        yield from answer.get("results") or ()

    def events(
        self,
        category: int | str,
        since: date | None,
        until: date | None,
        detail: str = "events",
        *,
        window: int = 366,
        paths: dict[str, list[dict]] | None = None,
    ) -> Iterator[dict]:
        """The events of a category, and the categories below it, between two days.

        An event is included if any of its days is in the range, so an event
        can come from two windows; the caller keeps one.  The range is asked
        for in windows of ``window`` days, and each window page by page until
        :data:`EMPTY_PAGES` pages in a row are empty.  Where in the category tree
        each event's category is goes into ``paths``, by category number.
        """
        page = MAX_PAGE[detail]
        for first, last in windows(since, until, window):
            offset = empty = count = 0
            while empty < EMPTY_PAGES:
                answer = self.get(
                    f"export/categ/{category}.json", detail=detail, limit=page, offset=offset,
                    order="asc", **{"from": first.isoformat(), "to": last.isoformat()},
                )
                results = answer.get("results") or []
                empty = 0 if results else empty + 1
                if paths is not None:
                    for found in (answer.get("additionalInfo") or {}).get("eventCategories", ()):
                        paths[str(found["categoryId"])] = [
                            {"id": step["id"], "title": step["name"]}
                            for step in found.get("path", ())
                            if "id" in step and step["id"] is not None
                        ]
                count += len(results)
                yield from results
                offset += page
            log.info("category %s, %s to %s: %d events", category, first, last, count)


class _Dashboard(HTMLParser):
    """Finds the categories in the "Your categories" box of Indico's dashboard page."""

    def __init__(self) -> None:
        super().__init__()
        self.found: dict[int, tuple[str, bool]] | None = None
        self._depth = 0  # of divs, inside the box
        self._box = False
        self._item: dict[str, Any] | None = None
        self._lis = 0  # of list items inside the item: the path of a category is a list
        self._link: dict[str, Any] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        classes = (a.get("class") or "").split()
        if not self._box:
            if tag == "div" and a.get("id") == "yourCategories":
                self._box, self._depth, self.found = True, 1, {}
            return
        if tag == "div":
            self._depth += 1
        elif tag == "li" and "category-box" in classes:
            self._item, self._lis = {"id": None, "title": "", "managed": False}, 0
        elif tag == "li" and self._item is not None:
            self._lis += 1
        elif self._item is not None:
            if "icon-medal" in classes:
                self._item["managed"] = True
            elif tag == "a" and self._item["id"] is None:
                found = re.search(r"/category/(\d+)", a.get("href") or "")
                if found:
                    self._item["id"] = int(found.group(1))
                    self._link = self._item

    def handle_endtag(self, tag: str) -> None:
        if not self._box:
            return
        if tag == "a":
            self._link = None
        elif tag == "li" and self._item is not None and self._lis:
            self._lis -= 1
        elif tag == "li" and self._item is not None:
            if self._item["id"] is not None and self.found is not None:
                self.found[self._item["id"]] = (self._item["title"].strip(), self._item["managed"])
            self._item = None
        elif tag == "div":
            self._depth -= 1
            if self._depth == 0:
                self._box = False

    def handle_data(self, data: str) -> None:
        if self._link is not None:
            self._link["title"] += data


def parse_dashboard_categories(page: str) -> dict[int, tuple[str, bool]] | None:
    """The categories of "Your categories" in the dashboard page, by number: (title, managed).

    None if the page has no such box, which is not the same as an empty box.
    """
    parser = _Dashboard()
    parser.feed(page)
    return parser.found


def windows(since: date | None, until: date | None, days: int) -> Iterator[tuple[date, date]]:
    """Cover the days from ``since`` to ``until`` with ranges of about ``days``.

    A last range shorter than a quarter of that is joined to the one before it.
    Neither end need be known.  A missing ``since`` is the beginning of
    Indico's world: its first events are from the 1980s and few in number, so
    everything before 2000 is a single range.  A missing ``until`` is a year
    from now.
    """
    last = until or date.today() + timedelta(days=366)  # noqa: DTZ011 -- the user's own today
    first = since
    if first is None:
        end = min(last, date(1999, 12, 31))
        yield date(1970, 1, 1), end
        first = end + timedelta(days=1)
    pieces: list[tuple[date, date]] = []
    while first <= last:
        end = min(last, first + timedelta(days=days - 1))
        pieces.append((first, end))
        first = end + timedelta(days=1)
    # a short piece at the end costs as many requests as a long one: join it to the one before
    if len(pieces) > 1 and (pieces[-1][1] - pieces[-1][0]).days + 1 < days // 4:
        previous = pieces.pop(-2)
        pieces[-1] = (previous[0], pieces[-1][1])
    yield from pieces


def _query(params: dict[str, Any]) -> str:
    """The query as Indico signs it: sorted, and spaces as ``+``."""
    return "&".join(f"{quote_plus(str(k))}={quote_plus(str(v))}" for k, v in sorted(params.items()))
