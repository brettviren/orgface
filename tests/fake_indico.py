# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""A stand-in Indico site on localhost, for the client to talk to for real.

It has the habits of the real thing that a client has to cope with:

* a category lists the events below it as well, between ``from`` and ``to``
  days, counting an event that overlaps them;
* ``limit`` is applied *before* the events the caller may not see are
  removed, so a page can be short, or empty, with more to come;
* ``limit`` has a ceiling that depends on ``detail``;
* several events can be asked for at once, joined by ``-``;
* protected events and files need credentials, a bearer token or an API key;
* a user agent can be refused, as a gateway in front of a site does, and so can
  a request for certain events, with a page of HTML that is not the site's own words.
"""

from __future__ import annotations

import json
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Self
from urllib.parse import parse_qs, urlsplit

#: The ceilings of ``limit``, by ``detail``.
CEILING = {"events": 1000, "contributions": 500, "subcontributions": 500, "sessions": 100}

EMAIL_HASH = "800fd332a461d0669051f78e934d3e39"  # md5 of bv@bnl.gov


def person(name: str, email_hash: str | None = None) -> dict:
    last, _, first = name.partition(", ")
    return {"first_name": first, "last_name": last, "fullName": name, "id": "1", "emailHash": email_hash}


def day(text: str, time: str = "10:00:00") -> dict:
    return {"date": text, "time": time, "tz": "UTC"}


def attachment(number: int, name: str, *, size: int = 11, protected: bool = False, kind: str = "file") -> dict:
    record = {
        "_type": "attachment", "id": number, "title": name, "type": kind,
        "modified_dt": "2026-01-01T00:00:00+00:00", "is_protected": protected,
    }
    if kind == "file":
        record.update(filename=name, size=size, content_type="application/pdf", checksum=f"{number:032x}")
    else:
        record["link_url"] = "https://example.org/slides"
    return record


def contribution(number: int, title: str, speakers: list[dict], files: list[dict] = ()) -> dict:
    return {
        "_type": "Contribution", "id": str(number), "db_id": number, "title": title,
        "speakers": speakers, "primaryauthors": [], "coauthors": [], "session": None,
        "folders": [{"id": number, "title": "Slides", "attachments": list(files)}] if files else [],
        "material": [{"deprecated": True}],
        "subContributions": [],
    }


class FakeEvent:
    """One event, as the API gives it at each level of detail."""

    def __init__(
        self,
        number: int,
        title: str,
        start: str,
        end: str | None = None,
        *,
        category: int = 1,
        chairs: list[dict] = (),
        contributions: list[dict] = (),
        files: list[dict] = (),
        protected: bool = False,
        unlisted: bool = False,
    ) -> None:
        self.number = number
        self.start = start
        self.end = end or start
        self.category = category
        self.protected = protected
        self.unlisted = unlisted  # missing from category listings, though it can be asked for
        self.record = {
            "_type": "Conference", "id": str(number), "title": title, "description": "",
            "startDate": day(start), "endDate": day(self.end), "timezone": "UTC", "type": "meeting",
            "categoryId": category, "category": f"Category {category}", "url": f"https://x/event/{number}/",
            "chairs": list(chairs), "material": [{"deprecated": True}],
            "folders": [{"id": number, "title": None, "attachments": list(files)}] if files else [],
        }
        self.contributions = list(contributions)

    def at(self, detail: str) -> dict:
        record = dict(self.record)
        if detail != "events":
            record["contributions"] = self.contributions
        if detail == "sessions":
            record["sessions"] = [
                {"_type": "SessionSlot", "id": 1, "title": "Session", "conference": dict(self.record), "contributions": []}
            ]
        return record

    def overlaps(self, first: date, last: date) -> bool:
        return date.fromisoformat(self.start) <= last and date.fromisoformat(self.end) >= first


class FakeIndico:
    """A site: events in categories, a tree of categories, and who may see what.

    ``tree`` maps a category to its parent (0 is the root).  ``files`` maps
    the path of a file to its bytes.  ``token`` and ``api_key`` are the
    credentials that count; ``refused_agents`` the user agents that get 403.
    ``padding`` is how many events nobody may see are placed before each
    visible one, which is what makes pages short.
    """

    def __init__(
        self,
        events: list[FakeEvent],
        tree: dict[int, int] | None = None,
        files: dict[str, bytes] | None = None,
        *,
        token: str | None = None,
        api_key: str | None = None,
        refused_agents: tuple[str, ...] = (),
        padding: int = 0,
        favorites: dict[int, str] | None = None,
        managed: dict[int, str] | None = None,
        everything_token: str | None = None,
    ) -> None:
        self.events = {e.number: e for e in events}
        self.tree = tree or {1: 0}
        self.files = files or {}
        self.token = token
        self.api_key = api_key
        self.refused_agents = refused_agents
        self.padding = padding
        self.favorites = favorites or {}
        self.managed = managed or {}
        self.everything_token = everything_token  # the token that web pages accept; none: the usual one
        self.failures: dict[str, list] = {}
        self.redirect_to: str | None = None
        #: Events whose number in a request for events makes a gateway answer 403 in HTML.
        self.refused: set[int] = set()
        #: How many such answers to give before letting the request through; None: for ever.
        self.refusals: int | None = None
        self.requests: list[str] = []
        self.headers: list[dict[str, str]] = []
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._thread = threading.Thread(target=lambda: self._server.serve_forever(poll_interval=0.01), daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_port}"

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._server.shutdown()
        self._server.server_close()

    # -- what the site knows

    def path_of(self, category: int) -> list[dict]:
        """The steps from the root to a category, as the site writes them in ``additionalInfo``."""
        chain = [category]
        while self.tree.get(chain[0], 0) != 0:
            chain.insert(0, self.tree[chain[0]])
        return [{"id": 0, "name": "Home"}, *({"id": n, "name": f"Category {n}"} for n in chain)]

    def below(self, category: int) -> set[int]:
        found = {category}
        grew = True
        while grew:
            grew = False
            for child, parent in self.tree.items():
                if parent in found and child not in found:
                    found.add(child)
                    grew = True
        return found

    def in_category(self, category: int) -> list[FakeEvent]:
        """The events below a category, oldest first, every one of them."""
        wanted = self.below(category)
        return sorted((e for e in self.events.values() if e.category in wanted), key=lambda e: (e.start, e.number))

    # -- the server

    def _handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def _signed_in(self, query: dict) -> bool:
                if fake.token and self.headers.get("Authorization") == f"Bearer {fake.token}":
                    return True
                return bool(fake.api_key and query.get("apikey") == fake.api_key)

            def do_GET(self) -> None:
                fake.requests.append(self.path)
                fake.headers.append(dict(self.headers))
                parts = urlsplit(self.path)
                query = {k: v[0] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
                if self.headers.get("User-Agent", "") .startswith(fake.refused_agents) and fake.refused_agents:
                    self._send(403, {"message": "blocked"})
                    return
                failing = fake.failures.get(parts.path)
                if failing:
                    status = failing.pop(0)
                    status, retry_after = status if isinstance(status, tuple) else (status, None)
                    self._send(status, {"message": "go away"}, retry_after=retry_after)
                    return
                signed_in = self._signed_in(query)
                path = parts.path
                if path == "/api/user/":
                    self._send(200, {"id": 7, "full_name": "Brett Viren", "email": "bv@bnl.gov"} if signed_in else None)
                elif path in ("/user/api/favorites/categories", "/user/dashboard/") or path.endswith("/info"):
                    self._web(path)
                elif path.startswith("/export/categ/"):
                    self._category(int(path.split("/")[3].removesuffix(".json")), query, signed_in)
                elif path.startswith("/export/event/"):
                    self._events(path.split("/")[3].removesuffix(".json"), query, signed_in)
                elif path == "/go" and fake.redirect_to:
                    self.send_response(302)
                    self.send_header("Location", fake.redirect_to)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                elif path in fake.files:
                    if "protected" in path and not signed_in:
                        self._send(403, {"message": "login"})
                    else:
                        self._send_bytes(fake.files[path])
                else:
                    self._send(404, {"message": "no such thing"})

            def _web(self, path: str) -> None:
                """The pages of the web interface, which a token may use only with the scope for everything."""
                wanted = fake.everything_token or fake.token
                if not wanted or self.headers.get("Authorization") != f"Bearer {wanted}":
                    self._send(
                        403 if self.headers.get("Authorization") else 401,
                        {"error": "insufficient_scope", "error_description": "The request requires higher privileges"},
                    )
                    return
                if path == "/user/api/favorites/categories":
                    self._send(200, {str(n): {"id": n, "title": t, "url": f"{fake.url}/category/{n}/"} for n, t in fake.favorites.items()})
                elif path == "/user/dashboard/":
                    boxes = {n: (t, False) for n, t in fake.favorites.items()}
                    boxes.update({n: (t, True) for n, t in fake.managed.items()})
                    items = "".join(
                        f'<li class="category-box flexrow f-a-center"><div class="category-box-info">'
                        f'<a href="{fake.url}/category/{n}/">{t.replace("&", "&amp;")}</a>'
                        f'<span class="category-path"><ul><li>Home</li></ul></span></div>'
                        f'<span title="x" class="category-action right icon-{"medal" if managed else "star"} active"></span></li>'
                        for n, (t, managed) in sorted(boxes.items())
                    ) or '<li class="no-event"><span>You have no categories.</span></li>'
                    page = (
                        '<html><body><div class="dashboard-col"><div id="suggestedCategories"><ul><li class="category-box">'
                        f'<a href="{fake.url}/category/99/">Suggested</a></li></ul></div>'
                        f'<div id="yourCategories" class="dashboard-box"><h2>Your categories</h2><ul>{items}</ul></div>'
                        '<div class="dashboard-box"><h2>Happening</h2></div></div></body></html>'
                    )
                    data = page.encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                else:  # /category/N/info
                    number = int(path.split("/")[2])
                    chain = [number]
                    while fake.tree.get(chain[0], 0) != 0:
                        chain.insert(0, fake.tree[chain[0]])
                    steps = [{"id": 0, "title": "Home"}, *({"id": n, "title": f"Category {n}"} for n in chain)]
                    self._send(200, {"category": {"id": number, "path": steps}, "success": True})

            def _visible(self, event: FakeEvent, signed_in: bool) -> bool:
                return signed_in or not event.protected

            def _category(self, category: int, query: dict, signed_in: bool) -> None:
                detail = query.get("detail", "events")
                limit = int(query.get("limit", 1000))
                if limit > CEILING.get(detail, 0):
                    self._send(
                        400,
                        {"message": f"You can only request up to {CEILING.get(detail)} records per request"
                                    f" with the detail level '{detail}'"},
                    )
                    return
                offset = int(query.get("offset", 0))
                first = date.fromisoformat(query["from"]) if "from" in query else date.min
                last = date.fromisoformat(query["to"]) if "to" in query else date.max
                raw: list[FakeEvent | None] = []
                for event in fake.in_category(category):
                    if event.overlaps(first, last) and not event.unlisted:
                        raw += [None] * (fake.padding if event.protected is False else 0)
                        raw.append(event)
                page = raw[offset : offset + limit]  # the limit comes first ...
                shown = [e for e in page if e is not None and self._visible(e, signed_in)]  # ... then the filter
                self._send(
                    200,
                    {
                        "count": len(shown),
                        "results": [e.at(detail) for e in shown],
                        "additionalInfo": {
                            "eventCategories": [
                                {"categoryId": e.category, "path": fake.path_of(e.category)}
                                for e in shown
                            ]
                        },
                    },
                )

            def _events(self, numbers: str, query: dict, signed_in: bool) -> None:
                detail = query.get("detail", "events")
                if fake.refused & {int(n) for n in numbers.split("-")} and (fake.refusals is None or fake.refusals > 0):
                    if fake.refusals is not None:
                        fake.refusals -= 1
                    body = b"<html><head><title>Attention Required! | Cloudflare</title></head><body>Blocked</body></html>"
                    self.send_response(403)
                    self.send_header("Server", "cloudflare")
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                found = [
                    fake.events[int(n)] for n in numbers.split("-")
                    if int(n) in fake.events and self._visible(fake.events[int(n)], signed_in)
                ]
                self._send(200, {"count": len(found), "results": [e.at(detail) for e in reversed(found)]})

            def _send(self, status: int, body, retry_after=None) -> None:
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                if retry_after is not None:
                    self.send_header("Retry-After", str(retry_after))
                self.end_headers()
                self.wfile.write(data)

            def _send_bytes(self, data: bytes) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        return Handler

