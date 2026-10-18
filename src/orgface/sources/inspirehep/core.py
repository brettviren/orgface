# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""InspireHEP: getting one author's data into a file, and making org of it.

InspireHEP (https://inspirehep.net) is the literature database of high
energy physics.  Its records link to each other, so the data about one
person is spread over several collections.  One dump gathers it:

``author``
    The person's profile: names, identifiers, positions (employment and
    education), advisors, experiments, subject areas.
``literature``
    The papers the person is an author of.  The long author lists are not
    asked for: they dwarf all else and say nothing about this person.
``summary``
    InspireHEP's citation summary of those papers: h-index, citation counts.
``seminars``
    Seminars the person was a speaker at.
``students``
    The authors that name this person as an advisor.
``experiments``, ``institutions``
    The records of the experiments and collaborations, and of the
    institutions, that the above refer to, so a dump says more than their
    names.

The file is ``inspirehep-DATE.json``: an envelope of ``format`` (1),
``fetched``, ``author_id`` and these keys, each of whose records is kept as
the API gave it, as ``{id, created, updated, metadata}``.  HPI's
``my.inspirehep`` reads it.  A dump is the author's whole state at the time,
so for each part the newest dump that has that part is the one used; earlier
dumps are history and can be deleted.

Nothing in this module needs orger or HPI until it is asked to use them.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from ... import dumps, hpi
from ...config import parse_int, parse_path, parse_str
from .. import setting
from .client import API, Client, InspireError

log = logging.getLogger(__name__)

FORMAT = 1


class InspireHEPError(Exception):
    """Something the user can act on went wrong."""


#: What a dump can hold besides the author, in the order they are fetched.
PARTS = ("literature", "summary", "seminars", "students", "experiments", "institutions")

SLURP_SETTINGS = (
    setting(
        "slurp", "inspirehep", "author", None, parse_str,
        "Whose data: the INSPIRE author number, an INSPIRE BAI such as Brett.Viren.1, or an ORCID.",
    ),
    setting(
        "slurp", "inspirehep", "directory", None, parse_path,
        "Where the dated dumps go; defaults under the XDG data directory.",
    ),
    setting(
        "slurp", "inspirehep", "url", API, parse_str,
        "The base URL of the API.",
    ),
    setting(
        "slurp", "inspirehep", "pause", 400, parse_int,
        "Milliseconds to wait between requests; the API allows about 15 every 5 seconds.",
    ),
)

ORGER_SETTINGS = hpi.orger_settings("inspirehep", "inspirehep.org")

#: Asked of the literature: everything but the author list and the references.
LITERATURE_FIELDS = [
    "control_number", "titles", "abstracts", "arxiv_eprints", "dois", "publication_info",
    "citation_count", "citation_count_without_self_citations", "collaborations",
    "accelerator_experiments", "document_type", "texkeys", "earliest_date", "preprint_date",
    "author_count", "first_author", "inspire_categories", "keywords", "report_numbers",
    "number_of_pages", "imprints", "isbns", "thesis_info", "external_system_identifiers",
    "public_notes", "urls", "core", "citeable", "refereed",
]

STUDENT_FIELDS = ["control_number", "name", "ids", "positions", "advisors", "status"]


def dump_directory(settings: dict[str, Any]) -> Path:
    return dumps.data_directory(settings["directory"], "slurp", "inspirehep")


def author_identifier(settings: dict[str, Any]) -> str:
    found = settings["author"]
    if not found:
        raise InspireHEPError(
            "no author: give --author, set ORGFACE_SLURP_INSPIREHEP_AUTHOR, "
            "or set author under [slurp.inspirehep] in the config"
        )
    return found


# -- slurp ------------------------------------------------------------------

_AUTHOR_URL = re.compile(r"/authors/(\d+)")
_ORCID_URL = re.compile(r"^https?://orcid\.org/", re.IGNORECASE)


def author_id(client: Client, identifier: str) -> int:
    """The INSPIRE author number of whoever ``identifier`` names.

    It may be the number itself, the URL of the author's page, or an
    identifier the author's record lists -- a BAI, an ORCID, an INSPIRE ID.
    """
    text = identifier.strip()
    if text.isdigit():
        return int(text)
    page = _AUTHOR_URL.search(text)
    if page:
        return int(page.group(1))
    text = _ORCID_URL.sub("", text)
    hits = list(client.search("authors", f'ids.value:"{text}"', fields=["control_number", "name"]))
    if not hits:
        raise InspireHEPError(f"no author on InspireHEP is known by {identifier!r}")
    if len(hits) > 1:
        names = ", ".join(f"{h['metadata']['name']['value']} ({h['metadata']['control_number']})" for h in hits)
        raise InspireHEPError(f"{identifier!r} is ambiguous: {names}")
    return int(hits[0]["metadata"]["control_number"])


def _keep(hit: dict) -> dict:
    """A record without the parts that say nothing the dump needs."""
    return {key: hit[key] for key in ("id", "created", "updated", "metadata") if key in hit}


