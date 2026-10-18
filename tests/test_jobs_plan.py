# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""The graph built from the ``[run]`` table."""

from __future__ import annotations

import pytest

from orgface.config import ConfigError
from orgface.jobs.plan import build

AVAILABLE = {"slurp.github", "orger.github", "slurp.mail", "orger.mail", "orger.shell"}


def needs(graph) -> dict[str, set[str]]:
    return {name: set(node.needs) for name, node in graph.nodes.items()}


def test_a_source_makes_its_slurp_precede_its_orger():
    graph = build({"sources": ["github", "mail"]}, AVAILABLE, 60)
    assert needs(graph) == {
        "slurp.github": set(),
        "orger.github": {"slurp.github"},
        "slurp.mail": set(),
        "orger.mail": {"slurp.mail"},
    }


def test_a_source_that_converts_runs_slurp_then_convert_then_orger():
    available = {*AVAILABLE, "slurp.indico", "convert.indico", "orger.indico", "convert.pdfs", "orger.pdfs"}
    graph = build({"sources": ["indico", "pdfs"]}, available, 60)
    assert needs(graph) == {
        "slurp.indico": set(),
        "convert.indico": {"slurp.indico"},
        "orger.indico": {"convert.indico"},
        "convert.pdfs": set(),  # without a slurp, the convert comes first
        "orger.pdfs": {"convert.pdfs"},
    }
    assert graph.order().index("convert.indico") < graph.order().index("orger.indico")


def test_a_source_with_one_half_is_just_that_half():
    graph = build({"sources": ["shell"]}, AVAILABLE, 60)
    assert needs(graph) == {"orger.shell": set()}


def test_other_edges_join_any_nodes():
    table = {
        "sources": ["github"],
        "node": {"orger.shell": {"needs": ["slurp.github", "slurp.mail"]}},
    }
    graph = build(table, AVAILABLE, 60)
    assert needs(graph)["orger.shell"] == {"slurp.github", "slurp.mail"}
    # A node only mentioned as needed is in the graph too.
    assert "slurp.mail" in graph.nodes


def test_a_node_has_its_command_arguments_and_its_own_timeout():
    table = {
        "sources": ["github"],
        "node": {"slurp.github": {"args": ["recent"], "timeout": "2m"}},
    }
    graph = build(table, AVAILABLE, 60)
    assert graph.nodes["slurp.github"].command == ("slurp", "github", "recent")
    assert graph.nodes["slurp.github"].timeout == 120
    assert graph.nodes["orger.github"].command == ("orger", "github")
    assert graph.nodes["orger.github"].timeout == 60


def test_the_timeout_can_be_none_for_one_node():
    table = {"sources": ["github"], "node": {"orger.github": {"timeout": "never"}}}
    assert build(table, AVAILABLE, 60).nodes["orger.github"].timeout is None


def test_order_puts_each_node_after_what_it_needs():
    graph = build({"sources": ["github", "mail"]}, AVAILABLE, None)
    order = graph.order()
    assert order.index("slurp.github") < order.index("orger.github")
    assert order.index("slurp.mail") < order.index("orger.mail")


def test_select_brings_what_the_node_needs_and_no_more():
    graph = build({"sources": ["github", "mail"]}, AVAILABLE, None)
    assert set(graph.select(["orger.github"]).nodes) == {"slurp.github", "orger.github"}
    assert set(graph.select(["slurp.github"]).nodes) == {"slurp.github"}


def test_a_bare_source_name_selects_both_halves():
    graph = build({"sources": ["github", "mail"]}, AVAILABLE, None)
    assert set(graph.select(["mail"]).nodes) == {"slurp.mail", "orger.mail"}


def test_select_names_the_choices_when_nothing_matches():
    graph = build({"sources": ["github"]}, AVAILABLE, None)
    with pytest.raises(ConfigError, match="no node 'nope'.*orger.github"):
        graph.select(["nope"])


@pytest.mark.parametrize(
    "table, message",
    [
        ({"sources": ["nope"]}, "no source called 'nope'"),
        ({"sources": "github"}, "sources must be a list"),
        ({"node": {"slurp.nope": {}}}, "no source for node 'slurp.nope'"),
        ({"node": {"slurp.github": {"needs": ["orger.nope"]}}}, "no source for node 'orger.nope'"),
        ({"node": {"slurp.github": {"colour": "red"}}}, "unknown key 'colour'"),
        ({"node": {"slurp.github": {"timeout": "soon"}}}, "invalid duration"),
        ({"node": {"slurp.github": "x"}}, "must be a table"),
        ({"nodes": {}}, "unknown key 'nodes'"),
        (
            {"node": {"slurp.github": {"needs": ["orger.github"]}, "orger.github": {"needs": ["slurp.github"]}}},
            "in a circle",
        ),
        ({"node": {"slurp.github": {"needs": ["slurp.github"]}}}, "in a circle"),
    ],
)
def test_a_mistake_in_the_table_is_reported(table, message):
    with pytest.raises(ConfigError, match=message):
        build(table, AVAILABLE, None)
