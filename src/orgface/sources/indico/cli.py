# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""``orgface slurp indico`` and ``orgface orger indico``: parsing and output only."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path

import click

from ...cli import pass_context
from ...commands import HELP
from ...config import ConfigError, resolve_section
from ..mirror import mirror_command
from . import core
from .selection import DETAILS, MATERIALS, View, parse_views

log = logging.getLogger(__name__)


def _adhoc(**options) -> View | None:
    """The view the command line asks for, if it asks for one."""
    given = {k: v for k, v in options.items() if v not in (None, (), False)}
    if not {"category", "event", "favorites", "managing", "mine", "title"} & given.keys():
        if given:
            raise click.UsageError(
                f"--{next(iter(given))} needs --category, --event, --favorites, --managing, --mine or --title to say what to slurp"
            )
        return None
    table = {k: list(v) if isinstance(v, tuple) else v for k, v in given.items()}
    try:
        return parse_views({"adhoc": table})["adhoc"]
    except ConfigError as exc:
        raise click.UsageError(str(exc)) from exc


@click.command("indico", context_settings=HELP)
@click.argument("views", nargs=-1, metavar="[VIEW]...")
@click.option("-i", "--instance", "only", multiple=True, metavar="NAME", help="Only this site; repeat for several.")
@click.option("--category", multiple=True, type=int, metavar="N", help="Slurp this category and all below it.")
@click.option("--event", multiple=True, type=int, metavar="N", help="Slurp this event.")
@click.option("--favorites", is_flag=True, help="Slurp the categories I have favorited on the site.")
@click.option("--managing", is_flag=True, help="Slurp the categories I have management rights in.")
@click.option("--mine", is_flag=True, help="Keep only events I chair, or speak at or author a talk at.")
@click.option("--title", metavar="REGEX", help="Keep only events with a title that matches.")
@click.option("--detail", type=click.Choice(DETAILS), help="Events only, or also their agendas. Default: events.")
@click.option("--materials", type=click.Choice(MATERIALS), help="Download the files of all, or only my, contributions.")
@click.option("--since", metavar="WHEN", help="First day: all, incremental, 2025-03-01, -90d. Default: all.")
@click.option("--until", metavar="WHEN", help="Last day: all, today, 2025-03-31, +1y. Default: +1y.")
@click.option("-d", "--directory", type=click.Path(file_okay=False, path_type=Path), help="Keep everything here.")
@click.option("-n", "--plan", is_flag=True, help="Say what would be fetched, and fetch nothing.")
@click.option("--check", is_flag=True, help="Try each site and its credentials, and fetch nothing.")
@pass_context
def slurp(ctx, views, only, category, event, favorites, managing, mine, title, detail, materials, since, until, directory, plan, check) -> None:
    """Keep parts of Indico sites as a journal.

    Sites and views are defined in the config file, under
    `[slurp.indico.instance.NAME]` and `[slurp.indico.view.NAME]`.  A view
    says which categories or events of which sites, how much of them (the
    events, or their agendas too), and which attached files to download.
    Name views to run just those; give none to run them all.

    Without a view in the config, give --category, --event, --favorites or
    --managing to say what to keep.  The last two are the categories of your
    dashboard, looked up on the site; they need a token with `read:everything`.  Everything a run fetches is added to what earlier runs kept, in
    files that are never changed, so views may overlap and be run in any
    order.  A view with `since = "incremental"` goes on from where its last
    run left off.  Without credentials only public events are seen.

    --plan says what would be asked; --check tests the sites and credentials.
    """
    settings = resolve_section(
        ctx.config, "slurp.indico", core.SLURP_SETTINGS, {"directory": directory}
    )
    try:
        instances, configured = core.load(settings)
        extra = _adhoc(
            category=category, event=event, favorites=favorites, managing=managing, mine=mine, title=title, detail=detail,
            materials=materials, since=since, until=until,
        )
        if check:
            chosen = [instances[n] for n in only] if only else list(instances.values())
            if not chosen:
                raise core.IndicoSourceError("no instances: define [slurp.indico.instance.NAME] in the config")
            for site in chosen:
                click.echo(core.check(site, settings))
            return
        work = core.select(instances, configured, views, only, extra)
        if plan:
            for site, view in work:
                click.echo(core.describe(site, view, settings))
            return
        failures = []
        for site, view in work:
            log.info("%s/%s", site.name, view.name)

            def progress(message: str, name: str = site.name) -> None:
                log.info("%s: %s", name, message)

            try:
                result = core.run_view(site, view, settings, now=datetime.now(UTC), progress=progress)
            except core.IndicoSourceError as exc:
                log.error("%s", exc)
                failures.append(str(exc))
                continue
            log.info("%s", result.summary())
            click.echo(result.path)
        if failures:
            raise core.IndicoSourceError(f"{len(failures)} of {len(work)} runs failed: {failures[0]}")
    except core.IndicoSourceError as exc:
        raise click.ClickException(str(exc)) from exc


orger = mirror_command(
    "indico",
    settings=core.ORGER_SETTINGS,
    render=core.render,
    error=core.IndicoSourceError,
    default_output="indico.org",
    help="""Make an org file of what was kept from Indico sites.

    Reads the journal that `slurp indico` wrote, through HPI, so HPI's own
    config must point at the same directory.  The file has a heading for each
    site, and below it the categories, the events with their agendas, and
    the files attached.  Every entry has an ID and a CUSTOM_ID that come from
    the site's own numbers, so they do not change as more is slurped.  It is
    regenerated whole every time and is made read-only, because edits would
    be lost.
    """,
)
