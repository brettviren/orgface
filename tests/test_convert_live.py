# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""``orgface convert`` through a real Emacs daemon.

The daemon is started with ``emacs -Q`` and a server name of its own, so
the person's own Emacs and its init file are untouched; what is converted
is only what org itself ships with.  Tests skip without Emacs.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest

from orgface.cli import main
from orgface.config import Config
from orgface.conversion import Request, plan, run
from orgface.conversion.engine import ConversionError
from orgface.emacs import CONVERT, CONVERT_VERSION, DaemonError, Emacs

pytestmark = pytest.mark.emacs

NOTES = """\
#+title: Notes
#+author: Someone

* A heading

Some *bold* and /italic/ text.

- term :: described
- other :: also

#+begin_src sh
echo hi
#+end_src
"""


@pytest.fixture(scope="module")
def emacs():
    if shutil.which("emacs") is None or shutil.which("emacsclient") is None:
        pytest.skip("emacs and emacsclient are required")
    # AF_UNIX paths cap out near 108 bytes, so keep the socket directory short.
    runtime = Path(tempfile.mkdtemp(prefix="ocv", dir="/tmp"))
    previous = os.environ.get("XDG_RUNTIME_DIR")
    os.environ["XDG_RUNTIME_DIR"] = str(runtime)
    # Not in RUNTIME: emacs puts its sockets in RUNTIME/emacs.
    tools = Path(tempfile.mkdtemp(prefix="ocw", dir="/tmp"))
    wrapper = tools / "emacs-wrapper"
    wrapper.write_text(f'#!/bin/sh\nexec {shutil.which("emacs")} -Q "$@"\n')
    wrapper.chmod(0o755)
    config = Config(
        server_name=f"org-convert-test-{os.getpid()}",
        lifetime=600,
        emacs=str(wrapper),
        emacsclient="emacsclient",
        start_timeout=180,
    )
    handle = Emacs(config)
    try:
        yield handle
    finally:
        try:
            handle.stop()
        except Exception:
            pass
        if previous is None:
            os.environ.pop("XDG_RUNTIME_DIR", None)
        else:
            os.environ["XDG_RUNTIME_DIR"] = previous
        shutil.rmtree(runtime, ignore_errors=True)
        shutil.rmtree(tools, ignore_errors=True)


@pytest.fixture
def notes(tmp_path, monkeypatch) -> Path:
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "notes.org"
    path.write_text(NOTES, encoding="utf-8")
    return path


def convert(emacs, *inputs, **kwargs) -> bytes:
    request = Request(inputs=tuple(inputs), **kwargs)
    return run(plan(request, emacs_has=emacs.library_available), request, emacs=emacs)


def test_the_version_in_python_is_the_version_in_elisp() -> None:
    assert f'(defconst orgface-convert-version "{CONVERT_VERSION}"' in CONVERT.read_text()


def test_libraries_are_found(emacs) -> None:
    assert emacs.library_available("ox-man") is True
    assert emacs.library_available("ox-no-such-thing") is False


def test_to_html(emacs, notes) -> None:
    html = convert(emacs, str(notes), target="html").decode()
    assert "<html" in html
    assert "<strong>bold</strong>" in html or "<b>bold</b>" in html
    assert "A heading" in html


def test_to_latex(emacs, notes) -> None:
    tex = convert(emacs, str(notes), target="latex").decode()
    assert "\\documentclass" in tex
    assert "\\textbf{bold}" in tex


@pytest.mark.skipif(shutil.which("pdflatex") is None, reason="no pdflatex")
def test_to_pdf_leaves_nothing_beside_the_source(emacs, notes) -> None:
    before = sorted(p.name for p in notes.parent.iterdir())
    pdf = convert(emacs, str(notes), target="pdf")
    assert pdf.startswith(b"%PDF")
    assert sorted(p.name for p in notes.parent.iterdir()) == before


@pytest.mark.parametrize("name", ["man", "roff", "troff", "nroff"])
def test_the_roff_names_are_ox_man(emacs, notes, name) -> None:
    out = convert(emacs, str(notes), target=name).decode()
    assert out.startswith('.TH "Notes"')
    assert '.SH "A heading"' in out
    assert ".TP" in out


def test_standard_input(emacs, notes) -> None:
    request = Request(inputs=("-",), target="man")
    out = run(plan(request, emacs_has=emacs.library_available), request, emacs=emacs, stdin=NOTES.encode())
    assert b".TH" in out


def test_a_function_beats_the_order(emacs, notes) -> None:
    out = convert(emacs, str(notes), function="org-html-export-as-html").decode()
    assert "<html" in out


def test_a_function_that_writes_a_file(emacs, notes) -> None:
    before = sorted(p.name for p in notes.parent.iterdir())
    out = convert(emacs, str(notes), function="org-latex-export-to-latex").decode()
    assert "\\documentclass" in out
    assert sorted(p.name for p in notes.parent.iterdir()) == before


def test_a_function_that_does_not_exist(emacs, notes) -> None:
    with pytest.raises(ConversionError, match="not a function"):
        convert(emacs, str(notes), function="no-such-function-anywhere")


def test_a_library_that_is_not_there(emacs, tmp_path) -> None:
    path = tmp_path / "a.org"
    path.write_text(NOTES)
    with pytest.raises(DaemonError, match="not available"):
        emacs.convert_export(path, "ox-no-such-thing", "nothing", tmp_path)


def test_man_page_round_trip(emacs, tmp_path) -> None:
    source = tmp_path / "demo.1"
    source.write_text(
        ".TH DEMO 1 2026-01-02 rel Manual\n"
        ".SH NAME\ndemo \\- a demonstration\n"
        ".SH OPTIONS\n.TP\n.B \\-h\nPrint help.\n.PP\nA \\fIparagraph\\fR with text.\n"
        ".SS Examples\n.nf\ndemo -h\n.fi\n",
        encoding="utf-8",
    )
    org = convert(emacs, str(source)).decode()
    org_file = tmp_path / "demo.org"
    org_file.write_text(org, encoding="utf-8")
    man = convert(emacs, str(org_file), target="man").decode()

    assert man.startswith('.TH "DEMO" "1" "2026-01-02" "rel" "Manual"')
    assert '.SH "NAME"' in man
    assert "demo - a demonstration" in man
    assert ".TP\n\\fB-h\\fP\nPrint help." in man
    assert "A \\fIparagraph\\fP with text." in man
    assert '.SS "Examples"' in man
    assert ".nf\ndemo -h" in man
