# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Indico: keeping parts of several sites as a journal, and making org of it.

Indico (https://getindico.io) is a site, and there are many: CERN's, FNAL's,
BNL's.  Unlike a person's profile on a service, a site is far too big to
keep whole, and what is wanted of it varies: a category's events and no
more, the timetables of some weeks, the slides of one workshop.  So
slurping is driven by *views* (see :mod:`.selection`), and what a view
fetches is *added to* what earlier views fetched.

**The journal.**  Every run of a view on a site writes one file
to ``DIRECTORY/journal``, named for when, where and what, such as
``20261018T112233Z~fnal~experiments.json``.  A file is never changed
afterwards and nothing is deleted, so the journal says what was seen
when.  It holds ``format`` (1), ``fetched``, ``instance``, ``url``,
``view``, the ``selection`` made, ``identity``, the ``user`` the
credentials are for, the paths of the ``categories`` seen, the ``events``
as the site gave them, a list of the ``files`` considered for download, and
the ``denied`` events: those the site refused to give, with its reason.

Each event says how much of it was fetched, ``detail`` being ``events``
(the event itself, its chairs and the files attached to it) or
``sessions`` (also the timetable: sessions, contributions, their speakers
and files).  Records are kept as the API gave them, minus the deprecated
``material`` that repeats the attached files, and the copy of the whole
event each session carries.

**Combining.**  Reading the journal is HPI's job (``my.indico``).  For each
event the *newest observation* of each part wins: its description, dates
and chairs from the newest, its timetable from the newest that has one.  So a
view that fetched only events does not hide a timetable an earlier view
fetched, and a later view that updates events does not lose it.

**Files** go to ``DIRECTORY/files/INSTANCE/eEVENT/aATTACHMENT-CHECKSUM/NAME``.
A file whose checksum is unchanged is not fetched again, one that changed
is kept beside the old.  They are not in the journal's directory, which HPI
reads whole.

Nothing in this module needs orger or HPI until it is asked to use them.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from ... import dumps, hpi, passstore
from ...config import ConfigError, parse_int, parse_path
from .. import setting
from .client import Client, IndicoError
from .selection import Instance, View, parse_instances, parse_views, when

log = logging.getLogger(__name__)

FORMAT = 1

#: What the API calls the level of detail that includes the timetable.
AGENDA = "sessions"


class IndicoSourceError(Exception):
    """Something the user can act on went wrong."""


SLURP_SETTINGS = (
    setting(
        "slurp", "indico", "directory", None, parse_path,
        "Where the journal and the downloaded files go; defaults under the XDG data directory.",
    ),
    setting(
        "slurp", "indico", "pause", 300, parse_int,
        "Milliseconds to wait between requests; a site may override it.",
    ),
    setting(
        "slurp", "indico", "instance", None, parse_instances,
        "The sites: a table for each, such as [slurp.indico.instance.fnal] with url, email, username, "
        "token_passname.",
    ),
    setting(
        "slurp", "indico", "view", None, parse_views,
        "What to keep: a table for each, such as [slurp.indico.view.talks] with instance, category, "
        "event, mine, detail, materials, since.",
    ),
)

ORGER_SETTINGS = hpi.orger_settings("indico", "indico.org")


# -- configuration --------------------------------------------------------------


def journal_directory(settings: dict[str, Any]) -> Path:
    return _root(settings) / "journal"


def files_directory(settings: dict[str, Any]) -> Path:
    return _root(settings) / "files"


def _root(settings: dict[str, Any]) -> Path:
    return dumps.data_directory(settings["directory"], "slurp", "indico")


def load(settings: dict[str, Any]) -> tuple[dict[str, Instance], dict[str, View]]:
    """The sites and views the configuration describes, checked against each other."""
    instances: dict[str, Instance] = settings["instance"] or {}
    views: dict[str, View] = settings["view"] or {}
    for view in views.values():
        for name in view.instances:
            if name not in instances:
                raise IndicoSourceError(
                    f"[slurp.indico.view.{view.name}]: no instance {name!r}; "
                    f"the instances are {', '.join(instances) or 'none'}"
                )
    return instances, views


def select(
    instances: dict[str, Instance],
    views: dict[str, View],
    names: Iterable[str] = (),
    only: Iterable[str] = (),
    extra: View | None = None,
) -> list[tuple[Instance, View]]:
    """Each site that each chosen view applies to, as pairs to run.

    ``names`` are views of the configuration, all of them if none are
    given and there is no ``extra``, a view made on the command line.
    ``only`` limits the sites.
    """
    names = list(names)
    unknown = [n for n in names if n not in views]
    if unknown:
        raise IndicoSourceError(f"no view {unknown[0]!r}; the views are {', '.join(views) or 'none'}")
    only = list(only)
    for site in only:
        if site not in instances:
            raise IndicoSourceError(f"no instance {site!r}; the instances are {', '.join(instances) or 'none'}")
    chosen = [views[n] for n in names] or ([] if extra else list(views.values()))
    if extra:
        chosen.append(extra)
    if not chosen:
        raise IndicoSourceError(
            "nothing to slurp: define a view under [slurp.indico.view.NAME] in the config, "
            "or give --category or --event"
        )
    return [
        (instances[site], view)
        for view in chosen
        for site in (view.instances or tuple(instances))
        if not only or site in only
    ]


def client_for(
    instance: Instance, settings: dict[str, Any], *, user_agent: str | None = None, dashboard: bool = False
) -> Client:
    """A client of one site, with the credentials found wherever they were configured.

    The token for the dashboard is looked for only if ``dashboard`` says it will be used.
    """
    try:
        token = passstore.secret(instance.token, instance.token_passname)
        dashboard_token = (
            passstore.secret(instance.dashboard_token, instance.dashboard_token_passname) if dashboard else None
        )
        api_key = passstore.secret(instance.api_key, instance.api_key_passname)
        secret_key = passstore.secret(instance.secret_key, instance.secret_key_passname)
    except passstore.PassError as exc:
        raise IndicoSourceError(f"{instance.name}: {exc}") from exc
    options: dict[str, Any] = {}
    agent = instance.user_agent or user_agent
    if agent:
        options["user_agent"] = agent
    pause = instance.pause if instance.pause is not None else settings["pause"]
    return Client(
        instance.url, token=token, dashboard_token=dashboard_token, api_key=api_key, secret_key=secret_key,
        pause=max(0, pause or 0) / 1000, **options,
    )


# -- who is the user --------------------------------------------------------------


@dataclass(frozen=True)
class Identity:
    """How the user shows up in the records of one site.

    Indico shows a person as a name and, when the person allows it, the
    MD5 of their email address.
    """

    hashes: frozenset[str] = frozenset()
    names: frozenset[str] = frozenset()
    username: str | None = None

    @classmethod
    def of(cls, instance: Instance) -> Identity:
        return cls(
            hashes=frozenset(hashlib.md5(e.encode(), usedforsecurity=False).hexdigest() for e in instance.emails),
            names=frozenset(n.strip().lower() for n in instance.names),
            username=instance.username,
        )

    def is_person(self, person: dict) -> bool:
        return (person.get("emailHash") in self.hashes if self.hashes else False) or (
            str(person.get("fullName", "")).strip().lower() in self.names
        )

    def as_dict(self) -> dict[str, Any]:
        return {"email_hashes": sorted(self.hashes), "names": sorted(self.names), "username": self.username}


def _people(record: dict, *keys: str) -> Iterator[dict]:
    for key in keys:
        for person in record.get(key) or ():
            if isinstance(person, dict):
                yield person


def contributions(event: dict) -> Iterator[dict]:
    """Every contribution of an event, wherever it is in the timetable."""
    seen: set[Any] = set()
    for holder in (event, *(event.get("sessions") or ())):
        for contribution in holder.get("contributions") or ():
            if contribution.get("id") not in seen:
                seen.add(contribution.get("id"))
                yield contribution


def _presenters(contribution: dict) -> Iterator[dict]:
    yield from _people(contribution, "speakers", "primaryauthors", "coauthors")
    for sub in contribution.get("subContributions") or ():
        yield from _people(sub, "speakers")


def is_mine(event: dict, identity: Identity) -> bool:
    """Whether the user chairs the event, or convenes, speaks or is an author at it."""
    if any(identity.is_person(p) for p in _people(event, "chairs")):
        return True
    for session in event.get("sessions") or ():
        if any(identity.is_person(p) for p in _people(session, "conveners")):
            return True
    return any(identity.is_person(p) for c in contributions(event) for p in _presenters(c))


# -- the journal --------------------------------------------------------------

_STAMP = "%Y%m%dT%H%M%SZ"
_JOURNAL_FILE = re.compile(r"(\d{8}T\d{6}Z)~([^~]+)~([^~]+)\.json")


def journal_name(when_: datetime, instance: str, view: str) -> str:
    return f"{when_.astimezone(UTC).strftime(_STAMP)}~{instance}~{view}.json"


def last_slurp(directory: Path, instance: str, view: str) -> datetime | None:
    """When the view was last run on the site, from the names of the journal files."""
    found: list[datetime] = []
    if directory.is_dir():
        for path in directory.iterdir():
            match = _JOURNAL_FILE.fullmatch(path.name)
            if match and match.group(2) == instance and match.group(3) == view:
                found.append(datetime.strptime(match.group(1), _STAMP).replace(tzinfo=UTC))
    return max(found, default=None)


def trim(event: dict) -> dict:
    """The event without what repeats what it holds elsewhere.

    ``material`` is the deprecated form of the attached files, and each
    session carries a copy of the whole event it is in.
    """
    event = {k: v for k, v in event.items() if k != "material"}
    if "sessions" in event:
        event["sessions"] = [{k: v for k, v in s.items() if k != "conference"} for s in event["sessions"]]
    for holder in (event, *event.get("sessions", ())):
        if "contributions" in holder:
            holder["contributions"] = [_trim_contribution(c) for c in holder["contributions"]]
    return event


def _trim_contribution(contribution: dict) -> dict:
    kept = {k: v for k, v in contribution.items() if k != "material"}
    if "subContributions" in kept:
        kept["subContributions"] = [
            {k: v for k, v in sub.items() if k != "material"} for sub in kept["subContributions"]
        ]
    return kept


# -- slurp ----------------------------------------------------------------------


@dataclass
class Result:
    """What running one view on one site came to."""

    instance: str
    view: str
    path: Path | None = None
    events: int = 0
    contributions: int = 0
    files: dict[str, int] = field(default_factory=dict)
    requests: int = 0
    #: Events the site would not give, though they were listed.
    denied: int = 0

    def summary(self) -> str:
        files = ", ".join(f"{n} {status}" for status, n in sorted(self.files.items()))
        parts = [f"{self.events} events"]
        if self.contributions:
            parts.append(f"{self.contributions} contributions")
        if files:
            parts.append(f"files: {files}")
        if self.denied:
            parts.append(f"{self.denied} events the site refused")
        return f"{self.instance}/{self.view}: " + ", ".join(parts) + f", {self.requests} requests"


def span(view: View, today: date, last: datetime | None) -> tuple[date | None, date | None]:
    """The first and last day of the events a run of the view looks at."""
    previous = last.date() - timedelta(days=view.lookback) if last else None
    try:
        first = when(view.first, today, None)
        return (
            when(view.since, today, previous if last else first, incremental=True),
            when(view.until, today, None),
        )
    except ConfigError as exc:
        raise IndicoSourceError(f"view {view.name}: {exc}") from exc


def resolve_categories(client: Client, view: View, progress: Callable[[str], None] = lambda message: None) -> tuple[int, ...]:
    """The categories a run of the view looks in, on this site.

    The view's own, and the user's favorites and managed categories if it asks
    for them.  Those are looked up on the site each time, since they change.
    A view that says where to look in no way at all means the whole site, which
    is the root category; one that asks for favorites and has none looks nowhere.

    A category inside another is left out, since listing the outer lists it too.
    """
    found: dict[int, str] = {number: "" for number in view.categories}
    if view.favorites or view.managing:
        try:
            dashboard = client.dashboard()
            if view.favorites:
                favorites = dashboard.favorite_categories()
                progress(f"{len(favorites)} favorite categories: {_names(favorites)}")
                found.update(favorites)
            if view.managing:
                managed = dashboard.managed_categories()
                progress(f"{len(managed)} managed categories: {_names(managed)}")
                found.update(managed)
            client.requests += dashboard.requests
        except IndicoError as exc:
            raise IndicoSourceError(str(exc)) from exc
        if not found and not view.events:
            log.warning("view %s: there are no favorite or managed categories to look in", view.name)
    elif not view.scoped:
        return (0,)
    return _outermost(client, list(found))


def _names(categories: dict[int, str]) -> str:
    shown = [f"{title} ({number})" for number, title in list(categories.items())[:6]]
    return ", ".join(shown) + (", …" if len(categories) > 6 else "")


def _outermost(client: Client, numbers: list[int]) -> tuple[int, ...]:
    """The categories that are not inside another of them, if the site can say where each is."""
    if len(numbers) < 2:
        return tuple(numbers)
    paths = {number: client.category_path(number) for number in numbers}
    kept = [
        number for number in numbers
        if not any(other != number and other in (paths[number] or ()) for other in numbers)
    ]
    for number in set(numbers) - set(kept):
        log.debug("category %d is inside another of the categories", number)
    return tuple(kept)


def mine_among(
    client: Client,
    view: View,
    identity: Identity,
    chosen: dict[str, dict],
    categories: tuple[int, ...],
    since: date | None,
    until: date | None,
    progress: Callable[[str], None] = lambda message: None,
) -> list[str]:
    """The numbers of those of the ``chosen`` events that the user takes part in.

    Whether the user speaks at an event can only be seen in its talks, and
    asking for the talks of every event of a site, one by one, takes hours.
    A category can be listed with the talks and the people in them (not the
    sessions) for a fraction of that, and a few events of it at a time, so
    that is how they are looked through.  A listing can miss events, as
    it pages by rows the caller may not see (see :meth:`.Client.events`); any
    chosen event it did not show is asked for by number, so none is skipped.
    A session's conveners are in the sessions only: an event is found if the
    user chairs it or speaks, or is an author, at it.
    """
    mine: list[str] = []
    seen: set[str] = set()

    def look(event: dict) -> None:
        number = str(event["id"])
        if number in chosen and number not in seen:
            seen.add(number)
            if is_mine(event, identity):
                mine.append(number)

    for category in categories:
        progress(f"looking through category {category} for my events")
        for event in client.events(category, since, until, "subcontributions", window=view.window):
            look(event)
    unseen = [number for number in chosen if number not in seen]
    if unseen:
        progress(f"{len(unseen)} events are looked at by number")
        for event in client.events_by_number(unseen, "subcontributions"):
            look(event)
    return mine


def collect(
    client: Client,
    view: View,
    identity: Identity,
    categories: tuple[int, ...],
    since: date | None,
    until: date | None,
    progress: Callable[[str], None] = lambda message: None,
) -> tuple[list[dict], dict[str, list[dict]]]:
    """The events the view selects from a site, and the category paths seen.

    Each is a pair of the level of detail it was fetched with and the
    event.  The events are listed first, for they can be listed a thousand
    at a time; those that pass the title, if the view has one, are fetched
    again with their agendas if the view wants them, a few at a time.  Only
    then can the user's part in an event be seen, and ``mine`` applied.
    """
    listed: dict[str, dict] = {}
    paths: dict[str, list[dict]] = {}
    for category in categories:
        progress(f"category {category} from {since or 'the beginning'} to {until or 'the end'}")
        for event in client.events(category, since, until, "events", window=view.window, paths=paths):
            listed[str(event["id"])] = event
    named = [str(n) for n in view.events if str(n) not in listed]
    if named:
        progress(f"{len(named)} events by number")
        listed.update({str(e["id"]): e for e in client.events_by_number(named)})
        for number in set(named) - listed.keys():
            log.warning("event %s: nothing to see (it does not exist, or needs other credentials)", number)

    pattern = re.compile(view.title, re.IGNORECASE) if view.title else None
    chosen = {
        number: event for number, event in listed.items()
        if not pattern or pattern.search(str(event.get("title", "")))
    }
    kept: dict[str, tuple[str, dict]] = {}
    wanted = list(chosen)
    if view.needs_agenda:
        if view.mine:
            wanted = mine_among(client, view, identity, chosen, categories, since, until, progress)
        # one at a time and trimmed at once: a site has more agendas than there is memory for
        progress(f"agendas of {len(wanted)} events")
        for count, event in enumerate(client.events_by_number(wanted, AGENDA), 1):
            if count % 100 == 0:
                log.debug("%d of %d agendas", count, len(wanted))
            kept[str(event["id"])] = (AGENDA, trim(event))
    # an event whose agenda was not had, because the site would not give it, is kept as the event alone
    for number in wanted:
        kept.setdefault(number, ("events", trim(chosen[number])))

    found = sorted(kept.values(), key=lambda f: (f[1].get("startDate", {}).get("date", ""), int(f[1]["id"])))
    return [{"detail": detail, "record": event} for detail, event in found], paths


@dataclass(frozen=True)
class Attachment:
    """A file attached to something at an event."""

    event: str
    contribution: str | None
    subcontribution: str | None
    record: dict


def own_number(record: dict) -> str:
    """The number a contribution has in the site's own URLs, else the one it has in its event."""
    return str(record.get("db_id") or record["id"])


def attachments(event: dict, view: View, identity: Identity) -> Iterator[Attachment]:
    """The files of an event that the view wants, before size and kind are looked at.

    ``materials = "mine"`` wants those of the contributions the user presents.
    """
    here = str(event["id"])
    if view.materials == "all":
        for folder in event.get("folders") or ():
            for record in folder.get("attachments") or ():
                yield Attachment(here, None, None, record)
    for contribution in contributions(event):
        if view.materials == "mine" and not any(identity.is_person(p) for p in _presenters(contribution)):
            continue
        for folder in contribution.get("folders") or ():
            for record in folder.get("attachments") or ():
                yield Attachment(here, own_number(contribution), None, record)
        for sub in contribution.get("subContributions") or ():
            for folder in sub.get("folders") or ():
                for record in folder.get("attachments") or ():
                    yield Attachment(here, own_number(contribution), own_number(sub), record)


def file_path(root: Path, instance: str, item: Attachment) -> Path:
    """Where a file goes: the same place for the same bytes, whoever fetches it and when."""
    record = item.record
    mark = record.get("checksum") or hashlib.sha1(
        str(record.get("modified_dt")).encode(), usedforsecurity=False
    ).hexdigest()
    name = re.sub(r"[^\w.+-]+", "_", str(record.get("filename") or record.get("title") or "file")).strip("._") or "file"
    return root / instance / f"e{item.event}" / f"a{record['id']}-{str(mark)[:12]}" / name


def wanted(record: dict, view: View) -> str | None:
    """Why a file is not to be downloaded, or None if it is."""
    if record.get("type") != "file":
        return "not a file"
    if view.types:
        extension = Path(str(record.get("filename", ""))).suffix.lstrip(".").lower()
        if extension not in view.types and str(record.get("content_type", "")).lower() not in view.types:
            return "other kind"
    size = record.get("size")
    if view.max_size is not None and isinstance(size, int) and size > view.max_size:
        return "too big"
    return None


def fetch_files(
    client: Client,
    instance: str,
    events: Iterable[dict],
    view: View,
    identity: Identity,
    root: Path,
    progress: Callable[[str], None] = lambda message: None,
) -> list[dict]:
    """Download the files the view wants and say what became of each."""
    done: dict[Any, dict] = {}
    for event in events:
        for item in attachments(event, view, identity):
            record = item.record
            if "id" not in record or record["id"] in done:
                continue
            entry = {
                "event": item.event,
                "contribution": item.contribution,
                "subcontribution": item.subcontribution,
                "attachment": record["id"],
                "title": record.get("title"),
                "filename": record.get("filename"),
                "size": record.get("size"),
                "checksum": record.get("checksum"),
                "content_type": record.get("content_type"),
                "modified": record.get("modified_dt"),
                "url": record.get("download_url"),
                "link": record.get("link_url"),
                "status": "ok",
                "path": None,
            }
            done[record["id"]] = entry
            reason = wanted(record, view)
            if reason:
                entry["status"] = f"skipped: {reason}"
                continue
            if not record.get("download_url"):
                entry["status"] = "skipped: no url"
                continue
            target = file_path(root, instance, item)
            entry["path"] = str(target.relative_to(root.parent))
            if target.exists():
                entry["status"] = "ok"
                continue
            progress(f"file {record.get('filename')} ({record.get('size') or '?'} bytes)")
            try:
                size, digest = client.download(record["download_url"], target)
            except IndicoError as exc:
                log.warning("%s", exc)
                entry["status"] = f"error: {exc}"
                entry["path"] = None
                continue
            entry["fetched_size"] = size
            if record.get("checksum") and record["checksum"] != digest:
                log.warning("%s: checksum %s is not the site's %s", target, digest, record["checksum"])
                entry["status"] = "ok: checksum differs"
    return list(done.values())


def run_view(
    instance: Instance,
    view: View,
    settings: dict[str, Any],
    *,
    client: Client | None = None,
    now: datetime | None = None,
    progress: Callable[[str], None] = lambda message: None,
    user_agent: str | None = None,
) -> Result:
    """Run a view on a site and write what it found as a journal file."""
    now = now or datetime.now(UTC)
    journal = journal_directory(settings)
    client = client or client_for(
        instance, settings, user_agent=user_agent, dashboard=view.favorites or view.managing
    )
    identity = Identity.of(instance)
    since, until = span(view, now.date(), last_slurp(journal, instance.name, view.name))
    try:
        user = None
        if client.authenticated:
            try:
                user = client.who()
            except IndicoError as exc:
                log.warning("%s: who am I? %s", instance.name, exc)
        categories = resolve_categories(client, view, progress)
        events, paths = collect(client, view, identity, categories, since, until, progress)
        files: list[dict] = []
        if view.materials != "none":
            files = fetch_files(
                client, instance.name, (e["record"] for e in events if e["detail"] == AGENDA),
                view, identity, files_directory(settings), progress,
            )
    except IndicoError as exc:
        raise IndicoSourceError(f"{instance.name}: {exc}") from exc

    dump = {
        "format": FORMAT,
        "fetched": now.astimezone(UTC).isoformat(timespec="seconds"),
        "instance": instance.name,
        "url": instance.url,
        "view": view.name,
        "selection": {
            "categories": list(view.categories), "events": list(view.events), "mine": view.mine,
            "favorites": view.favorites, "managing": view.managing, "looked_in": list(categories),
            "title": view.title, "detail": view.detail, "materials": view.materials,
            "since": since.isoformat() if since else None, "until": until.isoformat() if until else None,
        },
        "identity": identity.as_dict(),
        "user": user,
        "categories": paths,
        "events": events,
        "files": files,
        "denied": [{"event": number, "error": error} for number, error in sorted(client.denied.items())],
    }
    result = Result(
        instance.name, view.name, requests=client.requests, events=len(events), denied=len(client.denied)
    )
    result.contributions = sum(1 for e in events for _ in contributions(e["record"]))
    for entry in files:
        status = str(entry["status"]).split(":", 1)[0]
        result.files[status] = result.files.get(status, 0) + 1
    result.path = dumps.write_json(dump, journal, journal_name(now, instance.name, view.name))
    return result


def describe(
    instance: Instance, view: View, settings: dict[str, Any], today: date | None = None
) -> str:
    """What running the view on the site would ask for, without asking."""
    today = today or date.today()  # noqa: DTZ011 -- the user's own today
    last = last_slurp(journal_directory(settings), instance.name, view.name)
    since, until = span(view, today, last)
    places = [f"category {c}" for c in view.categories]
    places += [f"event {e}" for e in view.events]
    if view.favorites:
        places.append("my favorite categories")
    if view.managing:
        places.append("the categories I manage")
    what = "; ".join(places) or "the whole site"
    lines = [
        f"{instance.name}/{view.name}: {what}",
        (
            f"    days {since or 'from the beginning'} to {until or 'the end'}"
            f" (last run {last.isoformat(timespec='minutes') if last else 'never'})"
        ),
        f"    keep {'events with their agendas' if view.needs_agenda else 'events only'}"
        + (", only those I take part in" if view.mine else "")
        + (f", titled /{view.title}/" if view.title else ""),
    ]
    if view.materials != "none":
        limits = [f"{view.materials} files"]
        if view.types:
            limits.append("of kind " + "/".join(view.types))
        if view.max_size is not None:
            limits.append(f"up to {view.max_size} bytes")
        lines.append("    download " + ", ".join(limits))
    return "\n".join(lines)


def check(
    instance: Instance, settings: dict[str, Any], *, client: Client | None = None, user_agent: str | None = None
) -> str:
    """Whether the site answers, and who it thinks the user is, and whether favorites and managed categories can be had."""
    client = client or client_for(instance, settings, user_agent=user_agent, dashboard=True)
    try:
        user = client.who() if client.authenticated else None
        client.get("export/categ/0.json", detail="events", limit=1)
    except IndicoError as exc:
        raise IndicoSourceError(f"{instance.name}: {exc}") from exc
    if not client.authenticated:
        return f"{instance.name}: {instance.url} answers; no credentials, so only public events"
    if not user:
        return f"{instance.name}: {instance.url} answers, but the credentials identify no one"
    name = user.get("full_name") or user.get("name") or user.get("first_name") or "?"
    line = f"{instance.name}: {instance.url} answers; signed in as {name} ({user.get('email') or user.get('id')})"
    try:
        dashboard = client.dashboard()
        line += (
            f"\n    {len(dashboard.favorite_categories())} favorite categories, "
            f"{len(dashboard.managed_categories())} managed"
        )
    except IndicoError as exc:
        line += f"\n    favorite and managed categories cannot be had: {exc}"
    return line


def summarize(results: Iterable[Result]) -> str:
    return "\n".join(r.summary() for r in results)


# -- orger ------------------------------------------------------------------


def render(
    *,
    to: Path | None,
    stdout: bool,
    pandoc: bool,
    timestamps: str,
    hpi_config: Path | None,
) -> Path | None:
    """Write the org file, as ``python -m orger.modules.indico`` does.

    Returns the file written, or None if it went to the standard output.
    """
    try:
        return hpi.render_mirror(
            "indico", "Indico", to=to, stdout=stdout, pandoc=pandoc,
            timestamps=timestamps, hpi_config=hpi_config, default_output="indico.org",
        )
    except hpi.OrgerError as exc:
        raise IndicoSourceError(str(exc)) from exc
