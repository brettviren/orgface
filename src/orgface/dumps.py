# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Keeping what a slurp fetched: dated JSON files, written all at once.

A slurp keeps the service's own answer, one file a day, so a fix to the
code that reads it needs no new fetch and earlier days stay valid.  HPI,
which the org side reads through, takes the directory as a whole and reads
every file in it, so nothing but dumps may be put there.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import date
from pathlib import Path
from typing import Any

from . import xdgpaths


def data_directory(configured: Path | None, *names: str) -> Path:
    """The configured directory, else ``names`` under the XDG data directory."""
    return configured or xdgpaths.data_dir().joinpath(*names)


def write_dump(
    data: Any, directory: Path, prefix: str, today: date | None = None
) -> Path:
    """Keep ``data`` as the dump for ``today``, replacing one from earlier today.

    The file is named ``PREFIX-DATE.json``; see :func:`write_json`.
    """
    today = today or date.today()  # noqa: DTZ011 -- a file for each day where the user is
    return write_json(data, directory, f"{prefix}-{today.isoformat()}.json")


def write_json(data: Any, directory: Path, name: str) -> Path:
    """Keep ``data`` as the file ``name`` in ``directory``, replacing any such file.

    The file appears all at once, so a reader never meets a half-written
    one.  The temporary file is made beside the directory, not in it,
    because HPI reads every file in the directory.
    """
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / name
    handle, temporary = tempfile.mkstemp(prefix=f".{directory.name}.", dir=directory.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=1)
        # mkstemp makes a private file; a dump should be like any other.
        umask = os.umask(0)
        os.umask(umask)
        os.chmod(temporary, 0o666 & ~umask)
        os.replace(temporary, target)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return target
