# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""What the shell can complete from the configuration, the store and the like.

Each ``complete_*`` is the ``shell_complete`` of some parameter.  They run
while a command line is being typed, so they change nothing, start nothing,
and whatever goes wrong they say nothing.

The store is looked at directly rather than through :mod:`orgface.storage`:
that creates a store which is not there, and importing it takes longer than
all the rest.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import subprocess
from collections.abc import Callable, Iterable, Sequence
from contextlib import closing
from datetime import date, timedelta
from functools import wraps
from pathlib import Path

import click
from click.shell_completion import CompletionItem

from . import xdgpaths
from .config import Config, load, resolve_section

#: More values than this are given only as far as the next separator.
MANY = 200

#: Never give more values than this.
MOST = 1000

#: Seconds to wait for another program, or for a store that is being written.
PATIENCE = 0.3

#: The backends of :mod:`org_store.backends`, named here to not import it.
BACKENDS = {
    "sqlite": "one sqlite database",
    "orgfs": "a directory of org files",
    "emacs": "the same org files read through Emacs",
}

Found = Iterable["CompletionItem | tuple[str, str | None]"]


def configuration(ctx: click.Context) -> Config:
    """The configuration the command line so far selects.

    Click does not run the main command in order to complete another.
    """
    given = ctx.find_root().params
    path = given.get("config_path")
    names = ("server_name", "emacs", "emacsclient")
    return load(path and path.expanduser(), {name: given.get(name) for name in names})


def completer(find: Callable[[click.Context, str], Found]):
    """Make a ``shell_complete`` of a function that finds values, each with a help text."""

    @wraps(find)
    def shell_complete(ctx: click.Context, param: click.Parameter, incomplete: str) -> list[CompletionItem]:
        disabled = logging.root.manager.disable
        logging.disable(logging.CRITICAL)
        try:
            found = [
                item if isinstance(item, CompletionItem) else CompletionItem(item[0], help=item[1])
                for item in find(ctx, incomplete)
            ]
        except Exception:  # noqa: BLE001 -- a traceback would garble the command line being typed
            return []
        finally:
            logging.disable(disabled)
        several = param.nargs == -1 or getattr(param, "multiple", False)
        given = (ctx.params.get(param.name) or ()) if several else ()
        return [
            item for item in found
            if item.type != "plain"
            or (item.value.startswith(incomplete) and item.value not in given and _typeable(item.value))
        ]

    return shell_complete


def _typeable(value: str) -> bool:
    """Whether the completion code of the shell can pass VALUE on whole."""
    shell = os.environ.get("_ORGFACE_COMPLETE", "").partition("_")[0]
    if shell == "bash":  # which does not quote it
        return not re.search(r"\s", value)
    if shell == "fish":
        return not re.search(r"[\t\n]", value)
    return "\n" not in value


def _file(incomplete: str) -> CompletionItem:
    """Have the shell complete a file name."""
    return CompletionItem(incomplete, type="file")


def _narrow(values: Sequence[str], incomplete: str, separator: str) -> list[str]:
    """VALUES, but if they are many just the different ways to go on to the next SEPARATOR."""
    start = len(incomplete)
    while len(values) > MANY:
        ways = dict.fromkeys(
            v if (end := v.find(separator, start)) < 0 else v[: end + 1] for v in values
        )
        if len(ways) > 1:
            return list(ways)[:MOST]
        start = len(next(iter(ways)))
    return list(values)


def _last_term(find: Callable[[], Iterable[str]], incomplete: str) -> Found:
    """Complete the last of several terms separated by commas."""
    before, comma, _ = incomplete.rpartition(",")
    given = before.split(",")
    return [(before + comma + term, None) for term in find() if term not in given]


# -- the store --------------------------------------------------------------


def _query(config: Config, sql: str, *params: object) -> list[tuple]:
    """Rows of the store, if it is a database; it is neither created nor changed."""
    if config.store_backend != "sqlite":
        return []
    path = config.store_database or xdgpaths.state_dir() / "store.sqlite"
    uri = f"{path.absolute().as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=PATIENCE)) as db:
        return db.execute(sql, params).fetchall()


#: SQL for a column starting with a parameter, given twice; LIKE has wildcards.
_STARTS = "substr({}, 1, length(?)) = ?"


def _title(raw: str | None) -> str | None:
    """A document's title on one line, from its JSON, if it is plain text."""
    parts = json.loads(raw) if raw else None
    if not parts or not all(isinstance(part, str) for part in parts):
        return None
    return " ".join("".join(parts).split())


def _titles(config: Config, doc_ids: Sequence[str]) -> dict[str, str | None]:
    marks = ", ".join("?" * len(doc_ids))
    rows = _query(
        config,
        "SELECT doc_id, json_extract(content_json, '$.properties.title')"
        f" FROM documents WHERE doc_id IN ({marks})",
        *doc_ids,
    )
    return {doc_id: _title(raw) for doc_id, raw in rows}


