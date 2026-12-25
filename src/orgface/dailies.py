# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Reading org-roam daily notes into log entries.

Daily notes are plain files, so ``org log`` reads them directly rather than
paying for a round trip to Emacs.  Only the locations of the notes come from
the daemon, and those are cached.

Each top level heading in a daily note is one entry -- the unit an
``org commit`` creates -- which makes it the natural analogue of a commit.
Any content ahead of the first heading becomes a preamble entry so nothing
in a hand-edited file is silently dropped.

The files ``org note`` and ``org todo`` write hold entries of the same shape,
so they are read here too.  Only their names differ: they give no date.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from itertools import islice
from pathlib import Path, PurePath

from .states import Matcher

# Daily note file names, per the stock "%<%Y-%m-%d>.org" target.
DAILY_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})\.org$")

_PROPERTY_DRAWER_START = re.compile(r"^\s*:PROPERTIES:\s*$", re.IGNORECASE)
_LOGBOOK_START = re.compile(r"^\s*:LOGBOOK:\s*$", re.IGNORECASE)
_PROPERTY_DRAWER_END = re.compile(r"^\s*:END:\s*$", re.IGNORECASE)
_PROPERTY_RE = re.compile(r"^\s*:([^:]+):\s*(.*?)\s*$")
_KEYWORD_RE = re.compile(r"^\s*#\+(\w[\w-]*):\s*(.*?)\s*$")
_HEADING_RE = re.compile(r"^(\*+)\s+(.*)$")
_TAGS_RE = re.compile(r"\s+(:(?:[\w@#%]+:)+)\s*$")
_PLANNING_RE = re.compile(r"^\s*(?:DEADLINE|SCHEDULED|CLOSED):")
_TODO_RE = re.compile(r"^([A-Z][A-Z0-9_-]{1,})\s+(.*)$")

# Active <...> and inactive [...] org timestamps.
_TIMESTAMP = (
    r"[<\[](\d{4})-(\d{2})-(\d{2})(?:\s+[^\s\]>]+)?"
    r"(?:\s+(\d{1,2}):(\d{2})(?::(\d{2}))?)?[^\]>]*[>\]]"
)
_TIMESTAMP_RE = re.compile(_TIMESTAMP)

# A line holding nothing but a timestamp, as the stock dailies template's
# "%T" produces.  It is the entry's date rather than part of what was
# written, so it is reported separately instead of twice.
_TIMESTAMP_LINE_RE = re.compile(r"^\s*" + _TIMESTAMP + r"\s*$")


class DailiesError(Exception):
    """The daily notes directory is unusable."""


@dataclass(frozen=True)
class Entry:
    """One heading in a daily note, or in another file of entries.

    DAY is what the name of the file says, so None outside the dailies.
    """

    day: date | None
    path: Path
    index: int
    heading: str
    body: str
    timestamp: datetime | None = None
    node_id: str | None = None
    todo: str | None = None
    tags: tuple[str, ...] = ()
    level: int = 1
    user: str | None = None
    host: str | None = None
    directory: str | None = None

    @property
    def when(self) -> datetime:
        """Best known time for ordering and filtering.

        An entry that is not :attr:`dated` sorts as older than any that is.
        """
        if self.timestamp is not None:
            return self.timestamp
        if self.day is None:
            return datetime.min
        return datetime(self.day.year, self.day.month, self.day.day)

    @property
    def dated(self) -> bool:
        """Whether there is any telling when this was written."""
        return self.timestamp is not None or self.day is not None

    @property
    def headline(self) -> str:
        """The title, after the TODO keyword if there is one."""
        heading = self.heading or "(untitled)"
        return f"{self.todo} {heading}" if self.todo else heading

    def answers_to(self, ident: str) -> bool:
        """Whether IDENT is the org ID or handle of this, or in its headline.

        The ID may be that of the file, which all entries without one of
        their own answer to.  Case does not matter in a headline.
        """
        if ident in (self.node_id, self.ident, self.short_ident()):
            return True
        text = ident.strip().casefold()
        return bool(text) and text in self.headline.casefold()

    @property
    def ident(self) -> str:
        """A stable-ish handle, in the spirit of a commit name."""
        base = self.node_id or self.path.stem
        return f"{base}#{self.index}"

    def short_ident(self) -> str:
        base = self.node_id or self.path.stem
        if self.node_id:
            base = self.node_id.split("-")[0]
        return f"{base}#{self.index}"


@dataclass(frozen=True)
class Origin:
    """By whom and where the entries wanted were written.

    What is None, or empty, is not asked about; an entry that does not
    record what is asked about is not wanted.  PATHS are different
    spellings of one directory.  PARENTS also takes entries from any
    directory above it, and CHILDREN from any below.
    """

    user: str | None = None
    host: str | None = None
    paths: tuple[Path, ...] = ()
    parents: bool = False
    children: bool = False

    def matches(self, entry: Entry) -> bool:
        if self.user is not None and entry.user != self.user:
            return False
        if self.host is not None and entry.host != self.host:
            return False
        if not self.paths:
            return True
        if not entry.directory:
            return False
        where = PurePath(entry.directory)
        return any(
            where == path
            or (self.parents and path.is_relative_to(where))
            or (self.children and where.is_relative_to(path))
            for path in self.paths
        )


