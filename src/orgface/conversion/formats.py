# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""The names of document formats, and how to tell which one a file is.

A format has one canonical name, any number of aliases a person might
type, and the file name extensions that suggest it.  Anything not listed
here is not an error: it is passed on to pandoc under the name it was
given, since pandoc knows many formats (``docx``, ``rst``,
``markdown_strict``, ``gfm+footnotes``...) that orgface should not have
to list.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

#: The format everything converts to or from.
ORG = "org"


@dataclass(frozen=True)
class Format:
    """One kind of document."""

    name: str
    aliases: tuple[str, ...] = ()
    extensions: tuple[str, ...] = ()
    #: What pandoc calls it, if that is not :attr:`name`.
    pandoc: str | None = None

    @property
    def pandoc_name(self) -> str:
        return self.pandoc or self.name


FORMATS: tuple[Format, ...] = (
    Format(ORG, extensions=(".org",)),
    Format("html", aliases=("html5", "htm"), extensions=(".html", ".htm")),
    Format("latex", aliases=("tex",), extensions=(".tex", ".latex")),
    Format("pdf", extensions=(".pdf",)),
    # Markdown means GitHub-flavoured, as it does to most people who write it
    # for the web; ox-gfm is its exporter, and pandoc is told the same.
    Format(
        "markdown",
        aliases=("gfm", "md"),
        extensions=(".md", ".markdown", ".mkd"),
        pandoc="gfm",
    ),
    # man macros and the roff that surrounds them are one format here:
    # ox-man writes it and the direct reader reads it.
    Format(
        "man",
        aliases=("roff", "troff", "nroff"),
        extensions=(".man", ".roff", ".nroff", ".troff", ".tr"),
    ),
)

_BY_NAME: dict[str, Format] = {}
for _format in FORMATS:
    for _name in (_format.name, *_format.aliases):
        _BY_NAME[_name] = _format

_BY_EXTENSION: dict[str, Format] = {
    extension: format_ for format_ in FORMATS for extension in format_.extensions
}

#: ``page.1``, ``page.3p``, ``page.8`` and the like: man page sections.
_SECTION_EXTENSION = re.compile(r"\.[0-9][a-z]*$", re.IGNORECASE)


def lookup(name: str) -> Format | None:
    """The format called NAME, or None if orgface does not know it."""
    return _BY_NAME.get(name.strip().lower())


def canonical(name: str) -> str:
    """NAME as orgface calls it; names it does not know are left as they are.

    Those are pandoc's to interpret, so they must not be altered -- not
    even in case, which pandoc's extensions (``markdown+smart``) keep.
    """
    known = lookup(name)
    return known.name if known else name


def pandoc_name(name: str) -> str:
    """NAME as pandoc calls it."""
    known = lookup(name)
    return known.pandoc_name if known else name


def from_filename(filename: str | Path) -> str | None:
    """The canonical format that FILENAME's extension suggests, if any.

    ``-`` (standard input or output) has no extension and so suggests
    nothing.
    """
    suffix = Path(str(filename)).suffix.lower()
    if not suffix:
        return None
    if suffix in _BY_EXTENSION:
        return _BY_EXTENSION[suffix].name
    if _SECTION_EXTENSION.fullmatch(suffix):
        return "man"
    return None
