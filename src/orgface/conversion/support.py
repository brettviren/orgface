# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""What orgface itself knows how to convert, for ``convert --list``.

Only what has explicit support is listed.  Everything else is pandoc's, and
pandoc is the one to ask what that is.
"""

from __future__ import annotations

from dataclasses import dataclass

from . import formats
from .engine import DIRECT, EMACS
from .formats import ORG

PANDOC_NOTE = (
    "Any other format is converted by pandoc.  Its formats are listed by\n"
    "`pandoc --list-input-formats` and `pandoc --list-output-formats`."
)


@dataclass(frozen=True)
class Support:
    """One conversion with explicit support."""

    source: str
    target: str
    #: ``direct`` when orgface does it, ``emacs`` when org-export does.
    way: str
    #: The Python or Elisp function that does it.
    function: str
    #: Where that function comes from.
    origin: str

    @property
    def conversion(self) -> str:
        return f"{_named(self.source)} -> {_named(self.target)}"


def _named(name: str) -> str:
    """NAME with the other names it goes by."""
    known = formats.lookup(name)
    if known is None or not known.aliases:
        return name
    return f"{name} ({', '.join(known.aliases)})"


def supported() -> list[Support]:
    """The conversions with explicit support, direct ones first."""
    rows = [
        Support(source, target, "direct", function.__name__, function.__module__)
        for (source, target), function in DIRECT.items()
    ]
    for target, how in EMACS.items():
        function = how.function or f"org-export-as '{how.backend}"
        rows.append(Support(ORG, target, "emacs", function, how.library))
    return rows


def format_support(rows: list[Support] | None = None) -> str:
    """ROWS as a table, with the note about pandoc after it."""
    rows = supported() if rows is None else rows
    cells = [(r.conversion, r.way, r.function, r.origin) for r in rows]
    widths = [max(len(cell[i]) for cell in cells) for i in range(3)]
    lines = [
        f"{a:<{widths[0]}}  {b:<{widths[1]}}  {c:<{widths[2]}}  {d}"
        for a, b, c, d in cells
    ]
    return "\n".join(lines) + "\n"
