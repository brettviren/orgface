# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""The ``orgface orger NAME`` command shared by sources made with an orger ``Mirror``.

Every such source takes the same options and settings: where to write,
whether to print instead, whether to run pandoc, and the style of
timestamps.  They are declared once here, so sources agree by construction.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import click

from ..cli import pass_context
from ..commands import HELP
from ..config import resolve_section
from ..hpi import TIMESTAMPS


def mirror_command(
    source: str,
    *,
    settings: tuple,
    render: Callable[..., Path | None],
    error: type[Exception],
    default_output: str,
    help: str,
    directory: bool = False,
    options: tuple[click.Option, ...] = (),
) -> click.Command:
    """The ``orger`` command of ``source``.

    ``render`` writes the org file given ``to``, ``stdout``, ``pandoc``,
    ``timestamps`` and ``hpi_config``, returns the file or None, and raises
    ``error`` for what the user can act on.  ``help`` is the command's help.

    A source whose output is a directory of files, made by an orger ``Tree``,
    says so with ``directory``.  ``options`` are more options of the command,
    each the same name as a setting of the source; whatever they and the
    settings come to is given to ``render`` as more keywords.
    """
    what = "directory" if directory else "org file"

    @click.option(
        "--to", "output",
        type=click.Path(file_okay=not directory, dir_okay=directory, path_type=Path),
        help=f"The {what} to write. Default: the configured output, else {default_output}.",
    )
    @click.option("--stdout", is_flag=True, help="Print the org text instead of writing a file.")
    @click.option(
        "--pandoc/--no-pandoc", default=None,
        help="Convert bodies to org with pandoc; slow for a lot of text.",
    )
    @click.option(
        "--timestamps", type=click.Choice(TIMESTAMPS), help="The style of timestamps."
    )
    @pass_context
    def command(ctx, output, stdout, pandoc, timestamps, **more) -> None:
        resolved = resolve_section(
            ctx.config, f"orger.{source}", settings,
            {"output": output, "pandoc": pandoc, "timestamps": timestamps, **more},
        )
        try:
            written = render(
                to=resolved["output"], stdout=stdout, pandoc=resolved["pandoc"],
                timestamps=resolved["timestamps"], hpi_config=resolved["hpi_config"],
                **{name: resolved[name] for name in more},
            )
        except error as exc:
            raise click.ClickException(str(exc)) from exc
        if written is not None:
            click.echo(written)

    command.__doc__ = help
    made = click.command(source, context_settings=HELP)(command)
    made.params.extend(options)
    return made


__all__ = ["mirror_command"]
