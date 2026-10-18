# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""``orgface run``, with the bundled github source as the real thing to run.

With no token configured, ``slurp github recent`` fails at once and
without touching the network, which makes a real failing node.
"""

from __future__ import annotations

import json
import re

import pytest

from orgface.cli import main
from orgface.jobs import lock
from orgface.jobs import runner as jobs

CONFIG = """
[run]
sources = ["github"]
timeout = "1m"

[run.node."slurp.github"]
args = ["recent"]
"""


@pytest.fixture
def config(tmp_path) -> str:
    path = tmp_path / "config.toml"
    path.write_text(CONFIG, encoding="utf-8")
    return str(path)


def invoke(runner_, config, *args):
    return runner_.invoke(main, ["-c", config, "run", *args])


def test_with_nothing_to_do_it_shows_help(runner, config):
    result = invoke(runner, config)
    assert "Usage:" in result.output


def test_dry_run_shows_the_order_and_commands(runner, config):
    result = invoke(runner, config, "--all", "-n")
    assert result.exit_code == 0
    lines = result.output.splitlines()
    assert lines[0].startswith("slurp.github") and "orgface slurp github recent" in lines[0]
    assert lines[1].startswith("orger.github") and "needs slurp.github" in lines[1]
    assert "60s" in lines[0]


def test_selecting_a_node_shows_what_it_needs(runner, config):
    result = invoke(runner, config, "-n", "orger.github")
    assert [line.split()[0] for line in result.output.splitlines()] == ["slurp.github", "orger.github"]


def test_options_override_the_config_file(runner, config):
    result = invoke(runner, config, "--all", "-n", "--timeout", "5m")
    assert "300s" in result.output
    result = invoke(runner, config, "--all", "-n", "--timeout", "never")
    assert "no limit" in result.output


def test_no_nodes_selected_is_a_usage_error(runner, config):
    result = invoke(runner, config, "-n")
    assert result.exit_code == 2
    assert "--all" in result.output


@pytest.mark.parametrize(
    "extra, message",
    [
        ('sources = ["nope"]', "no source called 'nope'"),
        ('[run.node."slurp.github"]\nneeds = ["orger.github"]\n[run.node."orger.github"]\nneeds = ["slurp.github"]', "in a circle"),
    ],
)
def test_a_mistake_in_the_config_is_an_error(runner, tmp_path, extra, message):
    path = tmp_path / "bad.toml"
    path.write_text(f"[run]\n{extra}\n" if extra.startswith("sources") else extra, encoding="utf-8")
    result = invoke(runner, str(path), "--all", "-n")
    assert result.exit_code == 1
    assert message in result.output


def test_no_nodes_in_the_config_is_an_error_not_a_quiet_success(runner, tmp_path):
    path = tmp_path / "empty.toml"
    path.write_text("", encoding="utf-8")
    result = invoke(runner, str(path), "--all")
    assert result.exit_code == 1
    assert "no nodes" in result.output


def test_a_failed_node_skips_what_needs_it_and_is_reported_and_recorded(runner, config):
    result = invoke(runner, config, "--all")
    assert result.exit_code == 1
    assert "slurp.github  failed" in result.output
    assert "orger.github  skipped" in result.output
    assert "no GitHub token" in result.output  # the end of the node's own output

    record = json.loads(jobs.record_file().read_text())
    assert record["nodes"]["slurp.github"]["status"] == "failed"
    assert record["nodes"]["orger.github"]["status"] == "skipped"

    status = invoke(runner, config, "--status")
    assert status.exit_code == 0
    assert "slurp.github  failed" in status.output


def test_status_before_any_run(runner, config):
    result = invoke(runner, config, "--status")
    assert result.output.strip() == "no run recorded"


def test_a_second_run_while_one_goes_exits_75_and_runs_nothing(runner, config):
    with lock.exclusive(jobs.lock_file()):
        result = invoke(runner, config, "--all")
    assert result.exit_code == 75
    assert not jobs.record_file().exists()
    assert not jobs.log_dir().exists()


def test_the_nodes_log_to_the_shared_sink_and_say_which_they_are(runner, config, tmp_path):
    sink = tmp_path / "run.log"
    result = runner.invoke(main, ["-L", "debug", "-l", str(sink), "-c", config, "run", "--all"])
    assert result.exit_code == 1

    lines = sink.read_text().splitlines()
    # The node's own process logged its configuration being read.
    own = [line for line in lines if "(slurp.github)" in line]
    assert any("orgface.cli (slurp.github): configuration from" in line for line in own)
    # The run itself is there too, named for no node.
    assert any("orgface.jobs.executor: slurp.github: starting" in line for line in lines)
    # Every line starts with the time and the level.
    assert all(re.match(r"\d\d:\d\d:\d\d\.\d{3} [A-Z]+ ", line) for line in lines)


def test_nodes_log_at_the_level_the_run_was_given(runner, config, tmp_path):
    sink = tmp_path / "run.log"
    runner.invoke(main, ["-L", "warning", "-l", str(sink), "-c", config, "run", "--all"])
    assert not sink.exists() or "(slurp.github)" not in sink.read_text()
