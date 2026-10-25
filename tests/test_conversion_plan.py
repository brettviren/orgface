# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Deciding how a conversion is done, without doing it."""

from __future__ import annotations

import pytest

from orgface.conversion import ConversionError, Request, plan
from orgface.conversion.engine import resolve_formats


def asked(*inputs, **kwargs) -> Request:
    return Request(inputs=tuple(inputs), **kwargs)


class TestFormats:
    def test_from_the_extensions(self) -> None:
        assert resolve_formats(asked("a.org", output="a.html")) == ("org", "html")
        assert resolve_formats(asked("a.1", output="a.org")) == ("man", "org")

    def test_options_beat_extensions(self) -> None:
        got = resolve_formats(asked("a.txt", output="b.html", source="org", target="latex"))
        assert got == ("org", "latex")

    def test_read_and_write_are_names_for_from_and_to(self) -> None:
        # The CLI gives both spellings to one option; here, the names it passes on.
        assert resolve_formats(asked("-", source="tex", target="org")) == ("latex", "org")

    def test_only_a_non_org_target_means_the_source_is_org(self) -> None:
        assert resolve_formats(asked("-", target="html")) == ("org", "html")
        assert resolve_formats(asked("notes.txt", output="out.pdf")) == ("org", "pdf")

    def test_only_a_non_org_source_means_the_target_is_org(self) -> None:
        assert resolve_formats(asked("-", source="html")) == ("html", "org")
        assert resolve_formats(asked("page.1")) == ("man", "org")

    def test_a_lone_org_side_is_not_enough(self) -> None:
        with pytest.raises(ConversionError, match="format of the output"):
            resolve_formats(asked("a.org"))
        with pytest.raises(ConversionError, match="format of the input"):
            resolve_formats(asked("-", target="org"))

    def test_nothing_known_is_not_guessed(self) -> None:
        with pytest.raises(ConversionError, match="cannot tell"):
            resolve_formats(asked("-"))

    def test_inputs_must_agree(self) -> None:
        with pytest.raises(ConversionError, match="different formats"):
            resolve_formats(asked("a.org", "b.html", target="latex"))

    def test_a_function_exports_org(self) -> None:
        assert resolve_formats(asked("a.org", function="f")) == ("org", "f")
        assert resolve_formats(asked("a.org", target="html", function="f")) == ("org", "html")
        with pytest.raises(ConversionError, match="exports org"):
            resolve_formats(asked("a.html", source="html", function="f"))


class TestWay:
    def test_org_to_org_is_an_error(self) -> None:
        with pytest.raises(ConversionError, match="nothing to convert"):
            plan(asked("a.org", output="b.org"))
        with pytest.raises(ConversionError, match="nothing to convert"):
            plan(asked("-", source="org", target="org"))

    def test_direct_comes_first(self) -> None:
        chosen = plan(asked("ls.1"))
        assert (chosen.way, chosen.source, chosen.target) == ("direct", "man", "org")
        assert chosen.warnings == ()

    def test_emacs_for_what_it_writes_well(self) -> None:
        for target in ("html", "latex", "pdf", "markdown", "man", "roff", "gfm", "md"):
            chosen = plan(asked("a.org", target=target), emacs_has=lambda _: True)
            assert chosen.way == "emacs", target

    def test_the_library_is_what_makes_it_emacs(self) -> None:
        wanted = []

        def has(library):
            wanted.append(library)
            return True

        assert plan(asked("a.org", target="markdown"), emacs_has=has).detail == "ox-gfm"
        assert plan(asked("a.org", target="roff"), emacs_has=has).detail == "ox-man"
        assert wanted == ["ox-gfm", "ox-man"]

    def test_a_missing_library_defers_to_pandoc_with_a_warning(self) -> None:
        chosen = plan(asked("a.org", target="markdown"), emacs_has=lambda _: False)
        assert chosen.way == "pandoc"
        assert any("ox-gfm" in warning for warning in chosen.warnings)

    def test_pandoc_for_the_rest(self) -> None:
        for target in ("docx", "rst", "epub"):
            chosen = plan(asked("a.org", target=target), emacs_has=lambda _: True)
            assert chosen.way == "pandoc"
            assert chosen.warnings == ()
        assert plan(asked("-", source="docx")).way == "pandoc"

    def test_emacs_is_not_asked_when_it_cannot_matter(self) -> None:
        def never(_):
            raise AssertionError("started Emacs for nothing")

        plan(asked("a.1"), emacs_has=never)
        plan(asked("-", source="docx"), emacs_has=never)
        plan(asked("a.org", target="docx"), emacs_has=never)

    def test_neither_side_org_warns_and_defers_to_pandoc(self) -> None:
        chosen = plan(asked("a.html", output="a.tex"))
        assert chosen.way == "pandoc"
        assert len(chosen.warnings) == 1
        assert "neither" in chosen.warnings[0]

    def test_man_to_something_else_is_not_org_so_pandoc(self) -> None:
        assert plan(asked("a.1", target="html")).way == "pandoc"

    def test_a_function_beats_everything(self) -> None:
        chosen = plan(asked("a.org", function="org-html-export-as-html"))
        assert (chosen.way, chosen.detail) == ("emacs", "org-html-export-as-html")
        chosen = plan(asked("a.org", target="markdown", function="mine"))
        assert (chosen.way, chosen.detail) == ("emacs", "mine")