def ref_id(ref: Any, collection: str) -> int | None:
    """The record number in ``{"$ref": ".../collection/N"}``, if that is what it is."""
    url = ref.get("$ref") if isinstance(ref, dict) else None
    found = re.search(rf"/{collection}/(\d+)$", url or "")
    return int(found.group(1)) if found else None


def referenced(records: Iterable[dict], collection: str, *paths: str) -> list[int]:
    """The numbers of the ``collection`` records that ``records`` point at.

    Each of ``paths`` is a field holding a list of objects with a ``record``
    reference, such as ``positions``.  The numbers are sorted and unique.
    """
    found: set[int] = set()
    for record in records:
        metadata = record["metadata"]
        for path in paths:
            for entry in metadata.get(path, ()):
                number = ref_id(entry.get("record"), collection)
                if number is not None:
                    found.add(number)
    return sorted(found)


def export(
    client: Client,
    identifier: str,
    include: Iterable[str] = (),
    progress: Callable[[str], None] = lambda message: None,
    now: datetime | None = None,
) -> dict:
    """Ask InspireHEP for everything about one author.

    ``include`` limits the dump to some of :data:`PARTS`; the author's own
    record is always there.  A part that is not asked for is absent from
    the result.
    """
    wanted = set(include) or set(PARTS)
    unknown = sorted(wanted - set(PARTS))
    if unknown:
        raise InspireHEPError(f"cannot include {', '.join(unknown)}; the choices are {', '.join(PARTS)}")

    try:
        recid = author_id(client, identifier)
        progress(f"author {recid}")
        author = _keep(client.record("authors", recid))
        if author["metadata"].get("deleted"):
            raise InspireHEPError(f"author {recid} has been deleted from InspireHEP")
        dump: dict[str, Any] = {
            "format": FORMAT,
            "fetched": (now or datetime.now(UTC)).isoformat(timespec="seconds"),
            "source": client.base,
            "author_id": recid,
            "author": author,
        }

        if "literature" in wanted:
            progress("literature")
            dump["literature"] = [
                _keep(hit) for hit in client.search(
                    "literature", f"authors.recid:{recid}", fields=LITERATURE_FIELDS, sort="mostrecent",
                )
            ]
        if "summary" in wanted:
            progress("citation summary")
            facets = client.facets("literature", f"authors.recid:{recid}", "citation-summary")
            dump["summary"] = facets.get("aggregations", {}).get("citation_summary", {})
        if "seminars" in wanted:
            progress("seminars")
            dump["seminars"] = [
                _keep(hit) for hit in client.search("seminars", f"speakers.record.$ref:{recid}")
            ]
        if "students" in wanted:
            progress("students")
            dump["students"] = [
                _keep(hit) for hit in client.search(
                    "authors", f"advisors.record.$ref:{recid}", fields=STUDENT_FIELDS,
                )
            ]
        if "experiments" in wanted:
            numbers = referenced(
                [author, *dump.get("literature", ())], "experiments",
                "project_membership", "collaborations", "accelerator_experiments",
            )
            progress(f"{len(numbers)} experiments")
            dump["experiments"] = _records(client, "experiments", numbers)
        if "institutions" in wanted:
            numbers = referenced([author], "institutions", "positions")
            progress(f"{len(numbers)} institutions")
            dump["institutions"] = _records(client, "institutions", numbers)
    except InspireError as exc:
        raise InspireHEPError(str(exc)) from exc
    return dump


def _records(client: Client, collection: str, numbers: Iterable[int]) -> list[dict]:
    """The records ``numbers`` of ``collection``; one that is gone is skipped.

    A query for several at once matches none of them, so they are fetched
    one at a time.
    """
    records = []
    for number in numbers:
        try:
            records.append(_keep(client.record(collection, number)))
        except InspireError as exc:
            log.warning("skipping %s %d: %s", collection, number, exc)
    return records


def write_dump(data: Any, directory: Path, today: date | None = None) -> Path:
    """Keep ``data`` as the dump for ``today``; see :func:`orgface.dumps.write_dump`."""
    return dumps.write_dump(data, directory, "inspirehep", today)


def summarize(dump: dict) -> str:
    """One line saying what a dump holds."""
    counts = [
        f"{len(dump[part])} {part}"
        for part in ("literature", "seminars", "students", "experiments", "institutions")
        if part in dump
    ]
    return ", ".join(counts) or "the author only"


# -- orger ------------------------------------------------------------------


def render(
    *,
    to: Path | None,
    stdout: bool,
    pandoc: bool,
    timestamps: str,
    hpi_config: Path | None,
) -> Path | None:
    """Write the org file, as ``python -m orger.modules.inspirehep`` does.

    Returns the file written, or None if it went to the standard output.
    """
    try:
        return hpi.render_mirror(
            "inspirehep", "Inspirehep", to=to, stdout=stdout, pandoc=pandoc,
            timestamps=timestamps, hpi_config=hpi_config, default_output="inspirehep.org",
        )
    except hpi.OrgerError as exc:
        raise InspireHEPError(str(exc)) from exc
