# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""``orgface convert`` -- convert files to and from org.

The name is shared with the ``convert`` nodes of ``orgface run``, which make
text of what a slurp kept.  Both stay: if the first word after ``convert``
is the name of a source, it is that node; otherwise the arguments are those
of converting documents.
"""

from __future__ import annotations

import sys
from pathlib import Path

import click

from ..cli import Context, pass_context
from ..completers import (
    complete_convertible,
    complete_file,
    complete_input_format,
    complete_output_format,
)
from ..sources import registry
from . import HELP
from .sourcegroup import SourceGroup

FILES_HELP = """\
Convert files to or from org-mode markup.

Name the files to read; `-` is standard input.  Several are read as one
document.  The result goes to the file named by -o, or to standard output.

Which formats are converted from and to comes from -f and -t, or else from
the extensions of the file names.  When only one of them is known and it
is not org, the other is org.  Org to org, being nothing to do, is an
error.

How it is converted, the first that applies:

\b
1. orgface does it itself: man pages and roff source (.man, .1 to .9,
   .roff, .nroff) to org, in the form that ox-man exports.
2. Emacs does it, from org: html, latex, pdf (through latex), markdown
   (GitHub-flavoured, with ox-gfm) and man, roff, troff and nroff (with
   ox-man).  -E NAME says which Emacs function to use instead.
3. pandoc does it.  This includes any conversion in which neither side is
   org, which also draws a warning.

\b
    orgface convert page.1 -o page.org     # a man page to org
    orgface convert notes.org -o notes.pdf # via Emacs and LaTeX
    orgface convert -t html < notes.org    # to standard output
    orgface convert -f docx -o a.org a.docx
    orgface convert notes.org -t html -E org-html-export-as-html

Run `orgface convert --list` to see the sources that make text of what a
slurp has kept, and `orgface convert SOURCE --help` for one of them.
"""


@click.command(name="convert", context_settings=HELP, help=FILES_HELP, short_help="Convert files to and from org.")
@click.argument("files", nargs=-1, metavar="[FILE]...", shell_complete=complete_convertible)
@click.option(
    "-f", "-r", "--from", "--read", "source",
    metavar="FORMAT",
    shell_complete=complete_input_format,
    help="The format to read; the same as pandoc's -f/--from and -r/--read.",
)
@click.option(
    "-t", "-w", "--to", "--write", "target",
    metavar="FORMAT",
    shell_complete=complete_output_format,
    help="The format to write; the same as pandoc's -t/--to and -w/--write.",
)
@click.option(
    "-o", "--output",
    metavar="FILE",
    shell_complete=complete_file,
    help="Write here, or to standard output if this is - or is not given.",
)
@click.option(
    "-E", "--emacs-function", "function",
    metavar="FUNCNAME",
    help="Convert with this Emacs function instead of by the usual order.",
)
@pass_context
def files_command(
    ctx: Context,
    files: tuple[str, ...],
    source: str | None,
    target: str | None,
    output: str | None,
    function: str | None,
) -> None:
    from ..conversion import ConversionError, Request, plan, run
    from ..emacs import DaemonError, Emacs

    if not files:
        if not (source or target or output or function):
            click.echo(click.get_current_context().get_help())
            return
        # As with pandoc, options and no files means standard input.
        files = ("-",)
    request = Request(
        inputs=files,
        output=output,
        source=source,
        target=target,
        function=function,
    )
    emacs = Emacs(ctx.config)

    def has(library: str) -> bool:
        try:
            return emacs.library_available(library)
        except DaemonError as exc:
            raise click.ClickException(str(exc)) from exc

    try:
        chosen = plan(request, emacs_has=has)
        for warning in chosen.warnings:
            click.echo(f"warning: {warning}", err=True)
        data = run(chosen, request, emacs=emacs)
    except ConversionError as exc:
        raise click.ClickException(str(exc)) from exc

    if output in (None, "-"):
        sys.stdout.flush()
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
        return
    try:
        Path(output).write_bytes(data)
    except OSError as exc:
        raise click.ClickException(f"cannot write {output}: {exc.strerror or exc}") from exc


def _indented(text: str) -> str:
    return "".join(f"  {line}\n" for line in text.splitlines())


class Convert(SourceGroup):
    """Convert files to and from org, or make text of what a SOURCE has kept.

    With a source named first, it is the `convert` node of that source: it
    extracts the text of files a slurp kept, such as slides and papers, into
    org files.  It reads what is already on this computer and fetches
    nothing; a file that has been converted is not converted again.  Each
    source is configured in its own `[convert.SOURCE]` table of the config
    file; see `orgface config show`.

    Anything else is the conversion of files; see `orgface convert -h`.
    """

    def _list(self, ctx: click.Context, param: click.Parameter, value: bool) -> None:
        if value and not ctx.resilient_parsing:
            from ..conversion.support import PANDOC_NOTE, format_support
            from .sourcegroup import format_listing

            click.echo("Source types, with a convert node of their own:")
            click.echo(_indented(format_listing(registry(self.kind).values())), nl=False)
            click.echo("\nFile formats converted by orgface itself or by Emacs:")
            click.echo(_indented(format_support()), nl=False)
            click.echo(f"\n{PANDOC_NOTE}")
            ctx.exit()

    def make_context(self, info_name, args, parent=None, **extra):
        args = list(args)
        if args and (args[0] == "--list" or args[0] in registry(self.kind)):
            return super().make_context(info_name, args, parent=parent, **extra)
        return files_command.make_context(info_name, args, parent=parent, **extra)


convert = Convert("convert", name="convert", help=Convert.__doc__, short_help="Convert files to and from org.")
