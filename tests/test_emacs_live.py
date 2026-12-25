# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""End to end tests against a real Emacs daemon.

These exercise the parts that cannot be reasoned about safely in isolation:
how many rounds of expansion an org-roam capture body actually goes
through, and whether the daemon really starts, answers, and expires.

Everything runs against a throwaway org-roam directory and an init file
built here, so the user's own notes and Emacs configuration are untouched.
Tests skip when Emacs or org-roam cannot be found.
"""

from __future__ import annotations

import os
import re
import shutil
import socket
import tempfile
import time
from datetime import datetime
from pathlib import Path

import pytest

from orgface import context, elisp
from orgface.config import Config
from orgface.dailies import collect
from orgface.dates import Moment
from orgface.emacs import DaemonError, Emacs
from orgface.templates import Template, decorate, fill

pytestmark = pytest.mark.emacs

# Directories that hold byte-compiled packages for the common installers.
_PACKAGE_GLOBS = (
    ".local/state/emacs/straight/build",
    ".config/emacs/straight/build",
    ".emacs.d/straight/build",
    ".config/emacs/elpa",
    ".emacs.d/elpa",
)

TEMPLATE_BODY = "* %^{Title}\n%T\n%?"


def _find_org_roam() -> list[Path] | None:
    """Locate org-roam and put its whole package directory on the path."""
    home = Path.home()
    for relative in _PACKAGE_GLOBS:
        base = home / relative
        if not base.is_dir():
            continue
        for candidate in base.glob("org-roam*"):
            if (candidate / "org-roam-dailies.el").exists() or (
                candidate / "org-roam.el"
            ).exists():
                return sorted(p for p in base.iterdir() if p.is_dir())
    return None


@pytest.fixture(scope="module")
def load_path() -> list[Path]:
    if shutil.which("emacs") is None or shutil.which("emacsclient") is None:
        pytest.skip("emacs and emacsclient are required")
    found = _find_org_roam()
    if not found:
        pytest.skip("org-roam is not installed anywhere this test looks")
    return found


@pytest.fixture
def workspace(load_path, tmp_path):
    """An isolated org-roam tree plus an `emacs` wrapper that boots it."""
    roam = tmp_path / "roam"
    (roam / "daily").mkdir(parents=True)
    emacsd = tmp_path / "emacsd"
    emacsd.mkdir()

    quote = elisp.quote_string
    paths = "\n".join(f"  (add-to-list 'load-path {quote(str(p))})" for p in load_path)
    head = quote("#+title: %<%Y-%m-%d>\n")
    init = tmp_path / "init.el"
    init.write_text(
        f"""\
