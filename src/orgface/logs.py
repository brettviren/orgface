# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Where log records go, and how much of them.

Every module logs through ``logging.getLogger(__name__)``, so records
are named for where they came from (``orgface.*`` or ``org_store.*``).
This only decides the sink and the level, once, for the whole process.
Timestamps carry milliseconds, so the gap between two lines shows where
time went -- which is the point of most debug output here.

Several orgface processes may share one log file, as when ``orgface run``
starts a process for each node.  A file sink therefore writes each record
whole, with one ``write`` to a file opened for appending, which the
kernel does without mixing in another process's.  Lines of different
processes may interleave but none is torn.  A process that is told which
node it runs for says so on every line, after the logger's name.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

#: Level names accepted on the command line, quietest last.
LEVELS = ("debug", "info", "warning", "error", "critical")

#: Sink names that mean a standard stream rather than a file.
STREAMS = {"stderr": lambda: sys.stderr, "stdout": lambda: sys.stdout}

#: Names the node a process runs for; ``orgface run`` sets it for its nodes.
NODE_ENV = "ORGFACE_LOG_NODE"

FORMAT = "%(asctime)s.%(msecs)03d %(levelname)-7s %(origin)s: %(message)s"
DATE_FORMAT = "%H:%M:%S"

#: The handler :func:`setup` installed, replaced if it is called again.
_installed: logging.Handler | None = None


class LogError(Exception):
    """The log sink could not be opened, or the level is unknown."""


class Formatter(logging.Formatter):
    """:data:`FORMAT`, with the node named after the logger when there is one.

    Every line of a record that has several, as when it carries a
    traceback, gets the whole prefix, so a line says where it is from
    wherever it is cut out.  Without a node a record is formatted as
    :class:`logging.Formatter` does.
    """

    def __init__(self, node: str | None = None) -> None:
        super().__init__(FORMAT, DATE_FORMAT)
        self.node = node

    def format(self, record: logging.LogRecord) -> str:
        record.origin = record.name if not self.node else f"{record.name} ({self.node})"
        text = super().format(record)
        if not self.node or "\n" not in text:
            return text
        message, record.message = record.message, ""
        prefix = self.formatMessage(record)
        record.message = message
        first, *rest = text.split("\n")
        return "\n".join([first, *(prefix + line for line in rest)])


class AppendHandler(logging.Handler):
    """Append each record to a file with a single ``write``."""

    def __init__(self, path: Path) -> None:
        super().__init__()
        self.fd: int | None = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            data = memoryview((self.format(record) + "\n").encode("utf-8"))
            while data:
                data = data[os.write(self.fd, data) :]
        except Exception:  # noqa: BLE001 -- as logging's own handlers, never raise from logging
            self.handleError(record)

    def close(self) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        super().close()


def setup(sink: str = "stderr", level: str = "info", node: str | None = None) -> None:
    """Send log records at LEVEL and above to SINK.

    SINK is ``stderr``, ``stdout``, or otherwise a file path, appended to
    and created with its directory if need be.  NODE, if given, is named
    on every line; see :class:`Formatter`.  Calling this again
    replaces what the previous call installed and nothing else, so
    handlers someone else added to the root logger are left alone.
    """
    global _installed

    name = level.lower()
    if name not in LEVELS:
        raise LogError(f"unknown log level {level!r}; known: {', '.join(LEVELS)}")

    if sink in STREAMS:
        handler: logging.Handler = logging.StreamHandler(STREAMS[sink]())
    else:
        path = Path(sink).expanduser()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            handler = AppendHandler(path)
        except OSError as exc:
            raise LogError(f"cannot log to {path}: {exc.strerror or exc}") from exc
    handler.setFormatter(Formatter(node))

    root = logging.getLogger()
    if _installed is not None:
        root.removeHandler(_installed)
        _installed.close()
    root.addHandler(handler)
    root.setLevel(getattr(logging, name.upper()))
    _installed = handler
