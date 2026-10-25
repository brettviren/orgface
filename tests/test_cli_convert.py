# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""``orgface convert`` end to end, for the ways that need no Emacs.

Emacs conversions are in test_convert_live.py.
"""

from __future__ import annotations

import shutil

import pytest

from orgface.cli import main

PAGE = r""".TH DEMO 1 "2026-01-02"
.SH NAME
demo \- a demonstration
.SH OPTIONS
.TP
.B \-h
Help.
"""

needs_pandoc = pytest.mark.skipif(shutil.which("pandoc") is None, reason="pandoc is not installed")


@pytest.fixture
def page(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "demo.1").write_text(PAGE, encoding="utf-8")
    return tmp_path / "demo.1"


class TestHelp:
    def test_no_arguments_is_help(self, runner) -> None:
        result = runner.invoke(main, ["convert"])
        assert result.exit_code == 0
        assert "Usage: main convert" in result.output
        assert "--emacs-function" in result.output

    @pytest.mark.parametrize("flag", ["-h", "--help"])
    def test_help_is_accepted_whatever_else_is_given(self, runner, flag) -> None:
        result = runner.invoke(main, ["convert", "x.org", "-t", "nonsense", flag])
        assert result.exit_code == 0
        assert "Usage:" in result.output

    def test_the_options_pandoc_has(self, runner) -> None:
        text = runner.invoke(main, ["convert", "-h"]).output
        for option in ("-f", "-r", "--from", "--read", "-t", "-w", "--to", "--write", "-o", "--output", "-E"):
            assert option in text

    def test_it_is_listed_with_the_other_commands(self, runner) -> None:
        assert "convert" in runner.invoke(main, ["-h"]).output


class TestSourcesStillWork:
    """The name is shared with the `convert` node of a source."""

    def test_list(self, runner) -> None:
        result = runner.invoke(main, ["convert", "--list"])
        assert result.exit_code == 0
        assert "indico" in result.output

    def test_list_says_who_converts_each_format(self, runner) -> None:
        output = runner.invoke(main, ["convert", "--list"]).output
        sources, formats = output.split("File formats", 1)
        assert "Source types" in sources and "indico" in sources
        rows = {line.strip().split("  ")[0]: line for line in formats.splitlines() if "->" in line}
        assert "direct" in rows["man (roff, troff, nroff) -> org"]
        assert "roff_to_org" in rows["man (roff, troff, nroff) -> org"]
        assert "emacs" in rows["org -> pdf"] and "org-latex-export-to-pdf" in rows["org -> pdf"]
        assert "org-export-as 'gfm" in rows["org -> markdown (gfm, md)"]
        assert "ox-man" in rows["org -> man (roff, troff, nroff)"]

    def test_list_points_at_pandoc_instead_of_copying_its_formats(self, runner) -> None:
        output = runner.invoke(main, ["convert", "--list"]).output
        assert "pandoc --list-input-formats" in output
        assert "pandoc --list-output-formats" in output
        assert "docx" not in output

    def test_a_source_has_its_own_help(self, runner) -> None:
        result = runner.invoke(main, ["convert", "indico", "-h"])
        assert result.exit_code == 0
        assert "Usage: main convert indico" in result.output


class TestDirect:
    def test_man_page_to_org_on_stdout(self, runner, page) -> None:
        result = runner.invoke(main, ["convert", str(page)])
        assert result.exit_code == 0, result.output
        assert result.output.startswith("#+title: DEMO\n")
        assert "- -h :: Help." in result.output

    def test_to_a_file(self, runner, page, tmp_path) -> None:
        result = runner.invoke(main, ["convert", str(page), "-o", "demo.org"])
        assert result.exit_code == 0, result.output
        assert result.output == ""
        assert "* NAME" in (tmp_path / "demo.org").read_text()

    def test_a_dash_output_is_stdout(self, runner, page) -> None:
        result = runner.invoke(main, ["convert", str(page), "-o", "-"])
        assert result.output.startswith("#+title: DEMO")

    def test_from_stdin(self, runner) -> None:
        result = runner.invoke(main, ["convert", "-f", "man"], input=PAGE)
        assert result.exit_code == 0, result.output
        assert "* NAME" in result.output

    def test_a_dash_is_stdin(self, runner) -> None:
        result = runner.invoke(main, ["convert", "-r", "roff", "-"], input=PAGE)
        assert result.exit_code == 0, result.output
        assert "* OPTIONS" in result.output

    def test_several_inputs_are_one_document(self, runner, page, tmp_path) -> None:
        (tmp_path / "more.1").write_text(".SH MORE\nText.\n", encoding="utf-8")
        result = runner.invoke(main, ["convert", str(page), str(tmp_path / "more.1")])
        assert result.exit_code == 0, result.output
        assert "* NAME" in result.output and "* MORE" in result.output

    @pytest.mark.parametrize("name", ["demo.man", "demo.roff", "demo.nroff", "demo.8", "demo.3p"])
    def test_the_extensions_of_man_pages(self, runner, tmp_path, name) -> None:
        path = tmp_path / name
        path.write_text(PAGE, encoding="utf-8")
        result = runner.invoke(main, ["convert", str(path)])
        assert result.exit_code == 0, result.output
        assert "#+title: DEMO" in result.output

    def test_latin1_pages_are_read(self, runner, tmp_path) -> None:
        path = tmp_path / "old.1"
        path.write_bytes(b".TH OLD 1\n.SH NAME\ncaf\xe9 \\- old\n")
        result = runner.invoke(main, ["convert", str(path)])
        assert "café" in result.output

    def test_mdoc_is_an_error(self, runner, tmp_path) -> None:
        path = tmp_path / "bsd.1"
        path.write_text(".Dd January 1, 2026\n.Dt BSD 1\n.Sh NAME\n.Nm bsd\n")
        result = runner.invoke(main, ["convert", str(path)])
        assert result.exit_code != 0
        assert "mdoc" in result.output


class TestErrors:
    def test_org_to_org(self, runner, tmp_path) -> None:
        (tmp_path / "a.org").write_text("* x\n")
        result = runner.invoke(main, ["convert", str(tmp_path / "a.org"), "-o", str(tmp_path / "b.org")])
        assert result.exit_code != 0
        assert "nothing to convert" in result.output
        assert not (tmp_path / "b.org").exists()

    def test_org_to_org_by_options(self, runner) -> None:
        result = runner.invoke(main, ["convert", "-f", "org", "-t", "org"], input="* x\n")
        assert result.exit_code != 0
        assert "nothing to convert" in result.output

    def test_no_formats_to_go_on(self, runner) -> None:
        result = runner.invoke(main, ["convert", "-"], input="text")
        assert result.exit_code != 0
        assert "cannot tell" in result.output

    def test_missing_input(self, runner, tmp_path) -> None:
        result = runner.invoke(main, ["convert", str(tmp_path / "none.1")])
        assert result.exit_code != 0
        assert "cannot read" in result.output

    def test_unwritable_output(self, runner, page, tmp_path) -> None:
        result = runner.invoke(main, ["convert", str(page), "-o", str(tmp_path / "no" / "such" / "x.org")])
        assert result.exit_code != 0
        assert "cannot write" in result.output


@needs_pandoc
class TestPandoc:
    def test_html_to_org(self, runner) -> None:
        result = runner.invoke(main, ["convert", "-f", "html"], input="<h1>Title</h1><p>A <b>bold</b> word.</p>")
        assert result.exit_code == 0, result.output
        assert "* Title" in result.output
        assert "*bold*" in result.output

    def test_extension_picks_the_format(self, runner, tmp_path) -> None:
        (tmp_path / "in.html").write_text("<h2>Sub</h2>")
        result = runner.invoke(main, ["convert", str(tmp_path / "in.html"), "-o", str(tmp_path / "out.org")])
        assert result.exit_code == 0, result.output
        assert (tmp_path / "out.org").read_text().startswith("** Sub")

    def test_markdown_in_is_github_flavoured(self, runner) -> None:
        result = runner.invoke(main, ["convert", "-f", "md"], input="~~gone~~ and | a | b |\n|--|--|\n| 1 | 2 |\n")
        assert result.exit_code == 0, result.output
        assert "+gone+" in result.output
        assert "| 1 | 2 |" in result.output

    def test_neither_side_org_warns_and_still_converts(self, runner) -> None:
        result = runner.invoke(main, ["convert", "-f", "html", "-t", "latex"], input="<h1>T</h1>")
        assert result.exit_code == 0, result.output
        assert "warning: neither" in result.stderr
        assert "\\section{T}" in result.stdout
        # The warning is not in the document.
        assert "warning" not in result.stdout

    def test_a_pandoc_failure_is_reported(self, runner) -> None:
        result = runner.invoke(main, ["convert", "-f", "html", "-t", "no-such-format"], input="x")
        assert result.exit_code != 0
        assert "pandoc failed" in result.output

    def test_binary_output(self, runner, tmp_path) -> None:
        out = tmp_path / "out.docx"
        result = runner.invoke(main, ["convert", "-f", "html", "-t", "docx", "-o", str(out)], input="<p>x</p>")
        assert result.exit_code == 0, result.output
        assert out.read_bytes()[:2] == b"PK"

    def test_binary_input(self, runner, tmp_path) -> None:
        docx = tmp_path / "in.docx"
        made = runner.invoke(main, ["convert", "-f", "html", "-t", "docx", "-o", str(docx)], input="<p>Hello docx</p>")
        assert made.exit_code == 0, made.output
        result = runner.invoke(main, ["convert", "-f", "docx", str(docx)])
        assert result.exit_code == 0, result.output
        assert "Hello docx" in result.output


def test_pandoc_missing_is_an_error(runner, monkeypatch) -> None:
    monkeypatch.setattr("orgface.conversion.pandoc.shutil.which", lambda _: None)
    result = runner.invoke(main, ["convert", "-f", "html"], input="<p>x</p>")
    assert result.exit_code != 0
    assert "pandoc is not installed" in result.output
