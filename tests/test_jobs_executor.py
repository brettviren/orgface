# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Running a graph: order, parallelism, failure, and killing what hangs.

The nodes are real processes.  ``jobs_node.py`` stands in for orgface and
does what the node's command says.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

from orgface.jobs.executor import execute
from orgface.jobs.plan import Graph, Node

NODE = str(Path(__file__).parent / "jobs_node.py")
PREFIX = [sys.executable, NODE]


def node(name, *command, needs=(), timeout=None) -> Node:
    return Node(name, command, timeout, frozenset(needs))


def graph(*nodes: Node) -> Graph:
    return Graph({n.id: n for n in nodes})


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def trace(path: Path) -> dict[str, float]:
    return {
        line.rsplit(" ", 1)[0]: float(line.rsplit(" ", 1)[1])
        for line in path.read_text().splitlines()
    }


@pytest.fixture
def traced(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "trace"
    monkeypatch.setenv("JOBS_TRACE", str(path))
    return path


def run(tmp_path, g, **kw):
    kw.setdefault("parallel", 4)
    kw.setdefault("grace", 0.3)
    return execute(g, PREFIX, tmp_path / "logs", **kw)


def test_a_node_starts_only_after_what_it_needs_has_ended(tmp_path, traced):
    g = graph(
        node("a", "nap", "0.3", "a"),
        node("b", "ok", "b", needs=["a"]),
    )
    out = run(tmp_path, g)
    assert out["a"].ok and out["b"].ok
    t = trace(traced)
    assert t["end a"] <= t["start b"]


def test_independent_nodes_run_at_the_same_time(tmp_path, traced):
    g = graph(*(node(n, "nap", "0.5", n) for n in "abc"))
    run(tmp_path, g, parallel=3)
    t = trace(traced)
    assert max(t[f"start {n}"] for n in "abc") < min(t[f"end {n}"] for n in "abc")


def test_parallel_bounds_how_many_run_at_once(tmp_path, traced):
    g = graph(*(node(n, "nap", "0.3", n) for n in "abc"))
    run(tmp_path, g, parallel=1)
    t = trace(traced)
    spans = sorted((t[f"start {n}"], t[f"end {n}"]) for n in "abc")
    assert all(spans[i][1] <= spans[i + 1][0] for i in range(2))


def test_a_failure_skips_everything_downstream_and_only_that(tmp_path, traced):
    g = graph(
        node("bad", "fail"),
        node("child", "ok", "child", needs=["bad"]),
        node("grandchild", "ok", "grandchild", needs=["child"]),
        node("fine", "ok", "fine"),
        node("after-fine", "ok", "after-fine", needs=["fine"]),
    )
    out = run(tmp_path, g)
    assert out["bad"].status == "failed" and out["bad"].returncode == 3
    assert out["child"].status == "skipped" and "bad" in out["child"].reason
    assert out["grandchild"].status == "skipped" and "child" in out["grandchild"].reason
    assert out["fine"].ok and out["after-fine"].ok
    assert set(trace(traced)) == {"start fine", "end fine", "start after-fine", "end after-fine"}


def test_a_node_waits_for_all_it_needs_and_is_skipped_if_any_failed(tmp_path, traced):
    g = graph(
        node("good", "ok", "good"),
        node("bad", "fail"),
        node("both", "ok", "both", needs=["good", "bad"]),
    )
    out = run(tmp_path, g)
    assert out["both"].status == "skipped"
    assert "start both" not in trace(traced)


def test_what_a_node_prints_is_kept(tmp_path):
    out = run(tmp_path, graph(node("bad", "fail")))
    assert "it broke: details" in out["bad"].log.read_text()


def test_a_command_that_cannot_start_fails_without_stopping_the_rest(tmp_path, traced):
    g = graph(node("a", "ok", "a"), node("b", "ok", "b", needs=["a"]))
    out = execute(g, ["/no/such/program"], tmp_path / "logs", parallel=2)
    assert out["a"].status == "failed" and "cannot start" in out["a"].reason
    assert out["b"].status == "skipped"


def test_a_node_that_hangs_is_killed_with_its_children(tmp_path):
    pidfile = tmp_path / "pid"
    g = graph(
        node("hung", "hang", str(pidfile), timeout=1),
        node("after", "ok", "after", needs=["hung"]),
        node("other", "ok", "other"),
    )
    start = time.monotonic()
    out = run(tmp_path, g)
    assert time.monotonic() - start < 10
    assert out["hung"].status == "timeout" and "longer than 1s" in out["hung"].reason
    assert out["after"].status == "skipped"
    assert out["other"].ok
    child = int(pidfile.read_text())
    deadline = time.monotonic() + 3
    while alive(child) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not alive(child)


def test_a_node_that_ignores_the_polite_request_is_killed_anyway(tmp_path):
    pidfile = tmp_path / "pid"
    g = graph(node("stubborn", "stubborn", str(pidfile), timeout=1))
    start = time.monotonic()
    out = run(tmp_path, g, grace=0.3)
    assert time.monotonic() - start < 10
    assert out["stubborn"].status == "timeout"
    child = int(pidfile.read_text())
    deadline = time.monotonic() + 3
    while alive(child) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not alive(child)


def test_the_deadline_stops_what_is_running_and_starts_nothing_more(tmp_path, traced):
    pidfile = tmp_path / "pid"
    g = graph(
        node("hung", "hang", str(pidfile)),
        node("after", "ok", "after", needs=["hung"]),
    )
    start = time.monotonic()
    out = run(tmp_path, g, deadline=1)
    assert time.monotonic() - start < 10
    assert out["hung"].status == "timeout" and "deadline" in out["hung"].reason
    assert out["after"].status == "skipped"
    assert not alive(int(pidfile.read_text()))


def test_an_empty_graph_is_a_run_of_nothing(tmp_path):
    assert run(tmp_path, graph()) == {}
