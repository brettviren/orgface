# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Reading man page source as org that ox-man exports."""

from __future__ import annotations

import pytest

from orgface.conversion.roff import RoffError, roff_to_org, split_arguments, unescape


def org(*lines: str) -> str:
    """The org of a page made of LINES under a .TH."""
    return roff_to_org("\n".join([".TH PAGE 1 2026-01-02 rel Manual", *lines]))


def body(text: str) -> str:
    """The org after its header."""
    return text.split("\n\n", 1)[1].strip("\n")


class TestHeader:
    def test_th_becomes_keywords(self) -> None:
        text = org(".SH NAME", "page \\- a page")
        head = text.split("\n\n")[0].splitlines()
        assert head[0] == "#+title: PAGE"
        assert head[1] == "#+date: 2026-01-02"
        assert head[2] == '#+man_class_options: :section-id "1" :release "rel" :header "Manual"'

    def test_org_does_not_meddle_with_the_page(self) -> None:
        # a_b would be a subscript, and -- an en dash, and num would number
        # the headlines.
        assert "#+options: toc:nil num:nil ^:nil -:nil" in org()

    def test_the_th_may_be_short(self) -> None:
        text = roff_to_org(".TH foo 8\n.SH NAME\nfoo")
        assert '#+man_class_options: :section-id "8"' in text
        assert "#+date" not in text


class TestStructure:
    def test_sections_are_headlines(self) -> None:
        text = body(org(".SH NAME", "x", ".SS Sub section", "y", '.SH "SEE ALSO"', "z"))
        assert text.splitlines()[0] == "* NAME"
        assert "** Sub section" in text
        assert "* SEE ALSO" in text

    def test_a_heading_may_be_on_the_next_line(self) -> None:
        assert body(org(".SH", "NAME", "x")).startswith("* NAME")

    def test_paragraph_lines_are_joined(self) -> None:
        text = body(org(".SH A", "one", "two", ".PP", "three"))
        assert "one two" in text
        assert text.endswith("three")

    def test_a_blank_line_ends_a_paragraph(self) -> None:
        assert "one\n\ntwo" in body(org(".SH A", "one", "", "two"))

    def test_break(self) -> None:
        assert "one \\\\\ntwo" in body(org(".SH A", "one", ".br", "two"))

    def test_long_paragraphs_wrap_without_starting_a_list(self) -> None:
        words = ["word"] * 30 + ["-", "dash", "and", "+", "plus"]
        text = org(".SH A", " ".join(words))
        lines = body(text).splitlines()[1:]
        assert len(lines) > 1
        assert not any(line.startswith(("-", "+", "*")) for line in lines)

    def test_comments_and_layout_requests_are_dropped(self) -> None:
        text = body(org('.\\" a comment', ".SH A", ".nh", ".ad l", "text \\\" trailing", ".sp", ".ne 3"))
        assert text == "* A\n\ntext"

    def test_macros_defined_here_are_skipped(self) -> None:
        text = body(org(".de XX", "ignored", "..", ".SH A", ".ig", "hidden", "..", "shown"))
        assert "ignored" not in text and "hidden" not in text
        assert "shown" in text

    def test_conditionals_follow_nroff(self) -> None:
        text = body(
            org(
                ".SH A",
                ".if n nroff-only",
                ".if t troff-only",
                ".ie \\n(.g groff-yes",
                ".el groff-no",
            )
        )
        assert "nroff-only" in text
        assert "troff-only" not in text
        assert "groff-yes" in text
        assert "groff-no" not in text

    def test_a_block_conditional_that_is_false_is_skipped(self) -> None:
        text = body(org(".SH A", ".if t \\{\\", "hidden", ".\\}", "shown"))
        assert "hidden" not in text and "shown" in text


