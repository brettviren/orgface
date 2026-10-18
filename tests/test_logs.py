# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Choosing where log records go, and how many of them."""

from __future__ import annotations

import logging

import pytest

from orgface import logs
from orgface.cli import main


@pytest.fixture(autouse=True)
def restore_logging():
    """Leave the root logger as the test found it."""
    root = logging.getLogger()
    level = root.level
    yield
    if logs._installed is not None:
        root.removeHandler(logs._installed)
        logs._installed.close()
        logs._installed = None
    root.setLevel(level)


def test_a_file_sink_gets_records_at_the_level(tmp_path) -> None:
    path = tmp_path / "deep" / "orgface.log"
    logs.setup(str(path), "debug")
    logging.getLogger("orgface.test").debug("hello %s", "there")
    logs._installed.flush()
    assert "DEBUG   orgface.test: hello there" in path.read_text()


def test_records_below_the_level_are_dropped(tmp_path) -> None:
    path = tmp_path / "orgface.log"
    logs.setup(str(path), "warning")
    logging.getLogger("orgface.test").info("quiet")
    logging.getLogger("orgface.test").warning("loud")
    logs._installed.flush()
    text = path.read_text()
    assert "loud" in text and "quiet" not in text


def test_streams_are_named(capsys) -> None:
    logs.setup("stdout", "info")
    logging.getLogger("orgface.test").info("to stdout")
    logs.setup("stderr", "info")
    logging.getLogger("orgface.test").info("to stderr")
    captured = capsys.readouterr()
    assert "to stdout" in captured.out and "to stdout" not in captured.err
    assert "to stderr" in captured.err


def test_setting_up_again_replaces_only_its_own_handler(tmp_path) -> None:
    other = logging.NullHandler()
    logging.getLogger().addHandler(other)
    try:
        logs.setup(str(tmp_path / "a.log"), "info")
        first = logs._installed
        logs.setup(str(tmp_path / "b.log"), "info")
        handlers = logging.getLogger().handlers
        assert first not in handlers and logs._installed in handlers
        assert other in handlers
    finally:
        logging.getLogger().removeHandler(other)


def test_an_unknown_level_is_refused() -> None:
    with pytest.raises(logs.LogError, match="unknown log level"):
        logs.setup("stderr", "chatty")


def test_an_unwritable_sink_is_refused(tmp_path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("")
    with pytest.raises(logs.LogError, match="cannot log to"):
        logs.setup(str(blocker / "orgface.log"), "info")


def test_the_command_line_options(runner, tmp_path) -> None:
    path = tmp_path / "orgface.log"
    result = runner.invoke(
        main, ["-l", str(path), "-L", "DEBUG", "config", "paths"]
    )
    assert result.exit_code == 0, result.output
    logs._installed.flush()
    assert "orgface.cli: configuration from" in path.read_text()
    assert "DEBUG" not in result.output


def test_a_bad_level_on_the_command_line(runner) -> None:
    result = runner.invoke(main, ["-L", "chatty", "config", "paths"])
    assert result.exit_code != 0
    assert "chatty" in result.output


# -- several processes, one file ---------------------------------------------


def test_a_node_is_named_after_the_logger_without_moving_the_columns(tmp_path) -> None:
    path = tmp_path / "orgface.log"
    logs.setup(str(path), "debug", node="slurp.github")
    logging.getLogger("orgface.test").info("hello")
    plain = tmp_path / "plain.log"
    logs.setup(str(plain), "debug")
    logging.getLogger("orgface.test").info("hello")
    named, unnamed = path.read_text().rstrip(), plain.read_text().rstrip()
    assert named.endswith("INFO    orgface.test (slurp.github): hello")
    assert unnamed.endswith("INFO    orgface.test: hello")
    # Everything before the logger's name is laid out alike.
    assert named.index("INFO") == unnamed.index("INFO")
    # The time (HH:MM:SS.mmm, 12 characters) differs; the level column is the same.
    assert named.split("orgface.test")[0][12:] == unnamed.split("orgface.test")[0][12:]


def test_every_line_of_a_record_names_the_node(tmp_path) -> None:
    path = tmp_path / "orgface.log"
    logs.setup(str(path), "debug", node="orger.github")
    try:
        raise ValueError("boom")
    except ValueError:
        logging.getLogger("orgface.test").exception("it failed")
    lines = path.read_text().splitlines()
    assert len(lines) > 3  # the message, then the traceback
    assert all("orgface.test (orger.github): " in line for line in lines)
    assert lines[-1].endswith("ValueError: boom")


def test_without_a_node_a_traceback_is_left_as_it_always_was(tmp_path) -> None:
    path = tmp_path / "orgface.log"
    logs.setup(str(path), "debug")
    try:
        raise ValueError("boom")
    except ValueError:
        logging.getLogger("orgface.test").exception("it failed")
    lines = path.read_text().splitlines()
    assert "orgface.test: it failed" in lines[0]
    assert lines[-1] == "ValueError: boom"


WRITER = """
import logging, sys
from orgface import logs
sink, node, count, size = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
logs.setup(sink, "debug", node)
log = logging.getLogger("orgface.writer")
for i in range(count):
    log.info("%s %d %s", node, i, "x" * size)
"""


def test_processes_sharing_a_file_never_tear_a_line(tmp_path) -> None:
    import subprocess
    import sys

    path = tmp_path / "shared.log"
    count, size = 300, 20_000  # lines well over a stdio buffer
    nodes = [f"node{n}" for n in range(6)]
    procs = [
        subprocess.Popen([sys.executable, "-c", WRITER, str(path), node, str(count), str(size)])
        for node in nodes
    ]
    assert [p.wait(timeout=60) for p in procs] == [0] * len(nodes)

    lines = path.read_text().splitlines()
    assert len(lines) == count * len(nodes)
    seen: dict[str, list[int]] = {node: [] for node in nodes}
    for line in lines:
        head, _, tail = line.partition(": ")
        node = head.split("(")[1].rstrip(")")
        who, number, filler = tail.split(" ")
        assert who == node and filler == "x" * size
        seen[node].append(int(number))
    assert all(numbers == list(range(count)) for numbers in seen.values())
