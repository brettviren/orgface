# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Put the plan, the lock, the executor and the record together."""

from __future__ import annotations

import logging
import sys
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

from .. import logs, xdgpaths
from ..config import Config
from ..sources import registry
from . import executor, lock, plan, report
from .executor import Outcome

log = logging.getLogger(__name__)


def run_dir() -> Path:
    """Where the lock, the record and the nodes' output are kept."""
    return xdgpaths.state_dir() / "run"


def lock_file() -> Path:
    return run_dir() / "lock"


def record_file() -> Path:
    return run_dir() / "last-run.json"


def log_dir() -> Path:
    return run_dir() / "logs"


def graph(config: Config, selectors: Iterable[str] = ()) -> plan.Graph:
    """The graph the config describes; just the nodes ``selectors`` need if any."""
    available = {
        f"{kind}.{name}" for kind in plan.KINDS for name in registry(kind)
    }
    whole = plan.build(config.run_table, available, config.run_timeout)
    selectors = tuple(selectors)
    return whole.select(selectors) if selectors else whole


def orgface_argv(
    config_path: Path | None, log_sink: str = "stderr", log_level: str = "info"
) -> list[str]:
    """How to run orgface again, as this one was run.

    The log options go along so a node logs where and as much as this run
    does.  The nodes share a file sink; see :mod:`orgface.logs`.
    """
    argv = [sys.executable, "-m", "orgface", "-L", log_level]
    if log_sink in logs.STREAMS:
        argv += ["-l", log_sink]
    else:
        argv += ["-l", str(Path(log_sink).expanduser().resolve())]
    if config_path is not None:
        argv += ["-c", str(config_path.resolve())]
    return argv


def run(
    config: Config,
    chosen: plan.Graph,
    config_path: Path | None = None,
    log_sink: str = "stderr",
    log_level: str = "info",
) -> dict[str, Outcome]:
    """Run ``chosen`` while holding the lock; raise :class:`.lock.LockHeld` if it is taken."""
    started = datetime.now().astimezone()
    with lock.exclusive(lock_file()):
        outcomes = executor.execute(
            chosen,
            orgface_argv(config_path, log_sink, log_level),
            log_dir(),
            parallel=config.run_parallel,
            deadline=config.run_deadline,
        )
        report.save(record_file(), started, outcomes)
    return outcomes
