# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""A barebones client of the InspireHEP web API.

pyinspirehep exists but does not return the records as the API gives them,
which is what a slurp wants to keep, so this does just enough by itself:
one GET with retries, and following a search from page to page.  It needs
nothing but the standard library, and knows nothing of orgface or Click.

The API is public and read-only, needs no key, and allows about 15 requests
every 5 seconds per address.  Answering ``429`` is how it says to slow
down; ``Retry-After`` says for how long.

https://github.com/inspirehep/rest-api-doc
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Iterator
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, urlopen

log = logging.getLogger(__name__)

API = "https://inspirehep.net/api"

#: HTTP statuses worth another try: too many requests, and a server having a bad moment.
RETRY = frozenset({429, 500, 502, 503, 504})

#: The most hits a page may hold.
MAX_PAGE = 250


class InspireError(Exception):
    """The API could not be asked, or did not answer in a way that makes sense."""


class Client:
    """Asks the InspireHEP API for JSON.

    ``pause`` is kept between successive requests to stay inside the rate
    limit.  ``sleep`` is the clock to wait with, so a test need not wait.
    """

    def __init__(
        self,
        base: str = API,
        *,
        timeout: float = 60.0,
        retries: int = 5,
        pause: float = 0.4,
        user_agent: str = "orgface (https://github.com/brettviren/orgface)",
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.base = base.rstrip("/")
        self.timeout = timeout
        self.retries = retries
        self.pause = pause
        self.user_agent = user_agent
        self._sleep = sleep
        self.requests = 0

    # -- one request

    def url(self, path: str, **params: Any) -> str:
        """The URL of ``path`` below the base, with ``params`` encoded.

        Spaces become ``%20`` and ``$`` is encoded: the API refuses a query
        that is not properly encoded.  A list is joined with commas, as
        ``fields`` takes it.  A parameter that is None is left out.
        """
        wanted = {
            key: ",".join(value) if isinstance(value, (list, tuple)) else value
            for key, value in params.items()
            if value is not None
        }
        url = f"{self.base}/{path.strip('/')}"
        if wanted:
            url += "?" + urlencode(wanted, quote_via=quote, safe=",")
        return url

    def fetch(self, url: str) -> Any:
        """GET ``url`` and decode the JSON, retrying what is worth retrying."""
        for attempt in range(self.retries + 1):
            self._sleep(self.pause)
            self.requests += 1
            log.debug("GET %s", url)
            request = Request(url, headers={"Accept": "application/json", "User-Agent": self.user_agent})
            try:
                with urlopen(request, timeout=self.timeout) as response:
                    return json.load(response)
            except HTTPError as exc:
                if exc.code not in RETRY or attempt == self.retries:
                    raise InspireError(f"{url}: {exc.code} {exc.reason}{_detail(exc)}") from exc
                wait = _retry_after(exc, attempt)
                log.info("%s answered %d; waiting %.1fs", url, exc.code, wait)
            except (URLError, TimeoutError, ConnectionError) as exc:
                if attempt == self.retries:
                    raise InspireError(f"{url}: {exc}") from exc
                wait = 2.0 ** attempt
                log.info("%s: %s; waiting %.1fs", url, exc, wait)
            except json.JSONDecodeError as exc:
                raise InspireError(f"{url}: the answer is not JSON: {exc}") from exc
            self._sleep(wait)
        raise AssertionError("unreachable")  # pragma: no cover

    def get(self, path: str, **params: Any) -> Any:
        """The JSON at ``path``, e.g. ``get("authors/984608")``."""
        return self.fetch(self.url(path, **params))

    # -- the things the API offers

    def record(self, collection: str, recid: int | str, fields: list[str] | None = None) -> dict:
        """One record of ``collection`` by its control number."""
        return self.get(f"{collection}/{recid}", fields=fields)

    def search(
        self,
        collection: str,
        query: str,
        *,
        fields: list[str] | None = None,
        sort: str | None = None,
        size: int = MAX_PAGE,
    ) -> Iterator[dict]:
        """Every hit of a search, following the pages.

        The next page is where the answer says it is, but only on the same
        host as the base, so an answer cannot send the client elsewhere.
        """
        answer = self.get(collection, q=query, fields=fields, sort=sort, size=min(size, MAX_PAGE))
        total = answer["hits"]["total"]
        total = total["value"] if isinstance(total, dict) else total
        seen = 0
        while True:
            hits = answer["hits"]["hits"]
            yield from hits
            seen += len(hits)
            following = answer.get("links", {}).get("next")
            if not following or not hits:
                break
            if urlsplit(following).netloc != urlsplit(self.base).netloc:
                raise InspireError(f"the next page is on another host: {following}")
            answer = self.fetch(following)
        if seen != total:
            log.warning("%s %r: expected %d hits and got %d", collection, query, total, seen)

    def facets(self, collection: str, query: str, facet_name: str) -> dict:
        """The aggregations of a named facet over a search, e.g. ``citation-summary``."""
        return self.get(f"{collection}/facets", q=query, facet_name=facet_name)


def _detail(exc: HTTPError) -> str:
    """What the API said about its refusal, if it said anything in JSON."""
    try:
        body = json.loads(exc.read().decode("utf-8", "replace"))
    except (ValueError, OSError):
        return ""
    message = body.get("message") if isinstance(body, dict) else None
    return f" ({message})" if message else ""


def _retry_after(exc: HTTPError, attempt: int) -> float:
    """Seconds to wait: what the server asked for, else a growing wait."""
    asked = exc.headers.get("Retry-After") if exc.headers else None
    try:
        return max(0.0, float(asked)) if asked is not None else 2.0 ** attempt
    except ValueError:
        return 2.0 ** attempt
