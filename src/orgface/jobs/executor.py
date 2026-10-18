# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Run a graph of nodes, in parallel, each in a process of its own.

A node either succeeds or it does not, and nothing in between is used: a
node starts only when every node it needs has succeeded.  When one fails,
or runs out of time, everything downstream of it is skipped and the rest
carries on.

Each node is a subprocess in a session of its own, so that running out of
time can stop the whole tree it started, not only its first process.
That is the point of doing this here and not in a shell script: a hung
exporter's children would otherwise outlive ``timeout``.
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Literal

from ..logs import NODE_ENV
from .plan import Graph, Node

log = logging.getLogger(__name__)

Status = Literal["ok", "failed", "timeout", "skipped"]

#: Seconds between asking a node to stop and making it.
GRACE = 5.0

#: Seconds between looks at what is running.
TICK = 0.05


@dataclass(frozen=True)
class Outcome:
    """What became of one node."""

    status: Status
    returncode: int | None = None
    seconds: float = 0.0
    #: Why it was skipped, killed, or could not start; empty when it just ran.
    reason: str = ""
    #: What it wrote, when it ran.
    log: Path | None = None

    @property
    def ok(self) -> bool:
        return self.status == "ok"


def _signal_group(proc: subprocess.Popen, signum: int) -> None:
    try:
        os.killpg(proc.pid, signum)
    except (ProcessLookupError, PermissionError):
        pass  # nothing left to signal


class _Running:
    """A node's process, and what has been done to stop it."""

    def __init__(self, node: Node, argv: list[str], logfile: Path, grace: float) -> None:
        self.node = node
        self.logfile = logfile
        self.grace = grace
        self.started = time.monotonic()
        self.limit = None if node.timeout is None else self.started + node.timeout
        self.stopping: str | None = None  # why, once asked to stop
        self.asked = 0.0
        self._out: IO[bytes] = logfile.open("wb")
        try:
            self.proc = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=self._out,
                stderr=subprocess.STDOUT,
                # So that what the node logs to a shared sink says it was the node.
                env={**os.environ, NODE_ENV: node.id},
                start_new_session=True,
            )
        except BaseException:
            self._out.close()
            raise

    def stop(self, reason: str) -> None:
        """Ask the node's whole tree to end; :meth:`check` makes it."""
        if self.stopping is None:
            self.stopping = reason
            self.asked = time.monotonic()
            _signal_group(self.proc, signal.SIGTERM)

    def check(self, now: float) -> Outcome | None:
        """The outcome if the node is over, else None."""
        code = self.proc.poll()
        if self.stopping is None:
            if code is None:
                if self.limit is not None and now >= self.limit:
                    self.stop(f"took longer than {self.node.timeout}s")
                return None
            return self._finish(code, "ok" if code == 0 else "failed", "")
        if code is None and now - self.asked < self.grace:
            return None
        # Whatever the first process did, the rest of its tree goes now.
        _signal_group(self.proc, signal.SIGKILL)
        code = self.proc.wait()
        return self._finish(code, "timeout", self.stopping)

    def abandon(self) -> None:
        """Stop the node for good, waiting for it, as the run is ending."""
        self.stop("run interrupted")
        deadline = self.asked + self.grace
        while self.proc.poll() is None and time.monotonic() < deadline:
            time.sleep(TICK)
        _signal_group(self.proc, signal.SIGKILL)
        self.proc.wait()
        self._out.close()

    def _finish(self, code: int, status: Status, reason: str) -> Outcome:
        self._out.close()
        return Outcome(status, code, time.monotonic() - self.started, reason, self.logfile)


def _sigterm_as_interrupt():
    """Make SIGTERM end the run as Ctrl-C does, so the nodes are cleaned up."""
    if threading.current_thread() is not threading.main_thread():
        return None

    def handler(signum, frame):
        raise KeyboardInterrupt

    return signal.signal(signal.SIGTERM, handler)


def execute(
    graph: Graph,
    argv_prefix: Sequence[str],
    log_dir: Path,
    *,
    parallel: int,
    deadline: float | None = None,
    grace: float = GRACE,
    tick: float = TICK,
) -> dict[str, Outcome]:
    """Run every node of ``graph``; return what became of each.

    A node's argv is ``argv_prefix`` followed by its command.  What it
    prints goes to ``log_dir/ID.log``.  ``parallel`` bounds the nodes in
    flight at once.  After ``deadline`` seconds everything running is
    stopped and nothing more is started.
    """
    log_dir.mkdir(parents=True, exist_ok=True)
    outcomes: dict[str, Outcome] = {}
    pending = set(graph.nodes)
    running: dict[str, _Running] = {}
    order = graph.order()
    end = None if deadline is None else time.monotonic() + deadline

    previous = _sigterm_as_interrupt()
    try:
        while pending or running:
            now = time.monotonic()
            if end is not None and now >= end and (pending or running):
                _end_of_time(pending, running, outcomes)
            else:
                _start_ready(graph, order, argv_prefix, log_dir, parallel, grace, pending, running, outcomes)
            for name, node in list(running.items()):
                outcome = node.check(time.monotonic())
                if outcome is not None:
                    del running[name]
                    outcomes[name] = outcome
                    _report(name, outcome)
            if pending or running:
                time.sleep(tick)
    finally:
        for node in running.values():
            node.abandon()
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)
    return outcomes


def _report(name: str, outcome: Outcome) -> None:
    log.debug("%s: %s in %.1fs %s", name, outcome.status, outcome.seconds, outcome.reason)


def _end_of_time(pending, running, outcomes) -> None:
    for node in running.values():
        node.stop("the run's deadline passed")
    for name in sorted(pending):
        outcomes[name] = Outcome("skipped", reason="the run's deadline passed")
    pending.clear()


def _start_ready(graph, order, argv_prefix, log_dir, parallel, grace, pending, running, outcomes) -> None:
    for name in order:
        if name not in pending:
            continue
        node = graph.nodes[name]
        failed = sorted(n for n in node.needs if n in outcomes and not outcomes[n].ok)
        if failed:
            pending.discard(name)
            outcomes[name] = Outcome("skipped", reason=f"needs {', '.join(failed)}, which did not succeed")
            _report(name, outcomes[name])
        elif all(n in outcomes for n in node.needs) and len(running) < parallel:
            pending.discard(name)
            argv = [*argv_prefix, *node.command]
            log.debug("%s: starting %s", name, " ".join(argv))
            try:
                running[name] = _Running(node, argv, log_dir / f"{name}.log", grace)
            except OSError as exc:
                outcomes[name] = Outcome("failed", reason=f"cannot start: {exc}")
                _report(name, outcomes[name])
