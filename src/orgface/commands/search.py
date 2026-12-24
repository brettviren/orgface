# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""``org search`` -- find nodes in the store by their text."""

from __future__ import annotations

import click

from .. import ui
from ..cli import Context, pass_context
from ..completers import (
    complete_document,
    complete_node_type,
    complete_property,
    complete_tag,
)
from . import (
    HELP,
    colour_option,
    hyperlink_option,
    identity_option,
    opened_store,
)


@click.command(context_settings=HELP, no_args_is_help=True)
@click.argument("words", nargs=-1, metavar="TEXT...")
@click.option(
    "-s",
    "--semantic",
    is_flag=True,
    help="Search by meaning, using embeddings, rather than by word.",
)
@click.option(
    "--scope",
    type=click.Choice(["all", "heading", "body"]),
    default="all",
    show_default=True,
    help="Match headings only, bodies only, or both.",
)
@click.option(
    "-t",
    "--tag",
    "tags",
    multiple=True,
    metavar="TAG",
    shell_complete=complete_tag,
    help="Only within headings carrying TAG. Repeatable.",
)
@click.option(
    "-T",
    "--type",
    "node_types",
    multiple=True,
    metavar="TYPE",
    shell_complete=complete_node_type,
    help="Only nodes of this type, e.g. headline or src-block. Repeatable.",
)
@click.option(
    "-p",
    "--property",
    "properties",
    multiple=True,
    metavar="KEY=VALUE",
    shell_complete=complete_property,
    help="Only within headings whose property KEY is VALUE. Repeatable.",
)
@click.option(
    "-d",
    "--doc",
    "doc_ids",
    multiple=True,
    metavar="ID",
    shell_complete=complete_document,
    help="Only within this document. Repeatable.",
)
@click.option(
    "-n",
    "--max-count",
    "top_k",
    type=click.IntRange(min=1),
    default=20,
    show_default=True,
    metavar="N",
    help="Return at most N results.",
)
@identity_option
@colour_option
@hyperlink_option
@pass_context
def search(
    ctx: Context,
    words: tuple[str, ...],
    semantic: bool,
    scope: str,
    tags: tuple[str, ...],
    node_types: tuple[str, ...],
    properties: tuple[str, ...],
    doc_ids: tuple[str, ...],
    top_k: int,
    identity: str | None,
    colour: str,
    hyperlink: str,
) -> None:
    """Search the store for TEXT.

    The store is first brought up to date with the org files it follows,
    those under the configured [store] sources.

    Words are matched together, so `org search org mode` finds nodes
    containing both. A trailing `*` matches by prefix. Everything else is
    taken literally, so punctuation and maths need no quoting.

    Tag and property filters are inherited the way org inherits them: a
    paragraph under a heading tagged :urgent: counts as urgent.

    With -s/--semantic the words are matched by meaning instead, against
    embeddings built by `org store embed`. That needs the model running,
    and only finds what has been embedded. --scope does not apply: a
    vector is of the whole node, not of its heading or its body. Each
    hit is led by its cosine similarity to the query, from 1 down.

    The configured [[embed]] services are tried in order, skipping any
    whose identity has no vectors in the store, and the first that answers
    is used. -i/--identity tries only those of that identity.

    In a terminal that renders links, such as kitty, each document name is
    a link to its file. --hyperlink=always forces them on, for a terminal
    this does not recognise, and never turns them off.
    """
    from org_store.search import SearchQuery

    query = SearchQuery(
        text=" ".join(words),
        semantic=semantic,
        scope=scope,
        tags=list(tags) or None,
        node_types=list(node_types) or None,
        property_filters=_properties(properties),
        doc_ids=list(doc_ids) or None,
        top_k=top_k,
        identity=identity,
    )

    with opened_store(ctx, fresh=True) as store:
        results = store.search(query)
        if not results:
            click.echo(ui.format_no_matches(store.count()), err=True)
            raise SystemExit(1)

    use_colour = ui.resolve_colour(colour)
    files = None
    if ui.resolve_hyperlinks(hyperlink):
        files = _document_files(ctx, {result.doc_id for result in results})
    text = ui.format_search_results(
        results, use_colour, scores=semantic, files=files
    )
    ui.write(text + "\n", use_colour)


def _document_files(ctx: Context, doc_ids: set[str]) -> dict:
    """The file behind each document id that has one."""
    from ..storage import StorageError, document_file

    files = {}
    for doc_id in doc_ids:
        try:
            found = document_file(ctx.config, doc_id)
        except StorageError:
            return {}
        if found is not None:
            files[doc_id] = found
    return files


def _properties(pairs: tuple[str, ...]) -> dict[str, str] | None:
    """Parse ``KEY=VALUE`` options into a mapping."""
    if not pairs:
        return None
    parsed: dict[str, str] = {}
    for pair in pairs:
        key, separator, value = pair.partition("=")
        if not separator or not key:
            raise click.UsageError(f"--property wants KEY=VALUE, got {pair!r}")
        parsed[key] = value
    return parsed
