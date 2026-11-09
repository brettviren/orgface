# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""``org commit`` -- write an entry into today's org-roam daily note."""

from __future__ import annotations

from pathlib import Path

import click

from .. import dates
from .. import templates as tmpl
from .. import ui
from ..cli import Context, pass_context
from ..emacs import DaemonError, Emacs


@click.command(context_settings={"help_option_names": ["-h", "--help"]})
@click.option(
    "-m",
    "--message",
    "messages",
    metavar="TEXT",
    multiple=True,
    help="Entry text. The first -m is the title, later ones form the body. "
    "Without any -m an interactive capture is opened instead.",
)
@click.option(
    "-t",
    "--template",
    "template_spec",
    metavar="SPEC",
    help="Dailies capture template to use, named by its key, its 0-based "
    "index, or its description. Defaults to the first template. The built-in "
    "'todo' is the first template with its headline marked TODO.",
)
@click.option(
    "--date",
    "date_spec",
    metavar="WHEN",
    help="A date, absolute or relative: '2026-12-01', 'friday', 'dec 25 3pm', "
    "'tomorrow', 'in 3 days', '+2d'. With the 'todo' template it is the "
    "DEADLINE; with any other it is a reference date, an inactive timestamp.",
)
@click.option(
    "--tag",
    "tag_specs",
    metavar="TAG",
    multiple=True,
    help="Add TAG to the headline, whatever the template. One tag, or several "
    "separated by commas or colons ('a,b', 'a:b'); may be given more than once.",
)
@click.option(
    "--list-templates",
    is_flag=True,
    help="List the dailies capture templates the daemon offers and exit.",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Print the capture text that would be handed to Emacs and exit.",
)
@click.option(
    "--gui",
    is_flag=True,
    help="Open an interactive capture in a new GUI frame rather than the tty.",
)
@click.option("-q", "--quiet", is_flag=True, help="Suppress the success summary.")
@pass_context
def commit(
    ctx: Context,
    messages: tuple[str, ...],
    template_spec: str | None,
    date_spec: str | None,
    tag_specs: tuple[str, ...],
    list_templates: bool,
    dry_run: bool,
    gui: bool,
    quiet: bool,
) -> None:
    """Record an entry in today's daily note, in the style of git commit.

    The first -m becomes the entry title and any further -m options become
    its body, so:

        org commit -m "Fixed the thing" -m "Took all day."

    A TODO with a deadline, tagged, in the first template:

        org commit -t todo --date "next friday" --tag work,urgent -m "Ship it"
    """
    emacs = Emacs(ctx.config)

    try:
        if list_templates:
            available = tmpl.offered(_templates(emacs))
            click.echo(ui.format_templates(available))
            return

        tags = tmpl.parse_tags(tag_specs)
        when = dates.parse_when(date_spec) if date_spec is not None else None

        if not messages:
            if dry_run:
                raise click.UsageError("--dry-run needs at least one -m")
            if when or tags:
                raise click.UsageError("--date and --tag need at least one -m")
            keys = None
            if template_spec is not None:
                chosen = tmpl.select(_templates(emacs), template_spec)
                if chosen is tmpl.TODO:
                    raise click.UsageError("the todo template needs at least one -m")
                keys = chosen.key
            emacs.capture_interactive(keys, gui=gui)
            return

        template, todo = tmpl.resolve(_templates(emacs), template_spec)
        if template.body_kind not in {"string", "nil"}:
            raise click.ClickException(
                f"template {template.key!r} builds its text from a "
                f"{template.body_kind}, which cannot be filled from the "
                f"command line; run 'commit' without -m to capture "
                f"interactively"
            )

        title = messages[0].strip()
        if not title:
            raise click.ClickException("the first -m must not be empty")
        body = tmpl.join_body(messages[1:])
        filled = tmpl.fill(
            tmpl.decorate(template, todo=todo, when=when, tags=tags), title, body
        )

        for warning in filled.warnings:
            click.echo(f"warning: {warning}", err=True)

        if dry_run:
            click.echo(filled.text)
            return

        result = emacs.commit(template.key, filled.text)
    except (tmpl.TemplateError, dates.DateError) as exc:
        raise click.ClickException(str(exc)) from exc
    except DaemonError as exc:
        raise click.ClickException(str(exc)) from exc

    if quiet:
        return

    written = result.get("file")
    path = Path(written) if written else None
    where = path.name if path else "today's note"
    click.echo(ui.format_capture_summary(where, title, path, tags))


def _templates(emacs: Emacs) -> list[tmpl.Template]:
    try:
        info = emacs.info()
    except DaemonError as exc:
        raise click.ClickException(str(exc)) from exc
    return tmpl.parse_templates(info.get("templates") or [])
