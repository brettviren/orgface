# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""The recent entries of a taxon: what one of the capture commands writes.

A taxon is named after its command and is told by where that command puts
things.  ``commit`` is every entry of the daily notes, ``note`` those of the
configured org-roam topic and ``todo`` those of the todo file.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from pathlib import Path

from .config import Config, todo_file
from .dailies import Entry, Selection, iter_entries, iter_file_entries, take
from .emacs import Emacs
from .locations import resolve

TAXA = ("commit", "note", "todo")

#: Each taxon in the singular and the plural.
SPELLINGS = tuple(name for taxon in TAXA for name in (taxon, f"{taxon}s"))


class ListingError(Exception):
    """The entries of a taxon could not be read."""


def singular(spelling: str) -> str:
    """The taxon that one of :data:`SPELLINGS` names."""
    return spelling.removesuffix("s")


def entries(
    config: Config,
    taxon: str,
    selection: Selection = Selection(),
    limit: int | None = None,
    reverse: bool = False,
    refresh: bool = False,
    offline: bool = False,
) -> list[Entry]:
    """The LIMIT most recent entries of TAXON in SELECTION, newest first.

    REFRESH asks Emacs again for where the daily notes are.  OFFLINE never
    asks Emacs anything, and fails if that is needed.
    """
    try:
        found = _iterate(config, taxon, selection, refresh, offline)
        return take(found, limit, reverse)
    except OSError as exc:
        raise ListingError(str(exc)) from exc


def find(
    config: Config, taxon: str, idents: Sequence[str], refresh: bool = False
) -> tuple[list[Entry], list[str]]:
    """Entries of TAXON answering to any of IDENTS, and the idents none does."""
    every = entries(config, taxon, refresh=refresh)
    found = [e for e in every if any(e.answers_to(ident) for ident in idents)]
    missing = [i for i in idents if not any(e.answers_to(i) for e in found)]
    return found, missing


def _iterate(
    config: Config, taxon: str, selection: Selection, refresh: bool, offline: bool
) -> Iterator[Entry]:
    if taxon == "commit":
        locations = resolve(
            config, Emacs(config), refresh=refresh, allow_daemon=not offline
        )
        return iter_entries(locations.dailies_path, selection)
    if taxon == "note" and offline:
        raise ListingError("only the Emacs daemon knows the file of a topic")
    path = _topic_file(config) if taxon == "note" else _todo_file(config)
    return iter_file_entries(path, selection)


def _topic_file(config: Config) -> Path:
    """The file of the configured topic, which only org-roam's database knows."""
    found = Emacs(config).topic(config.note_topic).get("file")
    if not found:
        raise ListingError(f"no org-roam note titled {config.note_topic!r}")
    return Path(found)


def _todo_file(config: Config) -> Path:
    path = todo_file(config)
    if not path.is_file():
        raise ListingError(f"no todo file: {path}")
    return path
