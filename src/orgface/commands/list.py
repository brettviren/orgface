# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""``org list`` -- list recent entries of one kind, a line each or in full."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any

import click

from .. import context as runctx
from .. import dates, listing, states, ui
from ..cli import Context, pass_context
from ..completers import complete_day, complete_state
from ..config import ConfigError
from ..dailies import DailiesError, Entry, Origin, Selection
from ..emacs import DaemonError
from ..locations import LocationError
from . import HELP, colour_option, combined, origin_options


#: The argument that says what kind of entry is meant.
taxon_argument = click.argument(
    "taxon", metavar="TAXON", type=click.Choice(listing.SPELLINGS)
)

#: How entries are written out, and found: shared by all that show any.
output_options = combined(
    colour_option,
    click.option("--no-pager", is_flag=True, help="Write straight to stdout."),
    click.option(
        "--refresh",
        is_flag=True,
        help="Re-read the org-roam locations from Emacs instead of the cache.",
    ),
)

#: The options of :func:`list_entries`: which to list, and how to write them.
listing_options = combined(
    click.option("--today", is_flag=True, help="Only entries written today."),
    click.option(
        "--since",
        "--after",
        "since",
        metavar="DATE",
        shell_complete=complete_day,
        help="Only entries at or after DATE, e.g. 2026-07-01 or '2 weeks ago'.",
    ),
    click.option(
        "--until",
        "--before",
        "until",
        metavar="DATE",
        shell_complete=complete_day,
        help="Only entries at or before DATE.",
    ),
    click.option(
        "-n",
        "--max-count",
        type=click.IntRange(min=1),
        metavar="N",
        help="Limit output to the N most recent entries.",
    ),
    origin_options(
        user="Only entries written by USER.",
        host="Only entries written on HOST.",
        path="Only entries written in the directory PATH.",
    ),
    click.option(
        "--parents",
        is_flag=True,
        help="With --path, also entries written in any directory above it.",
    ),
    click.option(
        "--children",
        is_flag=True,
        help="With --path, also entries written in any directory below it.",
    ),
    click.option(
        "--state",
        metavar="STATE",
        shell_complete=complete_state,
        help="Only entries whose headline is in STATE, such as TODO. States may be "
        "combined with 'or', 'and', 'not' and parentheses, or ',', '&' and '!'.",
    ),
    click.option("--reverse", is_flag=True, help="Show oldest entries first."),
    output_options,
)


@contextmanager
def reading() -> Iterator[None]:
    """Report the ways that reading entries fails as CLI errors."""
    try:
        yield
    except (
        ConfigError, DailiesError, DaemonError, LocationError, listing.ListingError,
    ) as exc:  # fmt: skip
        raise click.ClickException(str(exc)) from exc


def write_entries(
    ctx: Context,
    entries: Sequence[Entry],
    render: Callable[..., str],
    colour: str,
    no_pager: bool,
) -> None:
    """Write what RENDER makes of ENTRIES, or say that there are none and exit."""
    if not entries:
        click.echo("no entries found", err=True)
        raise SystemExit(1)

    use_colour = ui.resolve_colour(colour)
    text = render(entries, colour=use_colour)

    if no_pager:
        ui.write(text + "\n", colour=use_colour)
    else:
        ui.page(text, ctx.config.pager, colour=use_colour)


def list_entries(
    ctx: Context,
    taxon: str,
    render: Callable[..., str],
    *,
    today: bool,
    since: str | None,
    until: str | None,
    max_count: int | None,
    user: str | None,
    host: str | None,
    path: Path | None,
    parents: bool,
    children: bool,
    state: str | None,
    reverse: bool,
    colour: str,
    no_pager: bool,
    refresh: bool,
) -> None:
    """Carry out :func:`listing_options` for TAXON.

    RENDER makes text of the entries, given them and ``colour``.
    """
    if today and (since or until):
        raise click.UsageError("--today cannot be combined with --since/--until")
    if (parents or children) and path is None:
        raise click.UsageError("--parents and --children need --path")
    origin = Origin(
        user=user,
        host=host,
        paths=runctx.spellings(path) if path is not None else (),
        parents=parents,
        children=children,
    )

    now = datetime.now()
    try:
        wanted = states.parse(state) if state is not None else None
        if today:
            start, end = dates.day_bounds(date.today())
        else:
            start = dates.parse_bound(since, now=now)
            end = dates.parse_bound(until, now=now, end_of_day=True)
    except (dates.DateError, states.StateError) as exc:
        raise click.ClickException(str(exc)) from exc

    with reading():
        entries = listing.entries(
            ctx.config,
            taxon,
            Selection(since=start, until=end, origin=origin, state=wanted),
            limit=max_count,
            reverse=reverse,
            refresh=refresh,
        )
    write_entries(ctx, entries, render, colour, no_pager)


@click.command("list", context_settings=HELP, no_args_is_help=True)
@taxon_argument
@click.option(
    "-l", "--long", "full", is_flag=True, help="Show entries in full, as `log` does."
)
@listing_options
@pass_context
def list_(ctx: Context, taxon: str, full: bool, **options: Any) -> None:
    """List recent entries of one kind, newest first.

    TAXON is the command that writes them, in the singular or plural:

    \b
        commit   the entries of the daily notes
        note     those of the org-roam topic named by note.topic
        todo     those of the file named by todo.file

    Each is shown as a line with its date and headline, or in full with -l.
    The date is blank for an entry that does not record one:

    \b
        org list todos --path . --children
        org list todos --state "TODO or NEXT"

    Finding the file of the topic needs the Emacs daemon, which is started
    if it is not running.
    """
    render = ui.format_log if full else ui.format_brief
    list_entries(ctx, listing.singular(taxon), render, **options)