def _documents(config: Config, incomplete: str, where: str = "") -> Found:
    if config.store_backend == "sqlite":
        rows = _query(
            config,
            f"SELECT doc_id FROM documents WHERE {_STARTS.format('doc_id')} {where} ORDER BY doc_id",
            incomplete, incomplete,
        )
        ids = [doc_id for (doc_id,) in rows]
    elif config.store_backend in BACKENDS:
        root = config.store_directory or xdgpaths.state_dir() / "org"
        ids = sorted(str(path.relative_to(root)) for path in root.rglob("*.org") if path.is_file())
        ids = [doc_id for doc_id in ids if doc_id.startswith(incomplete)]
    else:
        return []
    ids = _narrow(ids, incomplete, "/")
    titles = _titles(config, ids) if len(ids) <= MANY else {}
    return [(doc_id, titles.get(doc_id)) for doc_id in ids]


@completer
def complete_document(ctx, incomplete):
    """Documents in the store."""
    return _documents(configuration(ctx), incomplete)


@completer
def complete_removable(ctx, incomplete):
    """Documents that `store rm` does not refuse: those not indexed from a source."""
    return _documents(
        configuration(ctx), incomplete, "AND doc_id NOT IN (SELECT doc_id FROM source_files)"
    )


@completer
def complete_editable(ctx, incomplete):
    """Documents that can be edited in the store, which those of an index can not."""
    config = configuration(ctx)
    return [] if config.store_backend == "sqlite" else _documents(config, incomplete)


@completer
def complete_ref(ctx, incomplete):
    """Nodes of the document already named, headlines first as there may be many."""
    config, doc_id = configuration(ctx), ctx.params["doc_id"]
    texts = dict(_query(
        config,
        "SELECT ref, substr(coalesce(nullif(heading_text, ''), body_text), 1, 60)"
        " FROM fts_nodes WHERE doc_id = ?",
        doc_id,
    ))
    rows = _query(
        config,
        f"SELECT ref, type FROM nodes WHERE doc_id = ? AND {_STARTS.format('ref')}"
        " ORDER BY type != 'headline', rowid LIMIT ?",
        doc_id, incomplete, incomplete, MANY,
    )
    return [(ref, " ".join([kind, *texts.get(ref, "").split()])) for ref, kind in rows]


def _tags(ctx: click.Context, start: str) -> list[str]:
    """Tags used in the store that begin with START, the most used first."""
    rows = _query(
        configuration(ctx),
        f"SELECT tag FROM tags WHERE {_STARTS.format('tag')}"
        " GROUP BY tag ORDER BY count(*) DESC, tag LIMIT ?",
        start, start, MANY,
    )
    return [tag for (tag,) in rows]


@completer
def complete_tag(ctx, incomplete):
    """Tags in the store."""
    return [(tag, None) for tag in _tags(ctx, incomplete)]


@completer
def complete_tags(ctx, incomplete):
    """The last of several tags separated by commas."""
    return _last_term(lambda: _tags(ctx, incomplete.rpartition(",")[2]), incomplete)


@completer
def complete_node_type(ctx, incomplete):
    """Types of node in the store."""
    return [(kind, None) for (kind,) in _query(configuration(ctx), "SELECT DISTINCT type FROM nodes ORDER BY type")]


@completer
def complete_property(ctx, incomplete):
    """The KEY= of a property in the store, and then its values."""
    config = configuration(ctx)
    key, separator, value = incomplete.partition("=")
    if not separator:
        rows = _query(
            config,
            f"SELECT key FROM properties WHERE {_STARTS.format('key')}"
            " GROUP BY key ORDER BY count(*) DESC, key LIMIT ?",
            key, key, MANY,
        )
        return [(f"{found}=", None) for (found,) in rows]
    return [(f"{key}={found}", None) for found in _values(config, key, value)]


def _values(config: Config, key: str, start: str) -> list[str]:
    """Values in the store of the property KEY that begin with START."""
    rows = _query(
        config,
        f"SELECT DISTINCT value FROM properties WHERE key = ? AND value != '' AND {_STARTS.format('value')}"
        " ORDER BY value LIMIT ?",
        key, start, start, MANY,
    )
    return [value for (value,) in rows]


@completer
def complete_user(ctx, incomplete):
    """Users that entries in the store were written by."""
    return [(user, None) for user in _values(configuration(ctx), "USER", incomplete)]


@completer
def complete_host(ctx, incomplete):
    """Hosts that entries in the store were written on."""
    return [(host, None) for host in _values(configuration(ctx), "HOST", incomplete)]