@dataclass
class DailyNote:
    """A parsed daily note, or other file of entries, which has no day."""

    day: date | None
    path: Path
    node_id: str | None = None
    title: str | None = None
    entries: list[Entry] = field(default_factory=list)


def daily_files(directory: Path) -> list[tuple[date, Path]]:
    """Return ``(day, path)`` for every daily note, oldest first."""
    if not directory.is_dir():
        raise DailiesError(f"{directory}: no such directory")
    found: list[tuple[date, Path]] = []
    for path in directory.iterdir():
        match = DAILY_RE.match(path.name)
        if not match or not path.is_file():
            continue
        try:
            day = date(int(match[1]), int(match[2]), int(match[3]))
        except ValueError:
            continue  # e.g. 2026-02-31.org
        found.append((day, path))
    found.sort()
    return found


def _parse_timestamp(text: str) -> datetime | None:
    match = _TIMESTAMP_RE.search(text)
    if not match:
        return None
    year, month, day, hour, minute, second = match.groups()
    try:
        return datetime(
            int(year),
            int(month),
            int(day),
            int(hour) if hour else 0,
            int(minute) if minute else 0,
            int(second) if second else 0,
        )
    except ValueError:
        return None


def _split_heading(text: str) -> tuple[str | None, str, tuple[str, ...]]:
    """Split a heading into TODO keyword, title, and tags."""
    tags: tuple[str, ...] = ()
    tag_match = _TAGS_RE.search(text)
    if tag_match:
        tags = tuple(t for t in tag_match.group(1).split(":") if t)
        text = text[: tag_match.start()].rstrip()

    todo = None
    todo_match = _TODO_RE.match(text)
    if todo_match and todo_match.group(1) not in {"A", "I"}:
        todo, text = todo_match.group(1), todo_match.group(2)
    return todo, text.strip(), tags


def _strip_drawer(lines: list[str]) -> tuple[dict[str, str], list[str]]:
    """Pull a leading :PROPERTIES: drawer off LINES."""
    properties: dict[str, str] = {}
    index = 0
    while index < len(lines) and not lines[index].strip():
        index += 1
    if index < len(lines) and _PROPERTY_DRAWER_START.match(lines[index]):
        index += 1
        while index < len(lines) and not _PROPERTY_DRAWER_END.match(lines[index]):
            match = _PROPERTY_RE.match(lines[index])
            if match:
                properties[match.group(1).upper()] = match.group(2)
            index += 1
        index += 1  # consume :END:
        return properties, lines[index:]
    return properties, lines


def _split_logbook(lines: list[str]) -> tuple[list[str], list[str]]:
    """Split a leading :LOGBOOK: drawer, where org notes state changes, off LINES."""
    if lines and _LOGBOOK_START.match(lines[0]):
        for end, line in enumerate(lines):
            if _PROPERTY_DRAWER_END.match(line):
                return lines[: end + 1], lines[end + 1 :]
    return [], lines


def parse_note(path: Path, day: date | None = None) -> DailyNote:
    """Parse one daily note into its entries."""
    if day is None:
        match = DAILY_RE.match(path.name)
        if not match:
            raise DailiesError(f"{path.name}: not a daily note file name")
        day = date(int(match[1]), int(match[2]), int(match[3]))
    return _parse_file(path, day)


def _parse_file(path: Path, day: date | None) -> DailyNote:
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()

    properties, lines = _strip_drawer(lines)
    note = DailyNote(day=day, path=path, node_id=properties.get("ID"))

    preamble: list[str] = []
    first_heading = len(lines)
    for position, line in enumerate(lines):
        if _HEADING_RE.match(line):
            first_heading = position
            break
        keyword = _KEYWORD_RE.match(line)
        if keyword:
            if keyword.group(1).lower() == "title":
                note.title = keyword.group(2)
            continue
        preamble.append(line)

    counter = 0
    if "".join(preamble).strip():
        body = "\n".join(preamble).strip("\n")
        note.entries.append(
            Entry(
                day=day,
                path=path,
                index=counter,
                heading=note.title or path.stem,
                body=body,
                timestamp=_parse_timestamp(body),
                node_id=note.node_id,
                level=0,
            )
        )
        counter += 1

    current: list[str] | None = None
    heading_text = ""
    level = 1
    for line in lines[first_heading:]:
        match = _HEADING_RE.match(line)
        if match and len(match.group(1)) == 1:
            if current is not None:
                note.entries.append(
                    _make_entry(note, counter, heading_text, current, level)
                )
                counter += 1
            heading_text = match.group(2)
            level = 1
            current = []
        elif current is not None:
            current.append(line)
    if current is not None:
        note.entries.append(_make_entry(note, counter, heading_text, current, level))

    return note


