# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Deciding how to convert between org and another format, and doing it.

There are three ways, tried in this order:

direct
    A function orgface has for the pair of formats.  Quickest, and needs
    nothing installed.
emacs
    org-export, run in the managed Emacs daemon, for the formats that
    ox- libraries write well.  Only from org.
pandoc
    Anything else.

:func:`plan` is the decision and :func:`run` is the doing; the first needs
no files and no programs, so it can be tested alone.
"""

from __future__ import annotations

import logging
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from . import formats, pandoc
from .formats import ORG
from .roff import RoffError, roff_to_org

log = logging.getLogger(__name__)

STDIO = "-"


class ConversionError(Exception):
    """The conversion can't be done as asked."""


# -- the ways ----------------------------------------------------------------

#: Direct conversions, by (from, to).
DIRECT: dict[tuple[str, str], Callable[[str], str]] = {
    ("man", ORG): roff_to_org,
}


@dataclass(frozen=True)
class EmacsTarget:
    """A format Emacs writes from org."""

    #: The ``ox-`` library to load.
    library: str
    #: The org-export backend, for the formats exported as text.
    backend: str = ""
    #: Or the function to call, for those that are written to a file.
    function: str = ""


EMACS: dict[str, EmacsTarget] = {
    "html": EmacsTarget("ox-html", backend="html"),
    "latex": EmacsTarget("ox-latex", backend="latex"),
    "pdf": EmacsTarget("ox-latex", function="org-latex-export-to-pdf"),
    "markdown": EmacsTarget("ox-gfm", backend="gfm"),
    "man": EmacsTarget("ox-man", backend="man"),
}


class EmacsLike(Protocol):
    """What running a conversion in Emacs needs from an Emacs."""

    def library_available(self, library: str) -> bool: ...

    def convert_export(
        self, path: Path, library: str, backend: str, directory: Path
    ) -> dict: ...

    def convert_call(
        self, path: Path, library: str, function: str, directory: Path
    ) -> dict: ...


# -- the decision ------------------------------------------------------------

@dataclass(frozen=True)
class Request:
    """What was asked for, before any of it is worked out."""

    inputs: tuple[str, ...]
    #: A file, or ``-`` or None for standard output.
    output: str | None = None
    source: str | None = None
    target: str | None = None
    #: An Emacs function to do it, whatever else would have.
    function: str | None = None


@dataclass(frozen=True)
class Plan:
    """How a request will be done."""

    source: str
    target: str
    way: Literal["direct", "emacs", "pandoc"]
    #: What does it: a function, an ``ox-`` library, a program.
    detail: str
    warnings: tuple[str, ...] = ()

    def __str__(self) -> str:
        return f"{self.source} -> {self.target} by {self.way} ({self.detail})"


def _named(filenames: Sequence[str | None]) -> str | None:
    """The one format FILENAMES suggest, if they agree about it."""
    found = {formats.from_filename(name) for name in filenames if name and name != STDIO}
    found.discard(None)
    if len(found) > 1:
        raise ConversionError(
            f"the inputs are of different formats ({', '.join(sorted(found))}); "
            "name the one to read with -f"
        )
    return found.pop() if found else None


def resolve_formats(request: Request) -> tuple[str, str]:
    """The formats to convert from and to.

    A format named in the request is used as given.  Otherwise it comes
    from the extension of the file names.  If just one side is known and
    it is not org, the other is org: that is what this command is for.
    """
    source = formats.canonical(request.source) if request.source else None
    target = formats.canonical(request.target) if request.target else None

    if request.function:
        if source not in (None, ORG):
            raise ConversionError(
                f"an Emacs function exports org, not {source}; drop -f or say -f org"
            )
        source = ORG
    if source is None:
        source = _named(request.inputs)
    if target is None and request.output not in (None, STDIO):
        target = formats.from_filename(request.output)

    if source is None and target is None and not request.function:
        raise ConversionError(
            "cannot tell what to convert; name a format with -f or -t, "
            "or use file names that show it"
        )
    if source is None:
        if target == ORG:
            raise ConversionError("cannot tell the format of the input; name it with -f")
        source = ORG
    if target is None:
        if request.function:
            # What the function makes is its own business.
            return source, request.function
        if source == ORG:
            raise ConversionError("cannot tell the format of the output; name it with -t")
        target = ORG
    return source, target


