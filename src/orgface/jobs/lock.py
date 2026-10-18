# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""One run at a time.

The lock is ``flock`` on a file, not the file's existence.  The kernel
drops it when the process ends however it ends, so a run that was killed
or crashed leaves nothing to clean up, and cron can never be locked out
by a stale lock.
"""

from __future__ import annotations

import fcntl
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


class LockHeld(Exception):
    """Another process holds the lock."""

    def __init__(self, path: Path, pid: int | None) -> None:
        self.path = path
        self.pid = pid
        who = f"process {pid}" if pid else "another process"
        super().__init__(f"{path} is locked by {who}")


@contextmanager
def exclusive(path: Path) -> Iterator[None]:
    """Hold the lock at ``path`` or raise :class:`LockHeld` at once."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # Not inherited by the nodes: Python opens files close-on-exec, so a
    # node that outlives the run cannot keep the lock.
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise LockHeld(path, _holder(fd)) from None
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n".encode())
        yield
    finally:
        os.close(fd)


def _holder(fd: int) -> int | None:
    """The process id the holder wrote, for the message only."""
    try:
        return int(os.pread(fd, 32, 0).strip())
    except ValueError:
        return None
