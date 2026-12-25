# SPDX-FileCopyrightText: 2026 Brett Viren
# SPDX-License-Identifier: GPL-3.0-or-later

"""``org show`` -- show particular entries in full."""

from __future__ import annotations

import click

from .. import listing, ui
from ..cli import Context, pass_context
from ..completers import complete_ident
from . import HELP
from .list import output_options, reading, taxon_argument, write_entries


@click.command(context_settings=HELP, no_args_is_help=True)
@taxon_argument
@click.argument(
    "idents", metavar="IDENT...", nargs=-1, required=True, shell_complete=complete_ident
)
@output_options
@pass_context
def show(
    ctx: Context,
    taxon: str,
    idents: tuple[str, ...],
    colour: str,
    no_pager: bool,
    refresh: bool,
) -> None:
    """Show the entries that IDENT identifies, as `list --long` does.

    TAXON is commit, note or todo, as for `list`. IDENT is the org ID of an
    entry, the handle that `log` shows after "entry", or any part of a
    headline, in upper or lower case:

        org show todo "uv cache"

    All entries that match any IDENT are shown, newest first. If one matches
    nothing that is reported, and the exit status is 1.
    """
    taxon = listing.singular(taxon)
    with reading():
        entries, missing = listing.find(ctx.config, taxon, idents, refresh=refresh)
    for ident in missing:
        click.echo(f"no {taxon} matches {ident!r}", err=True)
    if entries:
        write_entries(ctx, entries, ui.format_log, colour, no_pager)
    if missing:
        raise SystemExit(1)
