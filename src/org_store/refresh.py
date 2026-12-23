# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Keeping an index in step with the org files it is an index of.

The files are what is true and the store is derived from them, so this
goes one way and has nothing to merge.  Machines that share the files each
keep an index of their own, and never have to share that.

It is run before a search, so finding that nothing changed has to cost
next to nothing.  Each file's size and time are compared with those it had
when last read; only where they differ is the file read, and only where
its bytes differ is it parsed.
"""

from __future__ import annotations

import hashlib
import logging
import os
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from .service import OrgStore
from .store import DocId, SourceFile, StoreError
from .sync import Change, Outcome, SyncReport

log = logging.getLogger(__name__)

SUFFIX = ".org"

#: A file changed this recently, in nanoseconds, may change again without
#: its time moving on, so its time is not taken as proof next time.
_SETTLED = 2_000_000_000

#: How many files to parse at once.
JOBS = min(4, os.cpu_count() or 1)


@dataclass
class RefreshReport(SyncReport):
    """What a refresh did, and which sources it could not look in."""

    missing: list[Path] = field(default_factory=list)


def refresh(
    store: OrgStore,
    sources: Sequence[Path],
    *,
    force: bool = False,
    announce: Callable[[int], None] | None = None,
) -> RefreshReport:
    """Make STORE's index match the org files under SOURCES.

    A source is a directory, searched all the way down but not into hidden
    directories, or a single file.  A document is named by its file's full
    path, as ``store add`` names one.

    Documents whose file is gone, or is no longer under any source, are
    dropped -- unless a source as a whole is missing: that is as likely a
    disk not mounted as a deletion, so what came from it is kept.  Only
    documents that came from a source are ever dropped.

    ``force`` reads every file again whether or not it changed, which is
    for after a change to how they are read.  ``announce`` is called with
    how many files are to be parsed, before the wait.

    A file that cannot be read is reported when it changes, and not tried
    again until it changes once more.
    """
    known = {} if force else store.source_files()
    tracked = set(store.source_files())
    report = RefreshReport()
    present: dict[DocId, os.stat_result] = {}
    for source in sources:
        found = _files(source)
        if found is None:
            report.missing.append(source)
        else:
            present.update(found)

    changed: dict[DocId, SourceFile] = {}
    for doc_id, stat in present.items():
        before = known.get(doc_id)
        if before is not None and _same(before, stat):
            report.changes.append(Change(doc_id, Outcome.UNCHANGED, before.error))
            continue
        try:
            now = _look(Path(doc_id), stat)
        except OSError as exc:
            report.changes.append(Change(doc_id, Outcome.FAILED, str(exc)))
            continue
        if before is not None and before.digest == now.digest:
            report.changes.append(
                _touched(store, doc_id, replace(now, error=before.error))
            )
            continue
        changed[doc_id] = now

    if changed and announce is not None:
        announce(len(changed))
    held = set(store.list())
    for doc_id, answer in _parsed(changed):
        report.changes.append(
            _take(store, doc_id, changed[doc_id], answer, doc_id in held)
        )

    for doc_id in sorted(tracked - set(present)):
        if any(_under(doc_id, source) for source in report.missing):
            continue
        report.changes.append(_drop(store, doc_id, doc_id in held))
    log.debug("refreshed from %d file(s), %d changed", len(present), len(changed))
    return report


# -- the files --------------------------------------------------------------


def _files(source: Path) -> dict[DocId, os.stat_result] | None:
    """Every org file under SOURCE; None when SOURCE itself is not there.

    Hidden names are passed over: what git and syncthing put by, and the
    locks Emacs makes, are not documents.
    """
    source = source.resolve()
    if source.is_file():
        return {str(source): source.stat()}
    if not source.is_dir():
        return None
    found: dict[DocId, os.stat_result] = {}
    for directory, names, files in os.walk(source):
        names[:] = sorted(name for name in names if not name.startswith("."))
        for name in sorted(files):
            if name.startswith(".") or not name.endswith(SUFFIX):
                continue
            path = os.path.join(directory, name)
            try:
                found[path] = os.stat(path)
            except OSError as exc:  # a dangling link, or just now deleted
                log.debug("%s: %s", path, exc)
    return found


def _under(doc_id: DocId, source: Path) -> bool:
    return Path(doc_id).is_relative_to(source.resolve())


def _same(before: SourceFile, stat: os.stat_result) -> bool:
    return (before.size, before.mtime_ns) == (stat.st_size, stat.st_mtime_ns)


def _look(path: Path, stat: os.stat_result) -> SourceFile:
    """What the file at PATH is now.

    A time too recent to be trusted is recorded as one no file has, so the
    next refresh reads the file again rather than believe it.
    """
    settled = time.time_ns() - stat.st_mtime_ns > _SETTLED
    return SourceFile(
        size=stat.st_size,
        mtime_ns=stat.st_mtime_ns if settled else -1,
        digest=hashlib.sha256(path.read_bytes()).hexdigest(),
    )


def _parsed(doc_ids: Iterable[DocId]):
    """``(doc_id, document or StoreError)`` for each file."""
    from .adapters.orgparser import parse_files

    for path, answer in parse_files([Path(doc_id) for doc_id in doc_ids], JOBS):
        yield str(path), answer


# -- the store --------------------------------------------------------------
#
# Each of these reports a failure rather than raising it: one document that
# cannot be stored must not leave the rest out of date.


def _touched(store: OrgStore, doc_id: DocId, now: SourceFile) -> Change:
    try:
        store.track(doc_id, now)
    except Exception as exc:  # noqa: BLE001
        return Change(doc_id, Outcome.FAILED, str(exc))
    return Change(doc_id, Outcome.UNCHANGED, now.error)


def _take(
    store: OrgStore, doc_id: DocId, now: SourceFile, answer, held: bool
) -> Change:
    """Index what a file now says, or note why it cannot be."""
    try:
        if isinstance(answer, StoreError):
            store.track(doc_id, replace(now, error=str(answer)))
            return Change(doc_id, Outcome.FAILED, str(answer))
        store.place(doc_id, answer)
        store.track(doc_id, now)
    except Exception as exc:  # noqa: BLE001
        return Change(doc_id, Outcome.FAILED, str(exc))
    return Change(doc_id, Outcome.UPDATED if held else Outcome.CREATED)


def _drop(store: OrgStore, doc_id: DocId, held: bool) -> Change:
    try:
        store.untrack(doc_id)
        if held:
            store.delete(doc_id)
    except Exception as exc:  # noqa: BLE001
        return Change(doc_id, Outcome.FAILED, str(exc))
    return Change(doc_id, Outcome.DELETED)
