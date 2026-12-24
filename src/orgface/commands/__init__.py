# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""CLI subcommands.

Modules here parse and present.  All decisions live in the sibling data
modules so the same logic is reachable without Click.

Options that more than one command offers are declared here once, so the
commands stay consistent with each other by construction rather than by
everyone remembering to copy the same block.
"""

from __future__ import annotations

from contextlib import contextmanager

import click

from ..completers import complete_identity

#: Every command takes ``-h`` as well as ``--help``.
HELP = {"help_option_names": ["-h", "--help"]}


#: A refresh of this many files or more takes long enough to be mentioned.
WORTH_SAYING = 50


@contextmanager
def opened_store(ctx, fresh: bool = False):
    """Yield the configured store, reporting its failures as CLI errors.

    With FRESH it is first brought up to date with the org files it
    follows.  Any trouble doing so is a warning: what was indexed before
    can still be used.

    The imports are deliberately deferred into the body.  Reaching
    :mod:`org_store` builds the pydantic model for every org node type,
    which costs about a quarter of a second -- and ``cli._register()``
    imports every command module on every invocation, so at module scope
    that cost would be paid by ``org commit`` and ``org log``, which never
    touch the store.  This is the only door into the store, so the one
    deferral covers every command that uses it.
    """
    from org_store.store import StoreError

    from ..storage import StorageError, open_store

    try:
        store = open_store(ctx.config)
    except StorageError as exc:
        raise click.ClickException(str(exc)) from exc

    try:
        if fresh:
            _refresh(ctx, store)
        yield store
    except StoreError as exc:
        raise click.ClickException(str(exc)) from exc
    finally:
        store.backend.close()


def _refresh(ctx, store) -> None:
    from ..storage import StorageError, refresh

    try:
        report = refresh(ctx.config, store, announce=announce_refresh)
    except StorageError as exc:
        click.echo(f"warning: {exc}", err=True)
        return
    if report is not None and report.failed:
        first = report.failed[0]
        click.echo(
            f"warning: {len(report.failed)} file(s) could not be indexed,"
            f" such as {first.doc_id}: {first.detail}",
            err=True,
        )


def announce_refresh(count: int) -> None:
    """Say that COUNT files are being read, if that will take a while."""
    if count >= WORTH_SAYING:
        click.echo(f"indexing {count} new or changed org files...", err=True)


#: Shared by every command that writes styled output.
colour_option = click.option(
    "--color",
    "colour",
    type=click.Choice(["auto", "always", "never"]),
    default="auto",
    show_default=True,
    help="Colourise the output.",
)

#: Shared by the commands that use an embedding model.
identity_option = click.option(
    "-i",
    "--identity",
    metavar="IDENTITY",
    shell_complete=complete_identity,
    help="Use only embedding services of this model identity.",
)

#: Shared by every command that can write file names as terminal links.
hyperlink_option = click.option(
    "--hyperlink",
    type=click.Choice(["auto", "always", "never"]),
    default="auto",
    show_default=True,
    help="Write file names as clickable links, where the terminal supports it.",
)