(progn
{paths}
)
(setq user-emacs-directory {quote(str(emacsd) + "/")})
(require 'org-roam)
(require 'org-roam-dailies)
(setq org-roam-directory {quote(str(roam) + "/")}
      org-roam-db-location {quote(str(emacsd / "org-roam.db"))}
      org-id-locations-file {quote(str(emacsd / ".org-id-locations"))}
      org-roam-dailies-directory "daily/")
(setq org-roam-dailies-capture-templates
      (list (list "d" "default" 'entry {quote(TEMPLATE_BODY)}
                  :target (list 'file+head "%<%Y-%m-%d>.org" {head}))
            (list "p" "plain" 'entry {quote("* %?")}
                  :target (list 'file+head "%<%Y-%m-%d>.org" {head}))))
(org-roam-db-autosync-mode)
""",
        encoding="utf-8",
    )

    wrapper = tmp_path / "emacs-wrapper"
    wrapper.write_text(
        f'#!/bin/sh\nexec {shutil.which("emacs")} -Q -l "{init}" "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)

    # AF_UNIX paths cap out near 108 bytes, so keep the socket directory short.
    runtime = Path(tempfile.mkdtemp(prefix="ochl", dir="/tmp"))
    previous = os.environ.get("XDG_RUNTIME_DIR")
    os.environ["XDG_RUNTIME_DIR"] = str(runtime)

    server = f"org-cli-test-{os.getpid()}"
    config = Config(
        server_name=server,
        lifetime=600,
        emacs=str(wrapper),
        emacsclient="emacsclient",
        start_timeout=180,
    )
    emacs = Emacs(config)
    try:
        yield emacs, roam / "daily"
    finally:
        try:
            emacs.stop()
        except Exception:
            pass
        if previous is None:
            os.environ.pop("XDG_RUNTIME_DIR", None)
        else:
            os.environ["XDG_RUNTIME_DIR"] = previous
        shutil.rmtree(runtime, ignore_errors=True)


def _only_note(daily: Path) -> str:
    notes = sorted(daily.glob("*.org"))
    assert len(notes) == 1, f"expected one daily note, found {notes}"
    return notes[0].read_text(encoding="utf-8")


def _topic_files(daily: Path) -> list[Path]:
    """Topic notes, which org-roam puts in the roam directory itself."""
    return sorted(daily.parent.glob("*.org"))


def _note_body(directory: Path, title: str, body: str = "") -> str:
    """A note capture body for DIRECTORY, by the route the CLI takes."""
    run = context.gather(
        directory=directory, host="somehost", user="someone", where_home=directory
    )
    return fill(context.note_template(run), title, body).text


class TestDaemon:
    def test_starts_on_demand_and_reports_itself(self, workspace):
        emacs, _ = workspace
        assert emacs.is_running() is False
        info = emacs.info()
        assert emacs.is_running() is True
        assert [t["key"] for t in info["templates"]] == ["d", "p"]
        assert info["dailies_directory"] == "daily/"

    def test_reports_the_template_body_from_org_roam_syntax(self, workspace):
        """org-roam keeps the body at index 3, not org-capture's index 4."""
        emacs, _ = workspace
        info = emacs.info()
        default = info["templates"][0]
        assert default["body_kind"] == "string"
        assert default["body"] == TEMPLATE_BODY

    def test_stop_is_idempotent(self, workspace):
        emacs, _ = workspace
        emacs.info()
        assert emacs.stop() is True
        assert emacs.stop() is False


class TestCommit:
    def test_honours_the_configured_template(self, workspace):
        emacs, daily = workspace
        template = Template("d", "default", "entry", TEMPLATE_BODY)
        filled = fill(template, "Fixed the thing", "Took all day.")
        emacs.commit("d", filled.text)

        note = _only_note(daily)
        assert "#+title:" in note
        assert ":ID:" in note  # org-roam registered the node
        assert "* Fixed the thing" in note
        assert "Took all day." in note

    def test_appends_a_second_entry_to_the_same_note(self, workspace):
        emacs, daily = workspace
        template = Template("d", "default", "entry", TEMPLATE_BODY)
        emacs.commit("d", fill(template, "First", "one").text)
        emacs.commit("d", fill(template, "Second", "two").text)

        note = _only_note(daily)
        assert note.count("\n* ") + note.startswith("* ") >= 2
        assert "* First" in note and "* Second" in note

    def test_template_timestamp_is_expanded(self, workspace):
        emacs, daily = workspace
        template = Template("d", "default", "entry", TEMPLATE_BODY)
        emacs.commit("d", fill(template, "Stamped", "").text)
        note = _only_note(daily)
        assert "%T" not in note
        assert time.strftime("<%Y-%m-%d") in note

    def test_plain_template_puts_the_title_in_the_heading(self, workspace):
        emacs, daily = workspace
        template = Template("p", "plain", "entry", "* %?")
        emacs.commit("p", fill(template, "Just a title", "And a body.").text)
        note = _only_note(daily)
        assert "* Just a title" in note
        assert "And a body." in note


class TestCommitContext:
    """The user, host and directory on an entry, as org itself reads them."""

    PROPERTIES = (("DIRECTORY", "/100%t of it"), ("HOST", "somehost"), ("USER", "someone"))

    def _check(self, emacs, directory, title):
        (path,) = directory.glob("*.org")
        for name, value in self.PROPERTIES:
            form = (
                f"(with-current-buffer (find-file-noselect {elisp.quote_string(str(path))})"
                " (goto-char (point-min))"
                f" (re-search-forward {elisp.quote_string(title)})"
                f" (org-entry-get (point) {elisp.quote_string(name)}))"
            )
            assert emacs.eval(form).strip() == elisp.quote_string(value)

    def test_from_the_command_line(self, workspace):
        emacs, daily = workspace
        template = decorate(
            Template("d", "default", "entry", TEMPLATE_BODY),
            todo=True, when=Moment(datetime(2026, 12, 4), False), properties=self.PROPERTIES,
        )  # fmt: skip
        emacs.commit("d", fill(template, "Ship it", "Soon.").text)
        self._check(emacs, daily, "Ship it")
        (entry,) = collect(daily)
        assert (entry.user, entry.host) == ("someone", "somehost")
        assert entry.timestamp.date() == datetime.now().date()

    def test_interactively(self, workspace):
        """Set in the capture buffer, with point left where one types."""
        emacs, daily = workspace
        emacs.commit("d", fill(Template("d", "", "entry", TEMPLATE_BODY), "Old", "").text)
        call = elisp.call(
            "orgface-capture-interactive", "p",
            *(text for pair in self.PROPERTIES for text in pair),
        )  # fmt: skip
        emacs.eval(
            f'(progn {call} (insert "Typed title") (end-of-buffer)'
            ' (insert "Typed body\n") (org-capture-finalize))'
        )
        self._check(emacs, daily, "Typed title")
        typed, old = sorted(collect(daily), key=lambda e: e.heading, reverse=True)
        assert (typed.heading, typed.body) == ("Typed title", "Typed body")
        assert (old.heading, old.user) == ("Old", None)

    def test_interactively_below_the_headline(self, workspace):
        emacs, daily = workspace
        call = elisp.call(
            "orgface-capture-interactive", "b",
            *(text for pair in self.PROPERTIES for text in pair),
        )  # fmt: skip
        emacs.eval(
            '(push (append (list "b" "below" (quote entry) "* Fixed\n%?")'
            " (nthcdr 4 (car org-roam-dailies-capture-templates)))"
            " org-roam-dailies-capture-templates)"
        )
        emacs.eval(f'(progn {call} (insert "Typed body") (org-capture-finalize))')
        self._check(emacs, daily, "Fixed")
        (entry,) = collect(daily)
        assert entry.body == "Typed body"

    def test_on_a_todo(self, workspace, tmp_path):
        emacs, _ = workspace
        template = decorate(
            Template("d", "default", "entry", TEMPLATE_BODY),
            todo=True, when=Moment(datetime(2026, 12, 4), False),
            properties=self.PROPERTIES, roam=False,
        )  # fmt: skip
        text = fill(template, "Ship it", "Soon.", roam=False).text
        emacs.capture_file(tmp_path / "todo" / "todo.org", "d", text)
        self._check(emacs, tmp_path / "todo", "Ship it")

    def test_on_a_todo_interactively(self, workspace, tmp_path):
        emacs, _ = workspace
        path = tmp_path / "todo" / "todo.org"
        call = elisp.call(
            "orgface-capture-file-interactive", str(path), "d",
            "* TODO Fixed\nDEADLINE: <2026-12-04 Fri>\n%?",
            *(text for pair in self.PROPERTIES for text in pair),
        )  # fmt: skip
        emacs.eval(f'(progn {call} (insert "Typed body") (org-capture-finalize))')
        self._check(emacs, path.parent, "Fixed")
        lines = path.read_text(encoding="utf-8").splitlines()
        assert lines[:3] == ["* TODO Fixed", "DEADLINE: <2026-12-04 Fri>", ":PROPERTIES:"]
        assert lines[-2:] == [":END:", "Typed body"]


class TestCaptureFile:
    """``org todo``: a dailies template captured into an ordinary file."""

    TEMPLATE = Template("d", "default", "entry", TEMPLATE_BODY)

    def _capture(self, emacs, path, title, body=""):
        text = fill(self.TEMPLATE, title, body, roam=False).text
        return emacs.capture_file(path, "d", text)

    def test_appends_without_making_a_node(self, workspace, tmp_path):
        emacs, daily = workspace
        path = tmp_path / "todo.org"
        path.write_text("#+title: To do\n\n* TODO Old\n** Child\n", encoding="utf-8")
        assert self._capture(emacs, path, "New", "Soon.") == {"file": str(path)}

        text = path.read_text(encoding="utf-8")
        assert text.startswith("#+title: To do\n\n* TODO Old\n** Child\n* New\n")
        assert "Soon." in text and "%T" not in text
        assert ":ID:" not in text
        assert list(daily.glob("*.org")) == []

    def test_creates_the_file_and_its_directory(self, workspace, tmp_path):
        emacs, _ = workspace
        path = tmp_path / "new" / "todo.org"
        self._capture(emacs, path, "First")
        assert path.read_text(encoding="utf-8").startswith("* First\n")

    def test_keeps_edits_made_since_the_last_capture(self, workspace, tmp_path):
        """The daemon still holds the buffer; it must not ask, or win."""
        emacs, _ = workspace
        path = tmp_path / "todo.org"
        self._capture(emacs, path, "First")
        path.write_text("* DONE First, edited elsewhere\n", encoding="utf-8")
        os.utime(path, (time.time() + 5, time.time() + 5))
        self._capture(emacs, path, "Second")
        text = path.read_text(encoding="utf-8")
        assert "* DONE First, edited elsewhere\n* Second\n" in text

    def test_a_file_locked_by_another_emacs_is_an_error(self, workspace, tmp_path):
        emacs, _ = workspace
        path = tmp_path / "todo.org"
        path.write_text("* TODO Old\n", encoding="utf-8")
        # A lock as Emacs writes it, held by a live process: this one.
        (tmp_path / ".#todo.org").symlink_to(
            f"someone@{socket.gethostname()}.{os.getpid()}"
        )
        with pytest.raises(DaemonError, match="unsaved changes in another Emacs"):
            self._capture(emacs, path, "New")
        assert path.read_text(encoding="utf-8") == "* TODO Old\n"

    def test_a_daemon_with_an_older_bootstrap_is_updated(self, workspace, tmp_path):
        emacs, _ = workspace
        emacs.eval(
            "(progn (setq orgface-version \"3\") (fmakunbound 'orgface-capture-file))"
        )
        self._capture(emacs, tmp_path / "todo.org", "First")
        assert (tmp_path / "todo.org").exists()

    @pytest.mark.parametrize(
        "text",
        [
            "100% done, Literal %t stays",
            "Elisp %(shell) stays",
            r"Escaped \%t and C:\path stay",
            "Shell ${HOME} stays",
        ],
    )
    def test_user_text_survives_verbatim(self, workspace, tmp_path, text):
        """One round of expansion here, not org-roam's two."""
        emacs, _ = workspace
        path = tmp_path / "todo.org"
        self._capture(emacs, path, "Title", text)
        assert text in path.read_text(encoding="utf-8")


class TestNote:
    """Topic notes: org-roam capture into a named node rather than a daily."""

    def test_creates_the_topic_it_needs(self, workspace, tmp_path):
        emacs, daily = workspace
        result = emacs.note("Context Notes", _note_body(tmp_path, "Fixed the thing"))

        files = _topic_files(daily)
        assert len(files) == 1, f"expected one topic note, found {files}"
        assert result["file"] == str(files[0])
        assert result["topic"] == "Context Notes"
        assert result["id"]

        text = files[0].read_text(encoding="utf-8")
        assert "#+title: Context Notes" in text
        assert ":ID:" in text  # org-roam registered the node
        assert "* Fixed the thing" in text

    def test_records_the_context(self, workspace, tmp_path):
        emacs, daily = workspace
        emacs.note("Context Notes", _note_body(tmp_path, "Fixed the thing", "Slowly."))

        text = _topic_files(daily)[0].read_text(encoding="utf-8")
        assert f":DIRECTORY: {tmp_path}" in text
        assert ":HOST: somehost" in text
        assert ":USER: someone" in text
        assert re.search(
            r"^\[\d{4}-\d\d-\d\d \w{3} \d\d:\d\d:\d\d\]$", text, re.MULTILINE
        )
        assert "Slowly." in text
        # The tags reached the headline, and org parsed them as tags.
        assert re.search(r"^\* Fixed the thing\s+:home:$", text, re.MULTILINE)
        tags = emacs.eval(
            "(with-current-buffer (find-file-noselect "
            + elisp.quote_string(str(_topic_files(daily)[0]))
            + ") (org-with-wide-buffer (goto-char (point-max))"
            " (org-back-to-heading t) (org-get-tags)))"
        )
        assert "home" in tags

    def test_a_second_note_joins_the_same_topic(self, workspace, tmp_path):
        emacs, daily = workspace
        first = emacs.note("Context Notes", _note_body(tmp_path, "First", "one"))
        second = emacs.note("Context Notes", _note_body(tmp_path, "Second", "two"))

        assert second["file"] == first["file"]
        assert second["id"] == first["id"]
        assert len(_topic_files(daily)) == 1

        text = Path(first["file"]).read_text(encoding="utf-8")
        assert "* First" in text and "* Second" in text
        assert text.count("\n* ") == 2

    def test_topics_are_separate_files(self, workspace, tmp_path):
        emacs, daily = workspace
        emacs.note("Context Notes", _note_body(tmp_path, "Here"))
        emacs.note("Other Topic", _note_body(tmp_path, "There"))
        assert len(_topic_files(daily)) == 2

    def test_a_note_never_lands_in_the_dailies(self, workspace, tmp_path):
        emacs, daily = workspace
        emacs.note("Context Notes", _note_body(tmp_path, "Fixed the thing"))
        assert list(daily.glob("*.org")) == []

    @pytest.mark.parametrize(
        "text",
        [
            "100% done, 50% left",
            "Literal %t stays",
            "Elisp %(shell) stays",
            "Prompt %^{Mood} stays",
        ],
    )
    def test_user_text_survives_verbatim(self, workspace, tmp_path, text):
        """A note body is expanded as many times as a commit body."""
        emacs, daily = workspace
        emacs.note("Context Notes", _note_body(tmp_path, "Title", text))
        assert text in _topic_files(daily)[0].read_text(encoding="utf-8")

    def test_a_percent_in_the_directory_survives_too(self, workspace, tmp_path):
        emacs, daily = workspace
        directory = tmp_path / "100%t of it"
        directory.mkdir()
        emacs.note("Context Notes", _note_body(directory, "Title"))
        text = _topic_files(daily)[0].read_text(encoding="utf-8")
        assert f":DIRECTORY: {directory}" in text


class TestTopic:
    def test_finds_a_topic_that_exists(self, workspace, tmp_path):
        emacs, daily = workspace
        written = emacs.note("Context Notes", _note_body(tmp_path, "Fixed the thing"))
        found = emacs.topic("Context Notes")
        assert found["file"] == written["file"]
        assert found["id"] == written["id"]

    def test_reports_nothing_for_a_topic_that_does_not(self, workspace):
        emacs, _ = workspace
        found = emacs.topic("No Such Topic")
        assert found["file"] is None
        assert found["id"] is None


class TestEscaping:
    """The reason the escape arithmetic is what it is."""

    @pytest.mark.parametrize(
        "text",
        [
            "100% done, 50% left",
            "Literal %t stays",
            "Time %<%Y-%m-%d> stays",
            "Elisp %(shell) stays",
            "Prompt %^{Mood} stays",
            "Link %:annotation stays",
            "Numbered %\\1 stays",
            "File %[/etc/passwd] stays",
            r"Windows C:\path stays",
            r"Escaped \%t stays",
            "Trailing percent 100%",
            "Mixed %t and 50% and %(x) together",
        ],
    )
    def test_user_text_survives_verbatim(self, workspace, text):
        emacs, daily = workspace
        template = Template("d", "default", "entry", TEMPLATE_BODY)
        emacs.commit("d", fill(template, "Title", text).text)
        assert text in _only_note(daily)

    def test_embedded_elisp_is_not_evaluated(self, workspace):
        """%(...) in a message must never reach org-eval."""
        emacs, daily = workspace
        template = Template("d", "default", "entry", TEMPLATE_BODY)
        emacs.commit(
            "d", fill(template, "Title", '%(shell) and %(find-file "/etc/passwd")').text
        )

        assert '%(find-file "/etc/passwd")' in _only_note(daily)
        buffers = emacs.eval("(mapcar #'buffer-name (buffer-list))")
        assert "*shell*" not in buffers
        assert "passwd" not in buffers

    def test_title_is_escaped_too(self, workspace):
        emacs, daily = workspace
        template = Template("d", "default", "entry", TEMPLATE_BODY)
        emacs.commit("d", fill(template, "Title with %t and 100%", "body").text)
        assert "* Title with %t and 100%" in _only_note(daily)


class TestExpiry:
    def test_the_daemon_shuts_itself_down_when_idle(self, workspace):
        """The ssh-style master control has to let go on its own."""
        emacs, _ = workspace
        emacs.config = Config(
            server_name=emacs.config.server_name,
            lifetime=2,
            emacs=emacs.config.emacs,
            emacsclient=emacs.config.emacsclient,
            start_timeout=emacs.config.start_timeout,
        )
        emacs.info()
        assert emacs.is_running() is True

        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            time.sleep(0.5)
            if not emacs.is_running():
                break
        assert emacs.is_running() is False

    def test_each_request_resets_the_countdown(self, workspace):
        emacs, _ = workspace
        emacs.config = Config(
            server_name=emacs.config.server_name,
            lifetime=4,
            emacs=emacs.config.emacs,
            emacsclient=emacs.config.emacsclient,
            start_timeout=emacs.config.start_timeout,
        )
        emacs.info()
        for _ in range(6):
            time.sleep(1)
            assert emacs.eval("t").strip() == "t"
        assert emacs.is_running() is True
