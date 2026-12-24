# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""``orgface slurp inspirehep`` and ``orgface orger inspirehep``: parsing and output only."""

from __future__ import annotations

import logging
from pathlib import Path

import click

from ...cli import pass_context
from ...commands import HELP
from ...completers import complete_inspirehep_part
from ...config import resolve_section
from ..mirror import mirror_command
from . import core
from .client import Client

log = logging.getLogger(__name__)


@click.command("inspirehep", context_settings=HELP)
@click.option(
    "--author", metavar="WHO",
    help="Whose data: an INSPIRE author number, a BAI such as Brett.Viren.1, or an ORCID.",
)
@click.option(
    "-d", "--directory", type=click.Path(file_okay=False, path_type=Path),
    help="Write the dump here instead of the configured directory.",
)
@click.option(
    "--include", multiple=True, metavar="PART", shell_complete=complete_inspirehep_part,
    help=f"Fetch only this part of the data; repeat for several. One of {', '.join(core.PARTS)}. Default: all.",
)
@pass_context
def slurp(ctx, author, directory, include) -> None:
    """Fetch an author's InspireHEP data into a dated JSON file.

    Gathers the author's profile, with positions, advisors and
    experiments, the papers, a citation summary, seminars, students, and
    the records of the experiments and institutions named.  The API is
    public and needs no key.

    The file is named `inspirehep-DATE.json`, so a second fetch on the same
    day replaces the first and earlier days are kept.  The author is looked
    for, in order, on the command line, in the environment
    (ORGFACE_SLURP_INSPIREHEP_AUTHOR), and in the config file as `author`.
    A few hundred papers take about half a minute.
    """
    settings = resolve_section(
        ctx.config, "slurp.inspirehep", core.SLURP_SETTINGS,
        {"author": author, "directory": directory},
    )
    try:
        identifier = core.author_identifier(settings)
        client = Client(settings["url"], pause=max(0, settings["pause"]) / 1000)
        data = core.export(client, identifier, include, progress=lambda message: log.info("fetching %s", message))
        written = core.write_dump(data, core.dump_directory(settings))
    except core.InspireHEPError as exc:
        raise click.ClickException(str(exc)) from exc
    log.info("%s, in %d requests", core.summarize(data), client.requests)
    click.echo(written)


orger = mirror_command(
    "inspirehep",
    settings=core.ORGER_SETTINGS,
    render=core.render,
    error=core.InspireHEPError,
    default_output="inspirehep.org",
    help="""Make an org file of an author's InspireHEP data.

    Reads what `slurp inspirehep` kept, through HPI, so HPI's own config
    must point at the same directory.  The file has the profile, the
    employment and education, the experiments, the papers, the seminars
    and the students.  It is regenerated whole every time and is made
    read-only, because edits would be lost.
    """,
)
