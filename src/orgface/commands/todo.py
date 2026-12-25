# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""``org todo`` -- ``org commit -t todo``, into one file for org-agenda."""

from __future__ import annotations

from typing import Any

import click

from .. import templates as tmpl
from ..cli import Context, pass_context
from ..config import ConfigError, todo_file
from .commit import capture, capture_options


@click.command(context_settings={"help_option_names": ["-h", "--help"]})
@capture_options(default="'todo'")
@pass_context
def todo(ctx: Context, template_spec: str | None, **options: Any) -> None:
    """Record a TODO in the todo file.

    Like `commit -t todo`, but the entry goes to the one file named by
    todo.file ("~/org/todo.org" unless configured otherwise) rather than to
    a daily note, so that org-agenda has only that file to check:

        org todo --date "next friday" --tag work,urgent -m "Ship it"

    The options are those of `commit`, and the user, host and current
    directory are recorded as it records them. A -t given here replaces the implied
    `-t todo`; the entry still goes to the todo file.
    """
    try:
        file = todo_file(ctx.config)
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from exc
    if template_spec is None:
        template_spec = tmpl.TODO_KEY
    capture(ctx, template_spec=template_spec, file=file, **options)
