# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""What a run did, as text and as the record kept of the last one."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from .executor import Outcome
from .plan import Graph

#: Lines of a failed node's output shown with the summary.
TAIL = 15


def format_plan(graph: Graph) -> str:
    """The nodes in the order they could run, with what each waits for."""
    if not graph.nodes:
        return "no nodes\n"
    width = max(len(name) for name in graph.nodes)
    lines = []
    for name in graph.order():
        node = graph.nodes[name]
        limit = "no limit" if node.timeout is None else f"{node.timeout}s"
        needs = f"  needs {', '.join(sorted(node.needs))}" if node.needs else ""
        lines.append(f"{name:<{width}}  {limit:>8}  orgface {' '.join(node.command)}{needs}")
    return "\n".join(lines) + "\n"


def succeeded(outcomes: Mapping[str, Outcome]) -> bool:
    return all(outcome.ok for outcome in outcomes.values())


def format_outcomes(outcomes: Mapping[str, Outcome], tails: bool = True) -> str:
    """One line per node, then the end of the output of each that did not succeed."""
    if not outcomes:
        return "no nodes\n"
    width = max(len(name) for name in outcomes)
    lines = []
    for name, outcome in sorted(outcomes.items()):
        detail = outcome.reason
        if outcome.status == "failed" and outcome.returncode:
            detail = detail or f"exit status {outcome.returncode}"
        took = f"{outcome.seconds:6.1f}s" if outcome.log else "       "
        lines.append(f"{name:<{width}}  {outcome.status:<7}  {took}  {detail}".rstrip())
    for name, outcome in sorted(outcomes.items()):
        if tails and not outcome.ok and outcome.log is not None:
            lines += ["", f"--- {name}: {outcome.log}"] + _tail(outcome.log)
    return "\n".join(lines) + "\n"


def _tail(path: Path) -> list[str]:
    try:
        return path.read_text(errors="replace").splitlines()[-TAIL:]
    except OSError:
        return []


# -- the record of the last run ---------------------------------------------


def save(path: Path, started: datetime, outcomes: Mapping[str, Outcome]) -> None:
    """Keep ``outcomes`` as the last run, replacing it whole or not at all."""
    record = {
        "started": started.isoformat(timespec="seconds"),
        "nodes": {
            name: {
                "status": outcome.status,
                "returncode": outcome.returncode,
                "seconds": round(outcome.seconds, 2),
                "reason": outcome.reason,
                "log": str(outcome.log) if outcome.log else None,
            }
            for name, outcome in sorted(outcomes.items())
        },
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    scratch = path.with_name(path.name + ".tmp")
    scratch.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    os.replace(scratch, path)


def load(path: Path) -> tuple[datetime, dict[str, Outcome]] | None:
    """The last run, or None if there was none or it cannot be read."""
    try:
        record: Any = json.loads(path.read_text(encoding="utf-8"))
        started = datetime.fromisoformat(record["started"])
        outcomes = {
            name: Outcome(
                node["status"],
                node["returncode"],
                node["seconds"],
                node["reason"],
                Path(node["log"]) if node["log"] else None,
            )
            for name, node in record["nodes"].items()
        }
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return started, outcomes
