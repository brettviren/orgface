# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""``org commit`` -- write an entry into today's org-roam daily note."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import click

from .. import dates
from .. import templates as tmpl
from .. import ui
from ..cli import Context, pass_context
from ..completers import complete_tags, complete_template
from ..emacs import DaemonError, Emacs
from . import record_options, recorded


def capture_options(default: str) -> Callable[[Callable], Callable]:
    """The options of ``commit``, shared with commands that capture like it.

    DEFAULT says in the help which template is used without ``-t``.
    """
    options = [
        click.option(
            "-m",
            "--message",
            "messages",
            metavar="TEXT",
            multiple=True,
            help="Entry text. The first -m is the title, later ones form the body. "
            "Without any -m an interactive capture is opened instead.",
        ),
        click.option(
            "-t",
            "--template",
            "template_spec",
            metavar="SPEC",
            shell_complete=complete_template,
            help="Dailies capture template to use, named by its key, its 0-based "
            f"index, or its description. Defaults to {default}. The built-in "
            "'todo' is the first template with its headline marked TODO.",
        ),
        click.option(
            "--date",
            "date_spec",
            metavar="WHEN",
            help="A date, absolute or relative: '2026-12-01', 'friday', 'dec 25 3pm', "
            "'tomorrow', 'in 3 days', '+2d'. With the 'todo' template it is the "
            "DEADLINE; with any other it is a reference date, an inactive timestamp.",
        ),
        click.option(
            "--tag",
            "tag_specs",
            metavar="TAG",
            shell_complete=complete_tags,
            multiple=True,
            help="Add TAG to the headline, whatever the template. One tag, or several "
            "separated by commas or colons ('a,b', 'a:b'); may be given more than once.",
        ),
        click.option(
            "--list-templates",
            is_flag=True,
            help="List the dailies capture templates the daemon offers and exit.",
        ),
        click.option(
            "--dry-run",
            is_flag=True,
            help="Print the capture text that would be handed to Emacs and exit.",
        ),
        click.option(
            "--gui",
            is_flag=True,
            help="Open an interactive capture in a new GUI frame rather than the tty.",
        ),
        click.option("-q", "--quiet", is_flag=True, help="Suppress the success summary."),
    ]

    def decorate(command: Callable) -> Callable:
        command = record_options(command)
        for option in reversed(options):
            command = option(command)
        return command

    return decorate


@click.command(context_settings={"help_option_names": ["-h", "--help"]})
@capture_options(default="the first template")
@pass_context
def commit(ctx: Context, **options: Any) -> None:
    """Record an entry in today's daily note, in the style of git commit.

    The first -m becomes the entry title and any further -m options become
    its body, so:

        org commit -m "Fixed the thing" -m "Took all day."

    A TODO with a deadline, tagged, in the first template:

        org commit -t todo --date "next friday" --tag work,urgent -m "Ship it"

    The user, host and current directory are recorded as properties of the
    entry; `log` shows them and can select by them.
    """
    capture(ctx, **options)


def capture(
    ctx: Context,
    *,
    messages: tuple[str, ...],
    template_spec: str | None,
    date_spec: str | None,
    tag_specs: tuple[str, ...],
    list_templates: bool,
    dry_run: bool,
    gui: bool,
    quiet: bool,
    user: str | None,
    host: str | None,
    path: Path | None,
    file: Path | None = None,
) -> None:
    """Carry out :func:`capture_options`, into FILE or else today's note.

    A template that cannot take the user, host and path is an error if any
    of them was given, and otherwise goes without.
    """
    properties = recorded(user, host, path).properties()
    insist = any(value is not None for value in (user, host, path))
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
            if file is not None:
                template, todo = tmpl.resolve(_templates(emacs), template_spec)
                text = ""
                if todo or when or tags:
                    tmpl.require_text(template)
                    text = tmpl.decorate(
                        template, todo=todo, when=when, tags=tags
                    ).effective_body()
                emacs.capture_file_interactive(
                    file, template.key, text, properties, gui=gui
                )
                return
            if when or tags:
                raise click.UsageError("--date and --tag need at least one -m")
            keys = None
            if template_spec is not None:
                chosen = tmpl.select(_templates(emacs), template_spec)
                if chosen is tmpl.TODO:
                    raise click.UsageError("the todo template needs at least one -m")
                keys = chosen.key
            emacs.capture_interactive(keys, properties, gui=gui)
            return

        template, todo = tmpl.resolve(_templates(emacs), template_spec)
        tmpl.require_text(template)

        title = messages[0].strip()
        if not title:
            raise click.ClickException("the first -m must not be empty")
        try:
            decorated = tmpl.decorate(
                template, todo=todo, when=when, tags=tags, properties=properties,
                roam=file is None,
            )  # fmt: skip
        except tmpl.TemplateError as exc:
            if insist:
                raise
            decorated = tmpl.decorate(template, todo=todo, when=when, tags=tags)
            click.echo(f"warning: user, host and path not recorded: {exc}", err=True)
        filled = tmpl.fill(
            decorated,
            title,
            tmpl.join_body(messages[1:]),
            roam=file is None,
        )

        for warning in filled.warnings:
            click.echo(f"warning: {warning}", err=True)

        if dry_run:
            click.echo(filled.text)
            return

        if file is not None:
            result = emacs.capture_file(file, template.key, filled.text)
        else:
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