@completer
def complete_backend(ctx, incomplete):
    """Kinds of store."""
    return BACKENDS.items()


# -- org-roam ---------------------------------------------------------------


def _locations(config: Config):
    from .locations import resolve

    return resolve(config, allow_daemon=False)


def _topics(config: Config, start: str) -> Found:
    """Titles of the org-roam notes that are in the store, other than the daily ones."""
    places = _locations(config)
    rows = _query(
        config,
        "SELECT doc_id, json_extract(content_json, '$.properties.title') FROM documents"
        f" WHERE {_STARTS.format('doc_id')} AND NOT {_STARTS.format('doc_id')}",
        *[f"{places.roam_directory.resolve()}/"] * 2, *[f"{places.dailies_path.resolve()}/"] * 2,
    )
    titles = {title: Path(doc_id).name for doc_id, raw in rows if (title := _title(raw))}
    return [(title, titles[title]) for title in sorted(titles) if title.startswith(start)][:MANY]


@completer
def complete_topic(ctx, incomplete):
    """Titles of org-roam notes."""
    return _topics(configuration(ctx), incomplete)


def _days(ctx: click.Context, incomplete: str) -> Found:
    """The days with a daily note, latest first."""
    from .dailies import daily_files

    today = date.today()
    named = {today: "today", today - timedelta(days=1): "yesterday"}
    days = [day for day, _ in daily_files(_locations(configuration(ctx)).dailies_path)]
    words = [(name, day.isoformat()) for day, name in named.items() if day in days]
    dates = [text for day in reversed(days) if (text := day.isoformat()).startswith(incomplete)]
    return [*words, *((text, None) for text in _narrow(dates, incomplete, "-"))]


@completer
def complete_day(ctx, incomplete):
    """Days with a daily note."""
    return _days(ctx, incomplete)


@completer
def complete_visit(ctx, incomplete):
    """What `visit` opens: a day or the todo file, or with -T a topic, of several words."""
    words = ctx.params.get("words") or ()
    if ctx.params.get("as_topic"):
        before = "".join(f"{word} " for word in words)
        return [(title[len(before):], name) for title, name in _topics(configuration(ctx), before + incomplete)]
    if words:
        return []
    todo = ("todo", "the todo file")
    try:
        return [todo, *_days(ctx, incomplete)]
    except Exception:  # noqa: BLE001 -- there may be no daily notes
        return [todo]


@completer
def complete_template(ctx, incomplete):
    """Keys of the capture templates, if a daemon is there to be asked."""
    from . import templates
    from .elisp import ElispError, decode_payload
    from .emacs import DaemonError, Emacs

    emacs = Emacs(configuration(ctx))
    # Not Emacs.info(), which starts a daemon, loads things into it and extends its life.
    form = "(and (fboundp 'orgface-info) (featurep 'org-roam-dailies) (orgface-info))"
    try:
        answer = emacs._run(emacs._client_argv("-a", "false", "-e", form), timeout=PATIENCE)
        raw = decode_payload(answer.stdout).get("templates") or []
    except (DaemonError, ElispError, AttributeError):
        raw = []
    return [(t.key, t.description) for t in templates.offered(templates.parse_templates(raw))]


# -- entries ----------------------------------------------------------------


@completer
def complete_state(ctx, incomplete):
    """The last of several states separated by commas: org's own and those of todos."""
    from . import listing

    known = dict.fromkeys(("TODO", "DONE"))
    try:
        todos = listing.entries(configuration(ctx), "todo", offline=True)
        known.update(dict.fromkeys(entry.todo for entry in todos if entry.todo))
    except Exception:  # noqa: BLE001 -- there may be no todo file
        pass
    return _last_term(lambda: known, incomplete)


@completer
def complete_ident(ctx, incomplete):
    """Headlines of the taxon already named, but not of notes, as that takes Emacs."""
    from . import listing

    taxon = listing.singular(ctx.params["taxon"])
    entries = listing.entries(configuration(ctx), taxon, offline=True)
    found = {e.headline: None for e in entries if e.headline.startswith(incomplete)}
    return [(headline, None) for headline in list(found)[:MANY]]


# -- the configuration ------------------------------------------------------


@completer
def complete_identity(ctx, incomplete):
    """Model identities of the embedding services."""
    return [(service.identity, None) for service in configuration(ctx).embed]


@completer
def complete_run_node(ctx, incomplete):
    """Nodes of the [run] graph, and the sources that they are parts of."""
    from .jobs.runner import graph

    nodes = graph(configuration(ctx)).nodes
    parts: dict[str, list[str]] = {}
    for name in nodes:
        parts.setdefault(name.split(".", 1)[1], []).append(name)
    return [
        *((source, " ".join(names)) for source, names in parts.items()),
        *((name, " ".join(["orgface", *node.command[:2]])) for name, node in nodes.items()),
    ]