def _promote_timestamp_line(lines: list[str]) -> tuple[datetime | None, list[str]]:
    """Lift a leading timestamp-only line out of LINES.

    The stock dailies template writes the capture time on its own line, so
    that line is metadata rather than prose.  A timestamp appearing amongst
    other text is left where the writer put it.
    """
    index = 0
    while index < len(lines) and not lines[index].strip():
        index += 1
    if index < len(lines) and _TIMESTAMP_LINE_RE.match(lines[index]):
        stamp = _parse_timestamp(lines[index])
        if stamp is not None:
            return stamp, lines[index + 1 :]
    return None, lines


def _make_entry(
    note: DailyNote, index: int, heading: str, body_lines: list[str], level: int
) -> Entry:
    todo, title, tags = _split_heading(heading)
    # A planning line comes ahead of the drawer, and stays in the body.
    count = 1 if body_lines and _PLANNING_RE.match(body_lines[0]) else 0
    planning, body_lines = body_lines[:count], body_lines[count:]
    drawer, remaining = _strip_drawer(body_lines)
    logbook, remaining = _split_logbook(remaining)
    timestamp, remaining = _promote_timestamp_line(remaining)
    if timestamp is None:
        # Not from the planning line or logbook: when it is due, or was done,
        # is not when it was written.
        timestamp = _parse_timestamp("\n".join(remaining))
    body = "\n".join(planning + logbook + remaining).strip("\n")
    return Entry(
        day=note.day,
        path=note.path,
        index=index,
        heading=title,
        body=body,
        timestamp=timestamp,
        node_id=drawer.get("ID") or note.node_id,
        todo=todo,
        tags=tags,
        level=level,
        user=drawer.get("USER"),
        host=drawer.get("HOST"),
        directory=drawer.get("DIRECTORY"),
    )


@dataclass(frozen=True)
class Selection:
    """Which entries are wanted: written when, by whom and where, in what state."""

    since: datetime | None = None
    until: datetime | None = None
    origin: Origin = Origin()
    state: Matcher | None = None

    def matches(self, entry: Entry) -> bool:
        """Whether ENTRY is wanted; an undated one is not if a time is asked for."""
        if self.since is not None and entry.when < self.since:
            return False
        if self.until is not None and (not entry.dated or entry.when > self.until):
            return False
        if self.state is not None and not self.state(entry.todo):
            return False
        return self.origin.matches(entry)

    def may_hold(self, day: date) -> bool:
        """Whether a daily note for DAY is worth reading."""
        if self.since is not None and day < self.since.date():
            return False
        return self.until is None or day <= self.until.date()


def _newest_first(entries: Iterable[Entry]) -> list[Entry]:
    return sorted(entries, key=lambda e: (e.when, e.index), reverse=True)


def iter_entries(
    directory: Path, selection: Selection = Selection()
) -> Iterator[Entry]:
    """Yield the entries of SELECTION from the daily notes, newest first."""
    for day, path in reversed(daily_files(directory)):
        # Filter whole files by day before reading them.
        if selection.may_hold(day):
            entries = _newest_first(parse_note(path, day).entries)
            yield from filter(selection.matches, entries)


def iter_file_entries(
    path: Path, selection: Selection = Selection()
) -> Iterator[Entry]:
    """Yield the entries of SELECTION from one file, newest first.

    The file is one that entries are captured into and not a daily note, so
    what comes ahead of the first heading describes it and is no entry.
    """
    entries = (entry for entry in _parse_file(path, None).entries if entry.level)
    yield from filter(selection.matches, _newest_first(entries))


def take(
    entries: Iterable[Entry], limit: int | None = None, reverse: bool = False
) -> list[Entry]:
    """The LIMIT first of ENTRIES, which come newest first; REVERSE flips them."""
    taken = list(islice(entries, limit))
    if reverse:
        taken.reverse()
    return taken


def collect(
    directory: Path,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: int | None = None,
    reverse: bool = False,
    origin: Origin | None = None,
) -> list[Entry]:
    """Gather daily entries, honouring bounds, origin and a count limit."""
    selection = Selection(since=since, until=until, origin=origin or Origin())
    return take(iter_entries(directory, selection), limit, reverse)


def daily_path(directory: Path, day: date) -> Path:
    """The daily note file for ``day``, whether or not it exists."""
    return directory / f"{day:%Y-%m-%d}.org"


def resolve_directory(roam: Path, dailies: str) -> Path:
    """Combine org-roam-directory with org-roam-dailies-directory."""
    return (roam / dailies).resolve()


def summary(entries: Sequence[Entry]) -> dict[str, int]:
    """Counts used by the log footer."""
    return {
        "entries": len(entries),
        "days": len({entry.day for entry in entries}),
    }