class TestFonts:
    def test_escapes(self) -> None:
        text = body(org(".SH A", "a \\fBbold\\fR b \\fIital\\fP c \\f(CWcode\\fR d"))
        assert "a *bold* b /ital/ c ~code~ d" in text

    def test_macros(self) -> None:
        text = body(org(".SH A", ".B bold words", ".I italic", ".SM small"))
        assert "*bold words* /italic/ small" in text

    def test_macro_alone_applies_to_the_next_line(self) -> None:
        assert "*next line*" in body(org(".SH A", ".B", "next line"))

    def test_alternating_macros_join_their_arguments(self) -> None:
        # `.BR foo (1)` is `foo(1)` with only foo bold.  Org can't mark that
        # up exactly, so the word takes the style.
        text = body(org(".SH A", ".BR foo (1),", ".BI -o file"))
        assert "*foo(1)*," in text
        assert "*-o* /file/" not in text  # joined, since there is no space between
        assert "*-ofile*" in text

    def test_exact_emphasis_is_kept_exact(self) -> None:
        assert "*bold*, then /italic/." in body(org(".SH A", "\\fBbold\\fR, then \\fIitalic\\fR."))

    def test_bold_followed_by_a_bracket_takes_the_word(self) -> None:
        assert "*page(1)*" in body(org(".SH A", "\\fBpage\\fR(1)"))

    def test_font_persists_across_lines_until_reset(self) -> None:
        text = body(org(".SH A", "\\fBone", "two\\fR three"))
        assert "*one two* three" in text

    def test_font_resets_at_a_paragraph(self) -> None:
        text = body(org(".SH A", "\\fBone", ".PP", "two"))
        assert "\n\ntwo" in text


class TestEscapes:
    @pytest.mark.parametrize(
        "source, expected",
        [
            ("a\\-b", "a-b"),
            ("\\(em", "—"),
            ("\\(bu", "•"),
            ("\\[lq]x\\[rq]", "“x”"),
            ("\\*(lq\\*(rq", "“”"),
            ("\\[u00E9]", "é"),
            ("a\\&.b", "a.b"),
            ("a\\ b", "a b"),
            ("\\e", "\\"),
            ("\\\\", "\\"),
            ("x\\s-1y\\s0", "xy"),
            ("x\\h'3'y", "xy"),
            ("x\\n(.gy", "xy"),
            ("\\(zz", ""),
        ],
    )
    def test_unescape(self, source, expected) -> None:
        runs, _ = unescape(source)
        assert "".join(run.text for run in runs) == expected

    def test_defined_strings(self) -> None:
        assert "by Ex" in body(org(".ds Me Ex", ".SH A", "by \\*(Me"))

    def test_split_arguments(self) -> None:
        assert split_arguments('a "b c" d\\ e ""') == ["a", "b c", "d\\ e", ""]
        assert split_arguments('"say ""hi"""') == ['say "hi"']


class TestLists:
    def test_tp_is_a_definition(self) -> None:
        text = body(org(".SH A", ".TP", ".B \\-f", "Read a file.", ".TP", ".B \\-h", "Help."))
        assert text.splitlines()[2:] == ["- -f :: Read a file.", "- -h :: Help."]

    def test_tp_term_is_not_bolded_twice(self) -> None:
        # ox-man sets the term in bold, so it must not arrive bold.
        text = body(org(".SH A", ".TP", ".BR \\-f \", \" \\-\\-file", "Read."))
        assert "- -f, --file :: Read." in text

    def test_tp_term_keeps_italics(self) -> None:
        text = body(org(".SH A", ".TP", "\\fB\\-o\\fR \\fIfile\\fR", "Write."))
        assert "- -o /file/ :: Write." in text

    def test_tp_body_may_be_several_paragraphs(self) -> None:
        text = body(org(".SH A", ".TP", "term", "First.", ".IP", "Second."))
        assert text.splitlines()[2:] == ["- term :: First.", "", "  Second."]

    def test_pp_ends_a_list(self) -> None:
        text = body(org(".SH A", ".TP", "term", "In.", ".PP", "Out."))
        assert text.endswith("- term :: In.\n\nOut.")

    def test_tq_adds_a_term(self) -> None:
        text = body(org(".SH A", ".TP", "one", "Body.", ".TQ", "two"))
        assert "- one, two :: Body." in text

    def test_ip_bullets(self) -> None:
        text = body(org(".SH A", ".IP \\(bu 2", "first", ".IP \\(bu 2", "second"))
        assert text.splitlines()[2:] == ["- first", "- second"]

    def test_ip_numbers(self) -> None:
        text = body(org(".SH A", ".IP 1.", "first", ".IP 2.", "second"))
        assert text.splitlines()[2:] == ["1. first", "2. second"]

    def test_ip_other_tags_are_terms(self) -> None:
        assert "- (a) :: text" in body(org(".SH A", ".IP (a)", "text"))

    def test_nested_lists_with_rs(self) -> None:
        text = body(
            org(".SH A", ".IP \\(bu", "outer", ".RS", ".IP \\(bu", "inner", ".RE", ".IP \\(bu", "next")
        )
        assert text.splitlines()[2:] == ["- outer", "  - inner", "- next"]


