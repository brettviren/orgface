# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""What the clients of web services have in common: patient, polite GETs.

A source that has no exporter of its own writes a small client, and every
such client needs the same things: a pause between requests, another try
when the service says it is busy, and a clear error when it is not
going to answer.  Those live here; what to ask, and how to make sense of
the answer, lives in the client.  Only the standard library is used.

A subclass sets :attr:`JsonClient.Error` to its own exception, so its
callers need not know this module exists.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

log = logging.getLogger(__name__)

#: HTTP statuses worth another try: too many requests, and a server having a bad moment.
RETRY = frozenset({429, 500, 502, 503, 504})

USER_AGENT = "orgface (https://github.com/brettviren/orgface)"


class RequestError(Exception):
    """The service could not be asked, or did not answer in a way that makes sense.

    ``status`` is the HTTP status it answered with, or None if it did not answer.
    """

    status: int | None = None


#: Request headers that must not follow a redirect to another host.
_CREDENTIALS = ("authorization", "cookie")


class _SafeRedirect(HTTPRedirectHandler):
    """Follow redirects, but keep credentials from going to another host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None and urlsplit(newurl).netloc != urlsplit(req.full_url).netloc:
            for name in list(redirected.headers):
                if name.lower() in _CREDENTIALS:
                    del redirected.headers[name]
        return redirected


class JsonClient:
    """Asks a web service for JSON, or for files.

    ``pause`` is kept before every request, to stay inside a rate limit.
    ``sleep`` is the clock to wait with, so a test need not wait.
    ``headers`` go with every request, such as an ``Authorization``.
    """

    Error: type[RequestError] = RequestError

    #: Whether a ``403`` that does not come in the service's own words is tried
    #: again.  A gateway in front of a service may refuse for a while, when it
    #: finds it is asked too often, and say so in HTML; the service itself
    #: says why it refuses in JSON, and that is for good.
    retry_gateway_403: bool = False

    def __init__(
        self,
        base: str,
        *,
        timeout: float = 60.0,
        retries: int = 5,
        pause: float = 0.4,
        user_agent: str = USER_AGENT,
        headers: dict[str, str] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.base = base.rstrip("/")
        self.timeout = timeout
        self.retries = retries
        self.pause = pause
        self.user_agent = user_agent
        self.headers = dict(headers or {})
        self._sleep = sleep
        self._opener = build_opener(_SafeRedirect)
        self.requests = 0

    # -- one request

    def url(self, path: str, **params: Any) -> str:
        """The URL of ``path`` below the base, with ``params`` encoded.

        Spaces become ``%20`` and ``$`` is encoded, for services that refuse
        a query that is not properly encoded.  A list is joined with commas.
        A parameter that is None is left out.
        """
        wanted = {
            key: ",".join(str(v) for v in value) if isinstance(value, (list, tuple)) else value
            for key, value in params.items()
            if value is not None
        }
        url = f"{self.base}/{path.strip('/')}"
        if wanted:
            url += "?" + urlencode(wanted, quote_via=quote, safe=",")
        return url

    def fetch(self, url: str, retries: int | None = None) -> Any:
        """GET ``url`` and decode the JSON, retrying what is worth retrying.

        ``retries`` is in place of the usual number of tries after the first.
        """

        def decode(response: Any) -> Any:
            try:
                return json.load(response)
            except json.JSONDecodeError as exc:
                raise self.Error(f"{url}: the answer is not JSON: {exc}") from exc

        return self._get(url, decode, "application/json", retries)

    def fetch_text(self, url: str, retries: int | None = None) -> str:
        """GET ``url`` and return the page, for a service that has no JSON for what is wanted."""

        def read(response: Any) -> str:
            charset = response.headers.get_content_charset() or "utf-8"
            return response.read().decode(charset, "replace")

        return self._get(url, read, "text/html", retries)

    def get(self, path: str, **params: Any) -> Any:
        """The JSON at ``path`` below the base."""
        return self.fetch(self.url(path, **params))

    def download(self, url: str, target: Path) -> tuple[int, str]:
        """GET ``url`` into the file ``target``; return its size and MD5.

        The file appears all at once, in a directory made for it, so there
        is never a half-written one.  An attempt that fails part way is
        started again from the beginning.
        """
        target.parent.mkdir(parents=True, exist_ok=True)

        def save(response: Any) -> tuple[int, str]:
            digest, size = hashlib.md5(usedforsecurity=False), 0
            handle, temporary = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
            try:
                with os.fdopen(handle, "wb") as stream:
                    while chunk := response.read(1 << 20):
                        stream.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
                umask = os.umask(0)
                os.umask(umask)
                os.chmod(temporary, 0o666 & ~umask)
                os.replace(temporary, target)
            except BaseException:
                Path(temporary).unlink(missing_ok=True)
                raise
            return size, digest.hexdigest()

        return self._get(url, save, "*/*")

    def _get(
        self, url: str, consume: Callable[[Any], Any], accept: str, retries: int | None = None
    ) -> Any:
        retries = self.retries if retries is None else retries
        for attempt in range(retries + 1):
            self._sleep(self.pause)
            self.requests += 1
            log.debug("GET %s", url)
            request = Request(
                url, headers={"Accept": accept, "User-Agent": self.user_agent, **self.headers}
            )
            try:
                with self._opener.open(request, timeout=self.timeout) as response:
                    return consume(response)
            except HTTPError as exc:
                said, own_words = _said(exc)
                again = exc.code in RETRY or (exc.code == 403 and self.retry_gateway_403 and not own_words)
                if not again or attempt == retries:
                    error = self.Error(f"{url}: {exc.code} {exc.reason}{said}")
                    error.status = exc.code
                    raise error from exc
                wait = _retry_after(exc, attempt)
                log.info("%s answered %d%s; waiting %.1fs", url, exc.code, said, wait)
            except (URLError, TimeoutError, ConnectionError) as exc:
                if attempt == retries:
                    raise self.Error(f"{url}: {exc}") from exc
                wait = 2.0**attempt
                log.info("%s: %s; waiting %.1fs", url, exc, wait)
            self._sleep(wait)
        raise AssertionError("unreachable")  # pragma: no cover


def _said(exc: HTTPError) -> tuple[str, bool]:
    """What the service said about its refusal, and whether it said it in its own words.

    A service's own words are a JSON ``message``.  Anything else, such as a
    page from a gateway, is summarised with who sent it, to help find out
    what is refusing.
    """
    try:
        raw = exc.read().decode("utf-8", "replace")
    except OSError:
        raw = ""
    try:
        body = json.loads(raw)
    except ValueError:
        body = None
    # a service's own words: Indico's API says `message`, its OAuth says `error_description`
    message = (
        next((body[k] for k in ("message", "error_description", "error") if body.get(k)), None)
        if isinstance(body, dict)
        else None
    )
    if message:
        return f" ({message})", True
    sender = (exc.headers.get("Server") if exc.headers else None) or ""
    title = re.search(r"<title[^>]*>(.*?)</title>", raw, re.IGNORECASE | re.DOTALL)
    text = (title.group(1) if title else re.sub(r"<[^>]+>", " ", raw)).split()
    summary = " ".join([*([f"from {sender}"] if sender else []), *text[:12]])
    return (f" (not in the service's own words: {summary})" if summary else ""), False


def _retry_after(exc: HTTPError, attempt: int) -> float:
    """Seconds to wait: what the server asked for, else a growing wait."""
    asked = exc.headers.get("Retry-After") if exc.headers else None
    try:
        return max(0.0, float(asked)) if asked is not None else 2.0**attempt
    except ValueError:
        return 2.0**attempt
