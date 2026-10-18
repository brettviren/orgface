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

import logging
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlsplit

from ...httpclient import RETRY, JsonClient, RequestError

__all__ = ["API", "MAX_PAGE", "RETRY", "Client", "InspireError"]

log = logging.getLogger(__name__)

API = "https://inspirehep.net/api"

#: The most hits a page may hold.
MAX_PAGE = 250


class InspireError(RequestError):
    """The API could not be asked, or did not answer in a way that makes sense."""


class Client(JsonClient):
    """Asks the InspireHEP API for JSON.

    ``pause`` is kept between successive requests to stay inside the rate
    limit.  ``sleep`` is the clock to wait with, so a test need not wait.
    """

    Error = InspireError

    def __init__(self, base: str = API, **options: Any) -> None:
        super().__init__(base, **options)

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

