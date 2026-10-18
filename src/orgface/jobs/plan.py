# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""The graph of things to run, built from the ``[run]`` table.

A *node* is one half of one source, named as its config table is:
``slurp.github``, ``orger.github``.  The table says which nodes there are
and which must finish before which::

    [run]
    sources = ["github", "mail"]      # slurp.X -> convert.X -> orger.X, for each part there is

    [run.node."slurp.github"]         # more about one node
    args = ["recent"]                 # what to put after `slurp github`
    timeout = "20m"

    [run.node."orger.mail"]
    needs = ["slurp.github"]          # any other edge

Everything here is plain data.  Whether a node's source is installed is
not asked: a node that cannot run fails, and says why, when it runs.
"""

from __future__ import annotations

import graphlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from ..config import ConfigError, parse_duration

#: The kinds of source, in the order a source's halves must run.
KINDS: tuple[Literal["slurp", "convert", "orger"], ...] = ("slurp", "convert", "orger")

_NODE_KEYS = ("args", "timeout", "needs")


@dataclass(frozen=True)
class Node:
    """One command to run, after the nodes it needs have succeeded."""

    id: str
    #: The orgface arguments: ``("slurp", "github", "recent")``.
    command: tuple[str, ...]
    #: Seconds it may take, or None for no limit.
    timeout: int | None
    needs: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Graph:
    """Nodes by id.  Every node a node needs is itself in the graph."""

    nodes: Mapping[str, Node]

    def order(self) -> list[str]:
        """The ids so that each follows everything it needs."""
        return list(self._sorter().static_order())

    def _sorter(self) -> graphlib.TopologicalSorter:
        return graphlib.TopologicalSorter(
            {name: sorted(node.needs) for name, node in sorted(self.nodes.items())}
        )

    def validate(self) -> None:
        """Raise :class:`ConfigError` if the nodes need each other in a circle."""
        try:
            self._sorter().prepare()
        except graphlib.CycleError as exc:
            cycle = " -> ".join(exc.args[1])
            raise ConfigError(f"[run]: nodes need each other in a circle: {cycle}") from exc

    def select(self, selectors: Iterable[str]) -> Graph:
        """The named nodes and everything they need, transitively.

        A selector is a node id, or a source name such as ``github`` for
        every node of that source.
        """
        chosen: set[str] = set()
        for selector in selectors:
            found = [
                name for name in self.nodes
                if name == selector or name.split(".", 1)[1] == selector
            ]
            if not found:
                raise ConfigError(
                    f"no node {selector!r}; the nodes are {', '.join(sorted(self.nodes)) or 'none'}"
                )
            chosen.update(found)
        wanted: set[str] = set()
        todo = list(chosen)
        while todo:
            name = todo.pop()
            if name not in wanted:
                wanted.add(name)
                todo.extend(self.nodes[name].needs)
        return Graph({name: self.nodes[name] for name in sorted(wanted)})


def _strings(value: Any, where: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"{where} must be a list of strings")
    return value


def _node_id(name: str, available: set[str], where: str) -> str:
    if name not in available:
        raise ConfigError(
            f"{where}: no source for node {name!r}; "
            f"nodes are named like {' or '.join(f'{kind}.NAME' for kind in KINDS)}"
        )
    return name


def build(table: Mapping[str, Any], available: set[str], timeout: int | None) -> Graph:
    """The graph described by the ``[run]`` table.

    ``available`` is the id of every node there could be, one for each
    half of each registered source.  ``timeout`` is for the nodes that do
    not set their own.
    """
    unknown = set(table) - {"sources", "node"}
    if unknown:
        raise ConfigError(f"[run]: unknown key {sorted(unknown)[0]!r}")

    nodes_table = table.get("node", {})
    if not isinstance(nodes_table, dict):
        raise ConfigError("[run.node] must be a table")

    needs: dict[str, set[str]] = {}
    for source in _strings(table.get("sources", []), "[run] sources"):
        halves = [f"{kind}.{source}" for kind in KINDS if f"{kind}.{source}" in available]
        if not halves:
            raise ConfigError(f"[run] sources: no source called {source!r}")
        for name in halves:
            needs.setdefault(name, set())
        for before, after in zip(halves, halves[1:], strict=False):
            needs[after].add(before)

    args: dict[str, list[str]] = {}
    limits: dict[str, int | None] = {}
    for name, node in nodes_table.items():
        where = f"[run.node.{name!r}]"
        _node_id(name, available, where)
        if not isinstance(node, dict):
            raise ConfigError(f"{where} must be a table")
        for key in set(node) - set(_NODE_KEYS):
            raise ConfigError(f"{where}: unknown key {key!r}; known keys: {', '.join(_NODE_KEYS)}")
        needs.setdefault(name, set())
        if "args" in node:
            args[name] = _strings(node["args"], f"{where} args")
        if "timeout" in node:
            limits[name] = parse_duration(node["timeout"])
        for other in _strings(node.get("needs", []), f"{where} needs"):
            needs[name].add(_node_id(other, available, f"{where} needs"))
            needs.setdefault(other, set())

    graph = Graph(
        {
            name: Node(
                id=name,
                command=(*name.split(".", 1), *args.get(name, [])),
                timeout=limits[name] if name in limits else timeout,
                needs=frozenset(before),
            )
            for name, before in sorted(needs.items())
        }
    )
    graph.validate()
    return graph