def _indico(ctx: click.Context) -> dict:
    from .sources.indico.core import SLURP_SETTINGS

    return resolve_section(configuration(ctx), "slurp.indico", SLURP_SETTINGS)


@completer
def complete_indico_view(ctx, incomplete):
    """The configured views of Indico sites."""
    views = _indico(ctx)["view"] or {}
    return [(name, " ".join(["of", *(view.instances or ["every site"])])) for name, view in views.items()]


@completer
def complete_indico_instance(ctx, incomplete):
    """The configured Indico sites."""
    return [(name, site.url) for name, site in (_indico(ctx)["instance"] or {}).items()]


# -- sources ----------------------------------------------------------------


@completer
def complete_indico_type(ctx, incomplete):
    """The last of several extensions, separated by commas, of files with text."""
    from .sources.indico.convert import CONVERTERS

    return _last_term(lambda: CONVERTERS, incomplete)


@completer
def complete_inspirehep_part(ctx, incomplete):
    """Parts of an author's data."""
    from .sources.inspirehep.core import PARTS

    return [(part, None) for part in PARTS]


@completer
def complete_github_field(ctx, incomplete):
    """Parts of an account's data."""
    from ghexport import export

    return [(name, None) for name in export._ALL_FIELDS]


@completer
def complete_passname(ctx, incomplete):
    """Names of pass(1) entries; nothing is decrypted."""
    root = Path(os.environ.get("PASSWORD_STORE_DIR") or Path.home() / ".password-store")
    names = sorted(str(path.relative_to(root).with_suffix("")) for path in root.rglob("*.gpg"))
    names = [name for name in names if name.startswith(incomplete)]
    return [(name, None) for name in _narrow(names, incomplete, "/")]


# -- files, formats and programs --------------------------------------------


def complete_words(*words: str):
    """Words with a meaning to a parameter that takes other things too."""
    return completer(lambda ctx, incomplete: [(word, None) for word in words])


@completer
def complete_file(ctx, incomplete):
    """A file, where the parameter is not a click.Path."""
    return [_file(incomplete)]


@completer
def complete_log_sink(ctx, incomplete):
    """A stream, or else a file."""
    from .logs import STREAMS

    return [(name, None) for name in STREAMS if name.startswith(incomplete)] or [_file(incomplete)]


@completer
def complete_convertible(ctx, incomplete):
    """A file, or as the first argument the name of a source."""
    from .sources import registry

    sources = [] if ctx.params.get("files") else [
        (name, source.summary) for name, source in registry("convert").items() if name.startswith(incomplete)
    ]
    # The bash code gives no names along with files, so leave those out if there are none.
    if sources and incomplete and not any(Path().glob(f"{incomplete}*")):
        return sources
    return [*sources, _file(incomplete)]


def _formats(ways: Iterable[str], option: str) -> Found:
    """The formats orgface itself takes by any of their names, and what pandoc lists."""
    from .conversion.formats import ORG, lookup
    from .conversion.pandoc import PROGRAM

    found: dict[str, str | None] = {}
    for name in (ORG, *ways):
        found[name] = None
        found.update(dict.fromkeys(lookup(name).aliases, f"the same as {name}"))
    try:
        listed = subprocess.run(
            [PROGRAM, option], capture_output=True, text=True, timeout=PATIENCE, check=False,
            stdin=subprocess.DEVNULL,
        ).stdout.split()
    except (OSError, subprocess.SubprocessError):
        listed = []
    return {**dict.fromkeys(listed, "by pandoc"), **found}.items()


@completer
def complete_input_format(ctx, incomplete):
    """Formats that `convert` reads."""
    from .conversion.engine import DIRECT

    return _formats([source for source, _ in DIRECT], "--list-input-formats")


@completer
def complete_output_format(ctx, incomplete):
    """Formats that `convert` writes."""
    from .conversion.engine import EMACS

    return _formats(EMACS, "--list-output-formats")


@completer
def complete_server(ctx, incomplete):
    """Names of the Emacs servers that are running."""
    root = xdgpaths.runtime_dir()
    base = root / "emacs" if root else Path(os.environ.get("TMPDIR") or "/tmp") / f"emacs{os.getuid()}"
    return [(path.name, None) for path in sorted(base.iterdir()) if path.is_socket()]


def complete_program(name: str):
    """Programs on the PATH whose names begin with NAME, or else a file."""

    @completer
    def complete(ctx, incomplete):
        if "/" in incomplete:
            return [_file(incomplete)]
        found = {
            path.name for place in os.get_exec_path() for path in Path(place).glob(f"{name}*")
            if os.access(path, os.X_OK)
        }
        return [(program, None) for program in sorted(found)]

    return complete