def plan(
    request: Request, emacs_has: Callable[[str], bool] | None = None
) -> Plan:
    """Decide how to do REQUEST.

    EMACS_HAS says whether an ``ox-`` library is there to be used; it is
    asked only if that settles the matter, since asking starts Emacs.
    """
    source, target = resolve_formats(request)
    if request.function:
        return Plan(source, target, "emacs", request.function)
    if source == target == ORG:
        raise ConversionError("both the input and the output are org; there is nothing to convert")

    direct = DIRECT.get((source, target))
    if direct is not None:
        return Plan(source, target, "direct", direct.__name__)

    warnings: list[str] = []
    if source == ORG and target in EMACS:
        wanted = EMACS[target]
        if emacs_has is None or emacs_has(wanted.library):
            return Plan(source, target, "emacs", wanted.function or wanted.library)
        warnings.append(
            f"{wanted.library} is not available in Emacs, so pandoc will write {target}"
        )
    elif source != ORG and target != ORG:
        warnings.append(
            f"neither the input ({source}) nor the output ({target}) is org; "
            "deferring to pandoc"
        )
    return Plan(source, target, "pandoc", pandoc.PROGRAM, tuple(warnings))


# -- the doing ---------------------------------------------------------------

def read_inputs(inputs: Sequence[str], stdin: bytes | None = None) -> list[bytes]:
    """The content of each of INPUTS; ``-`` is STDIN, read now if not given."""
    contents: list[bytes] = []
    for name in inputs:
        if name == STDIO:
            if stdin is None:
                stdin = sys.stdin.buffer.read()
            contents.append(stdin)
            continue
        try:
            contents.append(Path(name).read_bytes())
        except OSError as exc:
            raise ConversionError(f"cannot read {name}: {exc.strerror or exc}") from exc
    return contents


def decode(data: bytes) -> str:
    """DATA as text: UTF-8 if it is, else Latin-1, which old man pages often are."""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def run(
    chosen: Plan,
    request: Request,
    emacs: EmacsLike | None = None,
    stdin: bytes | None = None,
) -> bytes:
    """Do the conversion that CHOSEN decided, giving what it makes."""
    log.debug("converting %s", chosen)
    if chosen.way == "pandoc":
        return _pandoc(chosen, request, stdin)
    contents = read_inputs(request.inputs, stdin)
    text = "\n".join(decode(data) for data in contents)
    if chosen.way == "direct":
        try:
            return DIRECT[(chosen.source, chosen.target)](text).encode("utf-8")
        except RoffError as exc:
            raise ConversionError(str(exc)) from exc
    if emacs is None:
        raise ConversionError("Emacs is needed for this conversion")
    return _emacs(chosen, request, text, emacs)


def _pandoc(chosen: Plan, request: Request, stdin: bytes | None) -> bytes:
    if STDIO in request.inputs and stdin is None:
        stdin = sys.stdin.buffer.read()
    try:
        return pandoc.convert(
            request.inputs,
            formats.pandoc_name(chosen.source),
            formats.pandoc_name(chosen.target),
            stdin=stdin,
        )
    except pandoc.PandocError as exc:
        raise ConversionError(str(exc)) from exc


def _emacs(chosen: Plan, request: Request, text: str, emacs: EmacsLike) -> bytes:
    from ..emacs import DaemonError

    # Relative links and includes mean what they do to the person who wrote
    # them, so they are resolved from where the document is.
    files = [name for name in request.inputs if name != STDIO]
    directory = Path(files[0]).resolve().parent if len(files) == 1 and len(request.inputs) == 1 else Path.cwd()

    wanted = EMACS.get(chosen.target)
    with tempfile.TemporaryDirectory(prefix="orgface-") as folder:
        # A copy, in a directory of its own: some exporters write a file
        # beside their input, and that must not be somebody's own file.
        path = Path(folder) / "input.org"
        path.write_text(text, encoding="utf-8")
        try:
            if request.function:
                reply = emacs.convert_call(path, "", request.function, directory)
            elif wanted is not None and wanted.function:
                reply = emacs.convert_call(path, wanted.library, wanted.function, directory)
            elif wanted is not None:
                reply = emacs.convert_export(path, wanted.library, wanted.backend, directory)
            else:  # pragma: no cover - plan() only chooses emacs for these
                raise ConversionError(f"Emacs does not convert org to {chosen.target}")
        except DaemonError as exc:
            raise ConversionError(str(exc)) from exc
        if reply["kind"] == "file":
            return Path(reply["path"]).read_bytes()
        return reply["text"].encode("utf-8")