class TestBlocks:
    def test_nf_is_an_example(self) -> None:
        text = body(org(".SH A", ".nf", "  indented", "  text", ".fi", "after"))
        assert "#+begin_example\n  indented\n  text\n#+end_example\n\nafter" in text

    def test_ex_is_an_example(self) -> None:
        assert "#+begin_example\ncode\n#+end_example" in body(org(".SH A", ".EX", "code", ".EE"))

    def test_fonts_in_an_example_are_plain(self) -> None:
        text = body(org(".SH A", ".nf", "\\fBbold\\fR text", ".B more", ".fi"))
        assert "#+begin_example\nbold text\nmore\n#+end_example" in text

    def test_example_lines_org_would_read_as_markup_are_protected(self) -> None:
        text = body(org(".SH A", ".nf", "* star", "#+keyword", ".fi"))
        assert ",* star\n,#+keyword" in text

    def test_rs_around_an_example_is_just_the_example(self) -> None:
        # How ox-man writes an example block.
        text = body(org(".SH A", ".RS", ".nf", "code", ".fi", ".RE"))
        assert "#+begin_example\ncode\n#+end_example" in text
        assert "begin_quote" not in text

    def test_rs_around_text_is_a_quote(self) -> None:
        text = body(org(".SH A", ".RS", "quoted", ".RE"))
        assert "#+begin_quote\nquoted\n#+end_quote" in text

    def test_unclosed_rs_is_closed(self) -> None:
        assert "#+end_quote" in body(org(".SH A", ".RS", "quoted"))

    def test_tables_are_kept_as_they_were(self) -> None:
        text = body(org(".SH A", ".TS", "l l.", "a\tb", ".TE"))
        assert "#+begin_example\nl l.\na\tb\n#+end_example" in text


class TestLinks:
    def test_ur(self) -> None:
        text = body(org(".SH A", "see", ".UR https://example.org", "the site", ".UE ."))
        assert "see [[https://example.org][the site]]." in text

    def test_mt(self) -> None:
        text = body(org(".SH A", ".MT me@example.org", "Me", ".ME"))
        assert "[[mailto:me@example.org][Me]]" in text

    def test_op(self) -> None:
        assert "*[-o* /file]/" in body(org(".SH A", ".OP \\-o file"))


class TestRefusals:
    def test_mdoc_is_refused_not_misread(self) -> None:
        with pytest.raises(RoffError, match="mdoc"):
            roff_to_org(".Dd January 1, 2026\n.Dt PAGE 1\n.Os\n.Sh NAME\n.Nm page\n")

    def test_nothing_in_nothing_out(self) -> None:
        assert roff_to_org("").strip().startswith("#+options")


def test_a_whole_page() -> None:
    source = r"""
.TH ORGFACE 1 "October 2026" "orgface 0.1" "User Commands"
.SH NAME
orgface \- do org things
.SH SYNOPSIS
.B orgface
[\fIoptions\fR] \fIcommand\fR
.SH DESCRIPTION
Does \fBorg\fR things\(emquickly.
.SS Options
.TP
.BR \-f ", " \-\-from " " \fIformat\fR
The format to read.
.SH "SEE ALSO"
.BR pandoc (1)
"""
    assert roff_to_org(source) == (
        "#+title: ORGFACE\n"
        "#+date: October 2026\n"
        '#+man_class_options: :section-id "1" :release "orgface 0.1" :header "User Commands"\n'
        "#+options: toc:nil num:nil ^:nil -:nil\n"
        "\n"
        "* NAME\n"
        "\n"
        "orgface - do org things\n"
        "\n"
        "* SYNOPSIS\n"
        "\n"
        "*orgface* /[options]/ /command/\n"
        "\n"
        "* DESCRIPTION\n"
        "\n"
        "Does *org* things—quickly.\n"
        "\n"
        "** Options\n"
        "\n"
        "- -f, --from /format/ :: The format to read.\n"
        "\n"
        "* SEE ALSO\n"
        "\n"
        "*pandoc(1)*\n"
    )
