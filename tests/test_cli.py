# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Command line surface: parsing, help, and the paths that avoid Emacs.

Anything needing a live daemon lives in test_emacs_live.py.  Here the
daemon is kept out of reach by pointing roam.directory at a scratch tree,
which is the documented way to run ``log`` without Emacs.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from datetime import datetime

import pytest
from click.testing import CliRunner

from orgface.cli import main

NOTE = """\
:PROPERTIES:
:ID:       068075f1-de9f-4679-b5e5-ad0ab32d4805
:END:
#+title: 2026-07-30
* First thing
<2026-07-30 Thu 13:32>

Body of the first thing.
* Second thing
<2026-07-30 Thu 15:17>

Body of the second thing.
"""


@pytest.fixture
def runner():
    return CliRunner()


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    """A config that resolves the daily notes without consulting Emacs."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdgconfig"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdgcache"))
    monkeypatch.delenv("PAGER", raising=False)
    monkeypatch.delenv("NO_COLOR", raising=False)

    roam = tmp_path / "roam"
    (roam / "daily").mkdir(parents=True)
    (roam / "daily" / "2026-07-30.org").write_text(NOTE, encoding="utf-8")

    config = tmp_path / "config.toml"
    config.write_text(
        f'[roam]\ndirectory = "{roam}"\ndailies_directory = "daily"\n'
        "[log]\npager = \"cat\"\n",
        encoding="utf-8",
    )
    return config


def run(runner, config, *args):
    return runner.invoke(main, ["-c", str(config), *args])


class TestTopLevel:
    def test_no_arguments_shows_help(self, runner):
        """Help, but a nonzero status: nothing was actually asked for."""
        result = runner.invoke(main, [])
        assert result.exit_code != 0
        assert "Usage:" in result.output
        assert "commit" in result.output and "log" in result.output

    @pytest.mark.parametrize("flag", ["-h", "--help"])
    def test_help_flags(self, runner, flag):
        assert runner.invoke(main, [flag]).exit_code == 0

    def test_version(self, runner):
        result = runner.invoke(main, ["--version"])
        assert result.exit_code == 0
        assert "orgface" in result.output

    def test_missing_config_file_is_reported(self, runner, tmp_path):
        result = runner.invoke(main, ["-c", str(tmp_path / "nope.toml"), "log"])
        assert result.exit_code != 0

    def test_bad_config_is_reported(self, runner, tmp_path):
        bad = tmp_path / "bad.toml"
        bad.write_text('[daemon]\nlifetime = "banana"\n', encoding="utf-8")
        result = runner.invoke(main, ["-c", str(bad), "config", "show"])
        assert result.exit_code != 0
        assert "daemon.lifetime" in result.output


class TestLog:
    def test_default_lists_newest_first(self, runner, workspace):
        result = run(runner, workspace, "log", "--no-pager")
        assert result.exit_code == 0
        assert result.output.index("Second thing") < result.output.index("First thing")

    def test_oneline(self, runner, workspace):
        result = run(runner, workspace, "log", "--oneline", "--no-pager")
        assert result.exit_code == 0
        assert len(result.output.strip().splitlines()) == 2
        assert "068075f1#1" in result.output

    def test_reverse(self, runner, workspace):
        result = run(runner, workspace, "log", "--reverse", "--no-pager")
        assert result.output.index("First thing") < result.output.index("Second thing")

    def test_max_count(self, runner, workspace):
        result = run(runner, workspace, "log", "-n", "1", "--oneline", "--no-pager")
        assert len(result.output.strip().splitlines()) == 1

    def test_since_filters(self, runner, workspace):
        result = run(runner, workspace, "log", "--since", "2026-07-31", "--no-pager")
        assert result.exit_code == 1
        assert "no entries" in result.output

    def test_after_is_a_synonym_for_since(self, runner, workspace):
        one = run(runner, workspace, "log", "--since", "2026-07-30", "--oneline", "--no-pager")
        two = run(runner, workspace, "log", "--after", "2026-07-30", "--oneline", "--no-pager")
        assert one.output == two.output

    def test_before_is_a_synonym_for_until(self, runner, workspace):
        one = run(runner, workspace, "log", "--until", "2026-07-30", "--oneline", "--no-pager")
        two = run(runner, workspace, "log", "--before", "2026-07-30", "--oneline", "--no-pager")
        assert one.output == two.output

    def test_until_includes_the_whole_named_day(self, runner, workspace):
        result = run(
            runner, workspace, "log", "--until", "2026-07-30", "--oneline", "--no-pager"
        )
        assert len(result.output.strip().splitlines()) == 2

    def test_today_conflicts_with_since(self, runner, workspace):
        result = run(runner, workspace, "log", "--today", "--since", "2026-01-01")
        assert result.exit_code != 0
        assert "cannot be combined" in result.output

    def test_bad_date_is_reported(self, runner, workspace):
        result = run(runner, workspace, "log", "--since", "next tuesday")
        assert result.exit_code != 0
        assert "unrecognised date" in result.output

    def test_missing_dailies_directory_is_reported(self, runner, tmp_path):
        config = tmp_path / "config.toml"
        config.write_text(
            f'[roam]\ndirectory = "{tmp_path / "absent"}"\ndailies_directory = "daily"\n',
            encoding="utf-8",
        )
        result = run(runner, config, "log", "--no-pager")
        assert result.exit_code != 0
        assert "no such directory" in result.output

    def test_no_colour_when_not_a_terminal(self, runner, workspace):
        result = run(runner, workspace, "log", "--no-pager")
        assert "\x1b[" not in result.output

    def test_colour_always(self, runner, workspace):
        result = run(runner, workspace, "log", "--color", "always", "--no-pager")
        assert "\x1b[" in result.output


class TestLogOrigin:
    """``log`` showing and selecting by user, host and path."""

    @pytest.fixture
    def places(self, workspace, tmp_path):
        daily = tmp_path / "roam" / "daily" / "2026-07-31.org"
        made = [
            ("top", "/a", "h1", "u1"), ("mid", "/a/b", "h1", "u2"),
            ("low", "/a/b/c", "h2", "u1"), ("odd", "/a/bc", "h2", "u2"),
        ]  # fmt: skip
        daily.write_text(
            "#+title: 2026-07-31\n"
            + "".join(f"* {t}\n{drawer_of(d, h, u)}text\n" for t, d, h, u in made),
            encoding="utf-8",
        )
        return workspace

    def titles(self, runner, config, *args):
        result = run(runner, config, "log", "--oneline", "--reverse", *args)
        return [line.split()[-1] for line in result.output.splitlines()]

    def test_shown(self, runner, places):
        output = run(runner, places, "log", "--user", "u2", "--path", "/a/b").output
        assert "User:   u2\nHost:   h1\nPath:   /a/b\n" in output
        assert ":PROPERTIES:" not in output

    def test_absent_context_is_not_shown(self, runner, workspace):
        output = run(runner, workspace, "log").output
        assert "First thing" in output and "User:" not in output

    @pytest.mark.parametrize(
        "args,expected",
        [
            (["--user", "u1"], ["top", "low"]),
            (["--host", "h2"], ["low", "odd"]),
            (["--host", "h2", "--user", "u1"], ["low"]),
            (["--path", "/a/b"], ["mid"]),
            (["--path", "/a/b/"], ["mid"]),
            (["--path", "/a/b", "--parents"], ["top", "mid"]),
            (["--path", "/a/b", "--children"], ["mid", "low"]),
            (["--path", "/a/b", "--parents", "--children"], ["top", "mid", "low"]),
            (["--path", "/a", "--children", "-n", "1", "--user", "u1"], ["low"]),
        ],
    )
    def test_selects(self, runner, places, args, expected):
        assert self.titles(runner, places, *args) == expected

    def test_a_symlink_finds_both_spellings(self, runner, workspace, tmp_path):
        """The target as recorded here, the link as another host has it."""
        (tmp_path / "real").mkdir()
        link = tmp_path / "link"
        link.symlink_to(tmp_path / "real")
        (tmp_path / "roam" / "daily" / "2026-07-31.org").write_text(
            f"* here\n{drawer_of(link.resolve(), 'h', 'u')}"
            f"* there\n{drawer_of(link, 'h', 'u')}",
            encoding="utf-8",
        )
        assert self.titles(runner, workspace, "--path", str(link)) == ["here", "there"]

    @pytest.mark.parametrize("flag", ["--parents", "--children"])
    def test_relatives_need_a_path(self, runner, places, flag):
        result = run(runner, places, "log", flag)
        assert result.exit_code == 2
        assert "need --path" in result.output


class TestList:
    """``list``, whose selectors are those of ``log`` and tested there."""

    @pytest.fixture
    def files(self, workspace, tmp_path, monkeypatch):
        """A topic and a todo file, each with entries of two directories."""
        topic, todo = tmp_path / "topic.org", tmp_path / "todo.org"
        topic.write_text(
            "#+title: Context Notes\nAbout this file.\n"
            f"* Older note :orgface:\n{drawer_of('/a', 'h1', 'u1')}"
            "[2026-08-01 Sat 10:00:01]\n\nIts text.\n"
            f"* Newer note\n{drawer_of('/b', 'h2', 'u2')}[2026-08-02 Sun 10:00:02]\n",
            encoding="utf-8",
        )
        todo.write_text(
            f"* TODO Undated\nDEADLINE: <2027-01-01 Fri>\n{drawer_of('/a', 'h1', 'u1')}"
            f"* DONE Dated\n{drawer_of('/b', 'h2', 'u2')}<2026-08-03 Mon 09:00>\n",
            encoding="utf-8",
        )
        with workspace.open("a", encoding="utf-8") as config:
            config.write(f'[todo]\nfile = "{todo}"\n')
        monkeypatch.setattr(
            "orgface.emacs.Emacs.topic",
            lambda self, title: {
                "file": str(topic) if title == "Context Notes" else None
            },
        )
        return workspace

    EXPECTED = {
        "commit": "2026-07-30  Second thing\n2026-07-30  First thing\n",
        "note": "2026-08-02  Newer note\n2026-08-01  Older note\n",
        "todo": "2026-08-03  DONE Dated\n            TODO Undated\n",
    }

    @pytest.mark.parametrize("plural", ["", "s"])
    @pytest.mark.parametrize("taxon", EXPECTED)
    def test_a_line_each(self, runner, files, taxon, plural):
        result = run(runner, files, "list", taxon + plural)
        assert result.exit_code == 0, result.output
        assert result.output == self.EXPECTED[taxon]

    @pytest.mark.parametrize("taxon", ["note", "todo"])
    @pytest.mark.parametrize(
        "args", [("--user", "u2"), ("--host", "h2"), ("--path", "/b"), ("-n", "1")]
    )
    def test_selects(self, runner, files, taxon, args):
        output = run(runner, files, "list", taxon, *args).output
        assert output == self.EXPECTED[taxon].splitlines(keepends=True)[0]

    @pytest.mark.parametrize("bound", ["--since", "--until"])
    def test_a_bound_leaves_out_the_undated(self, runner, files, bound):
        output = run(runner, files, "list", "todos", bound, "2026-08-03").output
        assert output == "2026-08-03  DONE Dated\n"

    @pytest.mark.parametrize("flag", ["-l", "--long"])
    def test_long_shows_entries_in_full(self, runner, files, flag):
        output = run(runner, files, "list", "notes", flag, "--user", "u1").output
        assert "Date:   Sat Aug 1 10:00:01 2026\n" in output
        assert "Path:   /a\n" in output and "    Its text." in output

    @pytest.mark.parametrize(
        "state,expected",
        [
            ("todo", ["TODO Undated"]),
            ("DONE,TODO", ["DONE Dated", "TODO Undated"]),
            ("not DONE", ["TODO Undated"]),
        ],
    )
    def test_state(self, runner, files, state, expected):
        output = run(runner, files, "list", "todos", "--state", state).output
        assert [line[12:] for line in output.splitlines()] == expected

    def test_a_bad_state_is_reported(self, runner, files):
        result = run(runner, files, "list", "todos", "--state", "TODO or")
        assert result.exit_code == 1 and "bad state expression" in result.output

    def test_long_omits_a_date_that_is_not_known(self, runner, files):
        output = run(runner, files, "list", "todos", "-l", "--user", "u1").output
        assert "TODO Undated" in output and "Date:" not in output

    @pytest.mark.parametrize("args", [(), ("--reverse",), ("-n", "1"), ("--color", "always")])
    def test_log_is_long_commits(self, runner, files, args):
        listed = run(runner, files, "list", "--long", "commits", *args)
        logged = run(runner, files, "log", *args)
        assert listed.exit_code == 0 and listed.output == logged.output

    def test_no_arguments_shows_help(self, runner, workspace):
        assert "Usage:" in run(runner, workspace, "list").output

    def test_an_unknown_taxon_is_reported(self, runner, workspace):
        result = run(runner, workspace, "list", "frogs")
        assert result.exit_code == 2 and "frogs" in result.output

    def test_a_missing_topic_is_reported(self, runner, files):
        with files.open("a", encoding="utf-8") as config:
            config.write('[note]\ntopic = "Absent"\n')
        result = run(runner, files, "list", "notes")
        assert result.exit_code == 1
        assert "no org-roam note titled 'Absent'" in result.output

    def test_a_missing_todo_file_is_reported(self, runner, files, tmp_path):
        (tmp_path / "todo.org").unlink()
        result = run(runner, files, "list", "todos")
        assert result.exit_code == 1 and "no todo file" in result.output

    @pytest.mark.parametrize(
        "ident,found",
        [
            ("dated", ["DONE Dated", "TODO Undated"]),
            ("DONE Dated", ["DONE Dated"]),
            ("todo#0", ["TODO Undated"]),
        ],
    )
    def test_show_is_like_long(self, runner, files, ident, found):
        """By part of a headline, all of one, and the handle `log` shows."""
        result = run(runner, files, "show", "todo", ident)
        assert result.exit_code == 0, result.output
        assert result.output.strip() in run(runner, files, "list", "-l", "todos").output
        shown = [t for t in ("DONE Dated", "TODO Undated") if t in result.output]
        assert shown == found

    def test_show_by_id(self, runner, files, tmp_path):
        with (tmp_path / "todo.org").open("a", encoding="utf-8") as todo:
            todo.write("* TODO Third\n:PROPERTIES:\n:ID: abc-123\n:END:\n")
        output = run(runner, files, "show", "todos", "abc-123").output
        assert "TODO Third" in output and "Dated" not in output

    def test_show_several_reports_what_is_missing(self, runner, files):
        result = run(runner, files, "show", "note", "older", "frogs", "newer")
        assert result.exit_code == 1
        assert "no note matches 'frogs'" in result.output
        assert result.output.index("Newer note") < result.output.index("Older note")

    def test_show_nothing_for_a_blank(self, runner, files):
        result = run(runner, files, "show", "todo", " ")
        assert result.exit_code == 1 and "Dated" not in result.output

    def test_show_needs_an_ident(self, runner, files):
        assert run(runner, files, "show", "todo").exit_code == 2


class TestCommitArguments:
    """Argument handling that stops before any daemon contact."""

    def test_dry_run_needs_a_message(self, runner, workspace):
        result = run(runner, workspace, "commit", "--dry-run")
        assert result.exit_code != 0
        assert "--dry-run needs at least one -m" in result.output

    def test_help_does_not_touch_emacs(self, runner, workspace):
        result = run(runner, workspace, "commit", "-h")
        assert result.exit_code == 0
        assert "--template" in result.output
        assert "-m" in result.output


def drawer_of(directory, host, user):
    return (
        f":PROPERTIES:\n:DIRECTORY: {directory}\n:HOST: {host}\n:USER: {user}\n:END:\n"
    )


@pytest.fixture
def drawer(tmp_path, monkeypatch):
    """What an entry made here records of where it was made."""
    monkeypatch.setattr("orgface.context.hostname", lambda: "somehost")
    monkeypatch.setattr("orgface.context.username", lambda: "someone")
    monkeypatch.chdir(tmp_path)
    return drawer_of(tmp_path.resolve(), "somehost", "someone")


class TestCommitTodo:
    """``--date``, ``--tag`` and ``-t todo``, up to the hand-off to Emacs."""

    @pytest.fixture
    def daemon(self, monkeypatch, drawer):
        """Offer one dailies template and record the capture handed over."""
        calls = []
        daily = {
            "key": "d",
            "description": "default",
            "type": "entry",
            "body": "* %^{Title}\n%T\n%?",
            "body_kind": "string",
        }
        monkeypatch.setattr(
            "orgface.emacs.Emacs.info", lambda self: {"templates": [daily]}
        )

        def commit(self, keys, body):
            calls.append((keys, body))
            return {"file": "/roam/daily/2026-11-09.org"}

        monkeypatch.setattr("orgface.emacs.Emacs.commit", commit)
        return calls

    def test_todo_with_a_deadline_and_tags(self, runner, workspace, daemon, drawer):
        result = run(
            runner, workspace, "commit", "-t", "todo", "--date", "2026-12-04",
            "--tag", "work,urgent", "--tag", "x:y", "-m", "Ship it", "-m", "Soon.",
        )  # fmt: skip
        assert result.exit_code == 0, result.output
        assert daemon == [
            (
                "d",
                "* TODO Ship it :work:urgent:x:y:\n"
                f"DEADLINE: <2026-12-04 Fri>\n{drawer}%T\n%?Soon.",
            )
        ]
        assert ":work:urgent:x:y:" in result.output

    def test_default_template_gets_a_reference_date(
        self, runner, workspace, daemon, drawer
    ):
        result = run(
            runner, workspace, "commit", "--dry-run", "--date", "2026-12-04 3pm",
            "-m", "Met them",
        )  # fmt: skip
        assert result.exit_code == 0, result.output
        assert result.output == f"* Met them\n{drawer}[2026-12-04 Fri 15:00]\n%T\n%?\n"
        assert daemon == []

    def test_tag_alone(self, runner, workspace, daemon, drawer):
        result = run(runner, workspace, "commit", "--dry-run", "--tag", "a", "-m", "T")
        assert result.output == f"* T :a:\n{drawer}%T\n%?\n"

    def test_the_context_can_be_overridden(self, runner, workspace, daemon, tmp_path):
        result = run(
            runner, workspace, "commit", "--user", "them", "--host", "there",
            "--path", "/some/../place", "-m", "T",
        )  # fmt: skip
        assert result.exit_code == 0, result.output
        assert daemon == [("d", f"* T\n{drawer_of('/place', 'there', 'them')}%T\n%?")]

    def test_a_relative_path_is_made_absolute(self, runner, workspace, daemon, tmp_path):
        run(runner, workspace, "commit", "--path", "sub", "-m", "T")
        assert f":DIRECTORY: {tmp_path.resolve()}/sub\n" in daemon[0][1]

    def test_a_template_without_a_headline(self, runner, workspace, daemon, monkeypatch):
        """It goes without the context, unless that was asked for."""
        item = {"key": "i", "type": "item", "body": "- %?", "body_kind": "string"}
        monkeypatch.setattr(
            "orgface.emacs.Emacs.info", lambda self: {"templates": [item]}
        )
        result = run(runner, workspace, "commit", "-m", "T")
        assert result.exit_code == 0, result.output
        assert daemon == [("i", "- %?T")]
        assert "warning: user, host and path not recorded" in result.output

        result = run(runner, workspace, "commit", "--user", "them", "-m", "T")
        assert result.exit_code != 0
        assert "no headline" in result.output
        assert len(daemon) == 1

    def test_interactive_capture_is_given_the_context(
        self, runner, workspace, daemon, tmp_path, monkeypatch
    ):
        calls = []
        monkeypatch.setattr(
            "orgface.emacs.Emacs.capture_interactive",
            lambda self, keys, properties, gui: calls.append((keys, properties, gui)),
        )
        result = run(runner, workspace, "commit", "--host", "there")
        assert result.exit_code == 0, result.output
        expected = (
            ("DIRECTORY", str(tmp_path.resolve())), ("HOST", "there"), ("USER", "someone"),
        )  # fmt: skip
        assert calls == [(None, expected, False)]

    def test_relative_date(self, runner, workspace, daemon):
        result = run(runner, workspace, "commit", "--dry-run", "--date", "tomorrow", "-m", "T")
        assert re.search(r"\n\[\d{4}-\d\d-\d\d \w{3}\]\n", result.output)

    def test_todo_is_listed(self, runner, workspace, daemon):
        result = run(runner, workspace, "commit", "--list-templates")
        assert "[1] todo" in result.output

    def test_bad_date_is_reported(self, runner, workspace, daemon):
        result = run(runner, workspace, "commit", "--dry-run", "--date", "banana", "-m", "T")
        assert result.exit_code != 0
        assert "unrecognised date" in result.output

    def test_bad_tag_is_reported(self, runner, workspace, daemon):
        result = run(runner, workspace, "commit", "--dry-run", "--tag", "a b", "-m", "T")
        assert result.exit_code != 0
        assert "cannot be a tag" in result.output

    @pytest.mark.parametrize("args", [["--date", "tomorrow"], ["--tag", "a"], ["-t", "todo"]])
    def test_interactive_capture_cannot_take_them(self, runner, workspace, daemon, args):
        result = run(runner, workspace, "commit", *args)
        assert result.exit_code != 0
        assert "at least one -m" in result.output

    def test_help_describes_them(self, runner, workspace):
        result = run(runner, workspace, "commit", "-h")
        assert "--date" in result.output and "--tag" in result.output


class TestTodo:
    """``todo``: ``commit -t todo`` aimed at the todo file."""

    @pytest.fixture
    def here(self, tmp_path):
        return (
            ("DIRECTORY", str(tmp_path.resolve())), ("HOST", "somehost"),
            ("USER", "someone"),
        )  # fmt: skip

    @pytest.fixture
    def daemon(self, monkeypatch, drawer):
        """Offer two templates and record what is captured, and where."""
        calls = []
        templates = [
            {"key": "d", "description": "default", "body": "* %^{Title}\n%T\n%?",
             "body_kind": "string"},
            {"key": "f", "description": "from file", "body": "x.txt",
             "body_kind": "file"},
        ]  # fmt: skip
        monkeypatch.setattr(
            "orgface.emacs.Emacs.info", lambda self: {"templates": templates}
        )

        def capture_file(self, path, keys, body):
            calls.append((path, keys, body))
            return {"file": str(path)}

        def interactive(self, path, keys, body="", properties=(), gui=False):
            calls.append((path, keys, body, properties, gui))

        monkeypatch.setattr("orgface.emacs.Emacs.capture_file", capture_file)
        monkeypatch.setattr(
            "orgface.emacs.Emacs.capture_file_interactive", interactive
        )
        return calls

    @pytest.fixture
    def todo_file(self, workspace, tmp_path):
        path = tmp_path / "mine.org"
        with workspace.open("a", encoding="utf-8") as config:
            config.write(f'[todo]\nfile = "{path}"\n')
        return path

    def test_the_context_can_be_overridden(self, runner, workspace, daemon, todo_file):
        """A plain capture expands once and leaves ${...} alone."""
        result = run(
            runner, workspace, "todo", "--user", "them", "--host", "there",
            "--path", "/${x}/100%t", "-m", "T",
        )  # fmt: skip
        assert result.exit_code == 0, result.output
        drawer = drawer_of("/${x}/100\\%t", "there", "them")
        assert daemon == [(todo_file, "d", f"* TODO T\n{drawer}%T\n%?")]

    def test_writes_a_todo_to_the_configured_file(
        self, runner, workspace, daemon, todo_file, drawer
    ):
        result = run(
            runner, workspace, "todo", "--date", "2026-12-04", "--tag", "work",
            "-m", "Ship it", "-m", "Soon.",
        )  # fmt: skip
        assert result.exit_code == 0, result.output
        text = (
            "* TODO Ship it :work:\n"
            f"DEADLINE: <2026-12-04 Fri>\n{drawer}%T\n%?Soon."
        )
        assert daemon == [(todo_file, "d", text)]
        assert "[mine.org] Ship it" in result.output

    def test_template_option_overrides_todo(
        self, runner, workspace, daemon, todo_file, drawer
    ):
        result = run(runner, workspace, "todo", "-t", "d", "-m", "T")
        assert result.exit_code == 0, result.output
        assert daemon == [(todo_file, "d", f"* T\n{drawer}%T\n%?")]

    def test_interactive_capture_is_marked_too(
        self, runner, workspace, daemon, todo_file, here
    ):
        result = run(runner, workspace, "todo", "--gui", "--tag", "a")
        assert result.exit_code == 0, result.output
        text = "* TODO %^{Title} :a:\n%T\n%?"
        assert daemon == [(todo_file, "d", text, here, True)]

    def test_interactive_leaves_an_undecorated_template_alone(
        self, runner, workspace, daemon, todo_file, here
    ):
        result = run(runner, workspace, "todo", "-t", "f")
        assert result.exit_code == 0, result.output
        assert daemon == [(todo_file, "f", "", here, False)]

    def test_a_template_without_text_cannot_be_marked(
        self, runner, workspace, daemon, todo_file
    ):
        result = run(runner, workspace, "todo", "-t", "f", "--tag", "a")
        assert result.exit_code != 0
        assert "builds its text from a file" in result.output
        assert daemon == []

    def test_dry_run_writes_nothing(self, runner, workspace, daemon, drawer):
        result = run(runner, workspace, "todo", "--dry-run", "-m", "T ${x}")
        assert result.output == f"* TODO T ${{x}}\n{drawer}%T\n%?\n"
        assert daemon == []

    def test_an_empty_file_setting_is_reported(self, runner, workspace, daemon):
        with workspace.open("a", encoding="utf-8") as config:
            config.write('[todo]\nfile = ""\n')
        result = run(runner, workspace, "todo", "-m", "T")
        assert result.exit_code != 0
        assert "todo.file" in result.output

    def test_help_names_the_implied_template(self, runner, workspace):
        result = run(runner, workspace, "todo", "-h")
        assert result.exit_code == 0
        assert "Defaults to 'todo'" in " ".join(result.output.split())


class TestNote:
    """Everything up to the capture, plus the capture call itself."""

    @pytest.fixture
    def captured(self, monkeypatch):
        """Record what would have been handed to the daemon."""
        calls = []

        def note(self, topic, body):
            calls.append((topic, body))
            return {"topic": topic, "file": "/roam/20260804-context_notes.org"}

        monkeypatch.setattr("orgface.emacs.Emacs.note", note)
        return calls

    def test_dry_run_needs_a_message(self, runner, workspace):
        result = run(runner, workspace, "note", "--dry-run")
        assert result.exit_code != 0
        assert "--dry-run needs at least one -m" in result.output

    def test_dry_run_shows_the_context(self, runner, workspace, tmp_path, monkeypatch):
        work = tmp_path / "some-repo" / "src"
        (tmp_path / "some-repo" / ".git").mkdir(parents=True)
        work.mkdir(parents=True)
        monkeypatch.chdir(work)

        result = run(runner, workspace, "note", "--dry-run", "-m", "Fixed the thing")
        assert result.exit_code == 0
        assert "* Fixed the thing :some_repo:" in result.output
        assert f":DIRECTORY: {work.resolve()}" in result.output
        assert ":HOST:" in result.output and ":USER:" in result.output
        # An org timestamp, to the second, on its own line.
        assert re.search(r"^\[\d{4}-\d\d-\d\d \w{3} \d\d:\d\d:\d\d\]$",
                         result.output, re.MULTILINE)

    def test_the_context_can_be_overridden(self, runner, workspace, tmp_path):
        """The tags are those of the path given, too."""
        repo = tmp_path / "some-repo"
        (repo / ".git").mkdir(parents=True)
        args = ("note", "--dry-run", "--user", "them", "--path", str(repo), "-m", "T")
        output = run(runner, workspace, *args).output
        assert "* T :some_repo:\n" in output and ":USER: them\n" in output
        assert f":DIRECTORY: {repo.resolve()}\n" in output

        output = run(runner, workspace, *args, "--host", "there").output
        assert output.startswith(f"* T\n{drawer_of(repo, 'there', 'them')}")

    def test_empty_title_is_refused(self, runner, workspace):
        result = run(runner, workspace, "note", "-m", "   ")
        assert result.exit_code != 0
        assert "must not be empty" in result.output

    def test_captures_to_the_configured_topic(self, runner, workspace, captured):
        result = run(runner, workspace, "note", "-m", "Fixed the thing")
        assert result.exit_code == 0
        assert [topic for topic, _ in captured] == ["Context Notes"]
        assert "* Fixed the thing" in captured[0][1]
        assert "[Context Notes] Fixed the thing" in result.output
        assert "1 entry added to" in result.output

    def test_topic_option_wins(self, runner, workspace, captured):
        result = run(runner, workspace, "note", "-T", "Other Topic", "-m", "Hi")
        assert result.exit_code == 0
        assert captured[0][0] == "Other Topic"
        assert "[Other Topic] Hi" in result.output

    def test_configured_topic_is_used(self, runner, workspace, captured, tmp_path):
        config = tmp_path / "with-topic.toml"
        config.write_text(
            workspace.read_text(encoding="utf-8") + '[note]\ntopic = "Journal"\n',
            encoding="utf-8",
        )
        assert run(runner, config, "note", "-m", "Hi").exit_code == 0
        assert captured[0][0] == "Journal"

    def test_quiet_says_nothing(self, runner, workspace, captured):
        result = run(runner, workspace, "note", "-q", "-m", "Fixed the thing")
        assert result.exit_code == 0
        assert result.output == ""

    def test_tags_are_reported(
        self, runner, workspace, captured, tmp_path, monkeypatch
    ):
        (tmp_path / "some-repo" / ".git").mkdir(parents=True)
        monkeypatch.chdir(tmp_path / "some-repo")
        result = run(runner, workspace, "note", "-m", "Fixed the thing")
        assert "tags: :some_repo:" in result.output

    def test_help_does_not_touch_emacs(self, runner, workspace):
        result = run(runner, workspace, "note", "-h")
        assert result.exit_code == 0
        assert "--topic" in result.output and "-m" in result.output


class TestConfigCommand:
    def test_show_reports_resolved_values(self, runner, workspace):
        result = run(runner, workspace, "config", "show")
        assert result.exit_code == 0
        assert 'server_name = "orgface"' in result.output
        assert 'dailies_directory = "daily"' in result.output
        assert 'topic = "Context Notes"' in result.output

    def test_show_output_is_loadable_toml(self, runner, workspace, tmp_path):
        for args in (("config", "show"), ("config", "show", "--env")):
            result = run(runner, workspace, *args)
            saved = tmp_path / "saved.toml"
            saved.write_text(result.output, encoding="utf-8")
            again = run(runner, saved, *args)
            assert again.exit_code == 0, again.output
            assert again.output.splitlines()[1:] == result.output.splitlines()[1:]

    def test_init_creates_default_config(self, runner, workspace, tmp_path):
        target = tmp_path / "xdgconfig" / "orgface" / "config.toml"
        assert not target.exists()
        result = runner.invoke(main, ["config", "init"])
        assert result.exit_code == 0, result.output
        assert target.exists()
        loaded = runner.invoke(main, ["-c", str(target), "config", "show"])
        assert loaded.exit_code == 0, loaded.output

    def test_init_leaves_existing_config_alone(self, runner, workspace, tmp_path):
        target = tmp_path / "xdgconfig" / "orgface" / "config.toml"
        target.parent.mkdir(parents=True)
        target.write_text('[note]\ntopic = "Mine"\n', encoding="utf-8")
        result = runner.invoke(main, ["config", "init"])
        assert result.exit_code == 0
        assert "already exists" in result.output
        assert target.read_text(encoding="utf-8") == '[note]\ntopic = "Mine"\n'

    def test_show_env_names(self, runner, workspace):
        result = run(runner, workspace, "config", "show", "--env")
        assert "ORGFACE_SERVER_NAME" in result.output

    def test_paths(self, runner, workspace):
        result = run(runner, workspace, "config", "paths")
        assert result.exit_code == 0
        assert "orgface" in result.output

    def test_no_args_shows_help(self, runner, workspace):
        result = run(runner, workspace, "config")
        assert result.exit_code != 0
        assert "Usage:" in result.output


class TestVisit:
    def test_visits_an_existing_note(self, runner, workspace, tmp_path, monkeypatch):
        visited = []
        monkeypatch.setattr(
            "orgface.emacs.Emacs.visit", lambda self, path: visited.append(path)
        )
        result = run(runner, workspace, "visit", "2026-07-30")
        assert result.exit_code == 0
        assert visited == [tmp_path / "roam" / "daily" / "2026-07-30.org"]

    def test_defaults_to_today(self, runner, workspace, tmp_path, monkeypatch):
        class FixedDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 7, 30)

        monkeypatch.setattr("orgface.commands.visit.datetime", FixedDatetime)
        visited = []
        monkeypatch.setattr(
            "orgface.emacs.Emacs.visit", lambda self, path: visited.append(path)
        )
        result = run(runner, workspace, "visit")
        assert result.exit_code == 0
        assert visited == [tmp_path / "roam" / "daily" / "2026-07-30.org"]

    def test_missing_daily_note_is_reported(self, runner, workspace):
        result = run(runner, workspace, "visit", "2026-08-01")
        assert result.exit_code == 1
        assert "no daily note for 2026-08-01" in result.output

    def test_bad_date_is_reported(self, runner, workspace):
        result = run(runner, workspace, "visit", "next tuesday")
        assert result.exit_code != 0
        assert "unrecognised date" in result.output

    def test_help_does_not_touch_emacs(self, runner, workspace):
        result = run(runner, workspace, "visit", "-h")
        assert result.exit_code == 0
        assert "DATE" in result.output
        assert "--topic" in result.output

    def test_a_multi_word_date_needs_no_quoting(self, runner, workspace, monkeypatch):
        monkeypatch.setattr(
            "orgface.emacs.Emacs.visit", lambda self, path: None
        )
        result = run(runner, workspace, "visit", "3", "days", "ago")
        assert result.exit_code == 1
        assert "no daily note for" in result.output


class TestVisitTopic:
    @pytest.fixture
    def topics(self, monkeypatch, tmp_path):
        """An org-roam database holding one topic."""
        note = tmp_path / "roam" / "20260804-context_notes.org"
        note.write_text("#+title: Context Notes\n", encoding="utf-8")
        known = {"Context Notes": str(note)}
        monkeypatch.setattr(
            "orgface.emacs.Emacs.topic",
            lambda self, title: {"topic": title, "file": known.get(title)},
        )
        return note

    @pytest.fixture
    def visited(self, monkeypatch):
        seen = []
        monkeypatch.setattr(
            "orgface.emacs.Emacs.visit", lambda self, path: seen.append(path)
        )
        return seen

    def test_defaults_to_the_configured_topic(self, runner, workspace, topics, visited):
        result = run(runner, workspace, "visit", "-T")
        assert result.exit_code == 0
        assert visited == [topics]

    def test_arguments_name_the_topic(self, runner, workspace, topics, visited):
        result = run(runner, workspace, "visit", "-T", "Context", "Notes")
        assert result.exit_code == 0
        assert visited == [topics]

    def test_a_date_is_not_interpreted(self, runner, workspace, topics, visited):
        """With -T, 'today' is a title and nothing else."""
        result = run(runner, workspace, "visit", "-T", "today")
        assert result.exit_code == 1
        assert "no org-roam note titled 'today'" in result.output
        assert visited == []

    def test_a_missing_topic_is_reported(self, runner, workspace, topics, visited):
        result = run(runner, workspace, "visit", "-T", "Nothing Here")
        assert result.exit_code == 1
        assert "no org-roam note titled 'Nothing Here'" in result.output


class TestVisitTodo:
    @pytest.fixture
    def visited(self, monkeypatch):
        seen = []
        monkeypatch.setattr(
            "orgface.emacs.Emacs.visit", lambda self, path: seen.append(path)
        )
        return seen

    @pytest.fixture
    def todo_file(self, workspace, tmp_path):
        path = tmp_path / "mine.org"
        with workspace.open("a", encoding="utf-8") as config:
            config.write(f'[todo]\nfile = "{path}"\n')
        return path

    def test_opens_the_configured_file(self, runner, workspace, todo_file, visited):
        todo_file.write_text("* TODO Ship it\n", encoding="utf-8")
        result = run(runner, workspace, "visit", "todo")
        assert result.exit_code == 0, result.output
        assert visited == [todo_file]

    def test_a_missing_file_is_reported(self, runner, workspace, todo_file, visited):
        result = run(runner, workspace, "visit", "todo")
        assert result.exit_code == 1
        assert f"no todo file: {todo_file}" in result.output
        assert visited == []

    def test_with_topic_it_is_a_title(
        self, runner, workspace, todo_file, visited, monkeypatch
    ):
        todo_file.write_text("* TODO Ship it\n", encoding="utf-8")
        monkeypatch.setattr(
            "orgface.emacs.Emacs.topic", lambda self, title: {"file": None}
        )
        result = run(runner, workspace, "visit", "-T", "todo")
        assert result.exit_code == 1
        assert "no org-roam note titled 'todo'" in result.output
        assert visited == []


class TestDaemonCommand:
    def test_no_args_shows_help(self, runner, workspace):
        result = run(runner, workspace, "daemon")
        assert result.exit_code != 0
        assert "start" in result.output and "stop" in result.output

    def test_overrides_reach_the_config(self, runner, workspace):
        result = run(
            runner, workspace, "-s", "other-server", "config", "show"
        )
        assert 'server_name = "other-server"' in result.output


class TestCompletionsCommand:
    @pytest.fixture(autouse=True)
    def xdg(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "conf"))

    def test_broken_config_and_log_are_not_touched(self, runner, tmp_path):
        bad = tmp_path / "bad.toml"
        bad.write_text("not [valid toml", encoding="utf-8")
        log = tmp_path / "orgface.log"
        result = run(runner, bad, "-l", str(log), "completions", "-s", "bash")
        assert result.exit_code == 0, result.output
        assert "_ORGFACE_COMPLETE=bash_complete" in result.output
        assert not log.exists()

    def test_output_needs_force_to_overwrite(self, runner, tmp_path):
        out = tmp_path / "x" / "_orgface"
        args = ["completions", "-s", "zsh", "-o", str(out)]
        assert runner.invoke(main, args).exit_code == 0
        assert out.read_text().startswith("#compdef orgface")
        result = runner.invoke(main, args)
        assert result.exit_code != 0 and "--force" in result.output
        assert runner.invoke(main, [*args, "-f"]).exit_code == 0

    @pytest.mark.parametrize(
        "shell, path",
        [
            ("fish", "conf/fish/completions/orgface.fish"),
            ("bash", "data/bash-completion/completions/orgface"),
        ],
    )
    def test_install(self, runner, tmp_path, shell, path):
        result = runner.invoke(main, ["completions", "-s", shell, "-i"])
        assert result.exit_code == 0, result.output
        assert result.output.strip() == str(tmp_path / path)
        assert f"{shell}_complete" in (tmp_path / path).read_text()

    def test_install_needs_a_known_location(self, runner):
        assert runner.invoke(main, ["completions", "-s", "zsh", "-i"]).exit_code != 0

    def test_the_entry_point_completes(self):
        """In its own process, as Click takes the program's name from it."""
        code = "import sys; sys.argv = ['orgface']; from orgface import main; main()"
        result = subprocess.run(
            [sys.executable, "-c", code],
            env={
                **os.environ,
                "_ORGFACE_COMPLETE": "bash_complete",
                "COMP_WORDS": "orgface comp",
                "COMP_CWORD": "1",
            },
            capture_output=True,
            text=True,
        )
        assert result.stdout.splitlines() == ["plain,completions"]
        assert result.stderr == ""
