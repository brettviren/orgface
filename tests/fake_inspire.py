# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""A stand-in InspireHEP API on localhost, for the client to talk to for real.

It answers the way the real API does where that matters here: a search has
``hits`` and, when there is more, ``links.next``; a record is fetched by
number; and a search must be properly URL-encoded.  The queries it knows are
spelt out by the test, so a test also says what the client must ask.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Self
from urllib.parse import parse_qs, quote, urlsplit


def hit(recid: int, metadata: dict, **extra) -> dict:
    """A record as the API gives it, with the parts a dump drops."""
    return {
        "id": str(recid),
        "created": "2000-01-01T00:00:00+00:00",
        "updated": "2026-01-01T00:00:00+00:00",
        "metadata": {"control_number": recid, **metadata},
        "links": {"json": f"https://inspirehep.net/api/x/{recid}?format=json"},
        "uuid": "u",
        **extra,
    }


class FakeInspire:
    """Records by collection and number, and searches by (collection, query).

    ``page`` is how many hits the server puts in a page whatever was asked.
    ``failures`` maps a path to the statuses to answer, in turn, before
    answering properly; a status may be ``(status, retry_after)``.
    """

    def __init__(
        self,
        records: dict[str, dict[int, dict]],
        searches: dict[tuple[str, str], list[int]] | None = None,
        facets: dict[tuple[str, str], dict] | None = None,
        page: int = 2,
    ) -> None:
        self.records = records
        self.searches = searches or {}
        self.facets = facets or {}
        self.page = page
        self.failures: dict[str, list] = {}
        self.requests: list[str] = []
        self.queries: list[tuple[str, str]] = []
        self.next_host: str | None = None
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._thread = threading.Thread(target=lambda: self._server.serve_forever(poll_interval=0.01), daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_port}/api"

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._server.shutdown()
        self._server.server_close()

    # -- the server

    def _handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:  # keep the test output quiet
                pass

            def do_GET(self) -> None:
                fake.requests.append(self.path)
                parts = urlsplit(self.path)
                path = parts.path.removeprefix("/api/").strip("/")
                failing = fake.failures.get(path)
                if failing:
                    status = failing.pop(0)
                    status, retry_after = status if isinstance(status, tuple) else (status, None)
                    self._send(status, {"message": "go away", "status": status}, retry_after=retry_after)
                    return
                query = {k: v[0] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
                if "$" in parts.query:
                    self._send(400, {"message": "Error trying to decode a non urlencoded string.", "status": 400})
                    return
                self._route(path, query, parts.query)

            def _route(self, path: str, query: dict, raw: str) -> None:
                segments = path.split("/")
                collection = segments[0]
                if len(segments) == 2 and segments[1] == "facets":
                    key = (collection, query.get("q", ""))
                    fake.queries.append(key)
                    self._send(200, fake.facets.get(key, {"aggregations": {}}))
                elif len(segments) == 2:
                    record = fake.records.get(collection, {}).get(int(segments[1]))
                    if record is None:
                        self._send(404, {"message": "PID does not exist.", "status": 404})
                    else:
                        self._send(200, record)
                elif len(segments) == 1:
                    key = (collection, query.get("q", ""))
                    fake.queries.append(key)
                    numbers = fake.searches.get(key, [])
                    self._search(collection, numbers, query)
                else:
                    self._send(404, {"message": "no such thing", "status": 404})

            def _search(self, collection: str, numbers: list[int], query: dict) -> None:
                page = int(query.get("page", 1))
                chosen = numbers[(page - 1) * fake.page : page * fake.page]
                answer: dict = {
                    "hits": {"hits": [fake.records[collection][n] for n in chosen], "total": len(numbers)},
                    "links": {"self": "x"},
                }
                if page * fake.page < len(numbers):
                    host = fake.next_host or f"127.0.0.1:{fake._server.server_port}"
                    rest = {**query, "page": str(page + 1)}
                    answer["links"]["next"] = (
                        f"http://{host}/api/{collection}/?"
                        + "&".join(f"{k}={quote(v, safe=',')}" for k, v in rest.items())
                    )
                self._send(200, answer)

            def _send(self, status: int, body: dict, retry_after=None) -> None:
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                if retry_after is not None:
                    self.send_header("Retry-After", str(retry_after))
                self.end_headers()
                self.wfile.write(data)

        return Handler


# -- a small author, shaped like the real one

AUTHOR = 1001
ADVISOR = 1002
STUDENT = 1003
EXPERIMENT = 2001  # as the profile and a paper both know it
OTHER_EXPERIMENT = 2002  # known only to a paper
GONE = 2999  # an experiment record that no longer exists
INSTITUTION = 3001
SCHOOL = 3002


def ref(collection: str, recid: int) -> dict:
    return {"$ref": f"https://inspirehep.net/api/{collection}/{recid}"}


def paper(recid: int, title: str, date: str, **metadata) -> dict:
    return hit(
        recid,
        {
            "titles": [{"title": title}],
            "texkeys": [f"Doe:{recid}abc"],
            "earliest_date": date,
            "document_type": ["article"],
            "citation_count": 10,
            "citation_count_without_self_citations": 7,
            "author_count": 3,
            "first_author": {"full_name": "Doe, J."},
            **metadata,
        },
    )


def author_world(page: int = 2) -> FakeInspire:
    """The records of one author, with the searches that find them."""
    records = {
        "authors": {
            AUTHOR: hit(
                AUTHOR,
                {
                    "name": {"value": "Roe, Richard", "preferred_name": "Richard Roe"},
                    "ids": [{"schema": "INSPIRE BAI", "value": "R.Roe.1"}, {"schema": "ORCID", "value": "0000-0001-2345-6789"}],
                    "status": "active",
                    "positions": [
                        {"institution": "Lab", "record": ref("institutions", INSTITUTION), "rank": "SENIOR", "start_date": "2000", "current": True},
                        {"institution": "School", "record": ref("institutions", SCHOOL), "rank": "PHD", "start_date": "1993", "end_date": "2000"},
                    ],
                    "advisors": [{"name": "Poe, Edgar", "record": ref("authors", ADVISOR), "degree_type": "phd"}],
                    "project_membership": [
                        {"name": "EXP-1", "record": ref("experiments", EXPERIMENT), "current": True},
                        {"name": "EXP-0", "record": ref("experiments", GONE), "current": False},
                    ],
                },
            ),
            STUDENT: hit(
                STUDENT,
                {
                    "name": {"value": "Moe, Mary"},
                    "advisors": [{"name": "Roe, Richard", "record": ref("authors", AUTHOR), "degree_type": "phd"}],
                    "positions": [{"institution": "Lab", "rank": "PHD", "start_date": "2018", "end_date": "2022"}],
                },
            ),
        },
        "literature": {
            1: paper(1, "First", "2020-05-06", collaborations=[{"value": "ExpOne", "record": ref("experiments", EXPERIMENT)}]),
            2: paper(2, "Second", "2021-02", collaborations=[{"value": "Other"}], accelerator_experiments=[{"legacy_name": "EXP-2", "record": ref("experiments", OTHER_EXPERIMENT)}]),
            3: paper(3, "Third", "2022", texkeys=[]),
        },
        "experiments": {
            EXPERIMENT: hit(EXPERIMENT, {"legacy_name": "EXP-1", "long_name": "Experiment One", "collaboration": {"value": "ExpOne"}}),
            OTHER_EXPERIMENT: hit(OTHER_EXPERIMENT, {"legacy_name": "EXP-2", "long_name": "Experiment Two"}),
        },
        "institutions": {
            INSTITUTION: hit(INSTITUTION, {"legacy_ICN": "Lab", "addresses": [{"cities": ["Town"], "country": "Nowhere"}]}),
            SCHOOL: hit(SCHOOL, {"legacy_ICN": "School"}),
        },
        "seminars": {
            4001: hit(4001, {"title": {"title": "A talk"}, "start_datetime": "2024-01-02T15:00:00.000000", "timezone": "Europe/Zurich", "speakers": [{"name": "Roe, Richard", "record": ref("authors", AUTHOR)}]}),
        },
    }
    searches = {
        ("authors", 'ids.value:"R.Roe.1"'): [AUTHOR],
        ("authors", 'ids.value:"0000-0001-2345-6789"'): [AUTHOR],
        ("authors", 'ids.value:"Roe"'): [AUTHOR, ADVISOR],
        ("literature", f"authors.recid:{AUTHOR}"): [3, 2, 1],
        ("seminars", f"speakers.record.$ref:{AUTHOR}"): [4001],
        ("authors", f"advisors.record.$ref:{AUTHOR}"): [STUDENT],
    }
    records["authors"][ADVISOR] = hit(ADVISOR, {"name": {"value": "Poe, Edgar"}})
    facets = {
        ("literature", f"authors.recid:{AUTHOR}"): {
            "aggregations": {"citation_summary": {"h-index": {"value": {"all": 2, "published": 1}}}},
        },
    }
    return FakeInspire(records, searches, facets, page=page)
