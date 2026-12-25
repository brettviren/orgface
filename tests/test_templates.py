# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Template selection and org-capture-safe filling."""

from __future__ import annotations

import pytest

from datetime import datetime

from orgface.dates import Moment
from orgface.templates import (
    ROUNDS,
    TODO,
    Template,
    TemplateError,
    backslashes,
    check_expandable,
    decorate,
    escape,
    fill,
    join_body,
    offered,
    parse_tags,
    parse_templates,
    resolve,
    select,
    selectable,
)

DAILY = Template("d", "default", "entry", "* %^{Title}\n%T\n%?")
STOCK = Template("s", "stock", "entry", "* %?")
DIRECTORY = Template("D", "directory", "entry", "* %^{Title}\n%?")


def test_parse_templates_reads_daemon_payload():
    parsed = parse_templates(
        [
            {
                "key": "d",
                "description": "default",
                "type": "entry",
                "body": "* %?",
                "body_kind": "string",
                "group": False,
            },
            {"key": "b", "description": "Bookmarks", "group": True},
        ]
    )
    assert [t.key for t in parsed] == ["d", "b"]
    assert parsed[1].group is True
    assert [t.key for t in selectable(parsed)] == ["d"]


class TestSelect:
    def test_default_is_first(self):
        assert select([DAILY, DIRECTORY], None) is DAILY

    def test_by_key(self):
        assert select([DAILY, DIRECTORY], "D") is DIRECTORY

    def test_by_index(self):
        assert select([DAILY, DIRECTORY], "1") is DIRECTORY

    def test_by_description(self):
        assert select([DAILY, DIRECTORY], "directory") is DIRECTORY

    def test_description_is_case_insensitive(self):
        assert select([DAILY, DIRECTORY], "DIRECTORY") is DIRECTORY

    def test_description_prefix(self):
        assert select([DAILY, DIRECTORY], "dir") is DIRECTORY

    def test_key_beats_index(self):
        """A template keyed "1" wins over the template at index 1."""
        numeric = Template("1", "numeric", "entry", "* %?")
        assert select([DAILY, DIRECTORY, numeric], "1") is numeric

    def test_groups_are_not_selectable(self):
        group = Template("b", "Bookmarks", group=True)
        assert select([group, DAILY], None) is DAILY
        with pytest.raises(TemplateError):
            select([group, DAILY], "b")

    def test_index_out_of_range(self):
        with pytest.raises(TemplateError, match="out of range"):
            select([DAILY], "7")

    def test_unknown_spec_lists_available(self):
        with pytest.raises(TemplateError, match="available templates"):
            select([DAILY], "nope")

    def test_ambiguous_prefix(self):
        a = Template("a", "daily plain", "entry", "* %?")
        b = Template("b", "daily fancy", "entry", "* %?")
        with pytest.raises(TemplateError, match="ambiguous"):
            select([a, b], "daily")

    def test_no_templates(self):
        with pytest.raises(TemplateError, match="no usable"):
            select([], None)


class TestBackslashes:
    """The escape arithmetic, verified against Emacs in test_emacs_live.py."""

    def test_one_round(self):
        """org-capture deletes (n+1)/2 of n backslashes, so 1 leaves 0."""
        assert backslashes(0, rounds=1) == 1
        assert backslashes(1, rounds=1) == 3

    def test_two_rounds(self):
        """org-roam fills the body, then org-capture fills it again."""
        assert backslashes(0, rounds=2) == 3
        assert backslashes(1, rounds=2) == 7

    def test_default_is_two_rounds(self):
        assert ROUNDS == 2
        assert backslashes(0) == backslashes(0, rounds=2)

    @pytest.mark.parametrize("rounds", [1, 2, 3])
    @pytest.mark.parametrize("literal", [0, 1, 2])
    def test_simulating_emacs_leaves_the_literal_run(self, literal, rounds):
        """Model org-capture-escaped-% and check the round trip."""
        count = backslashes(literal, rounds)
        for _ in range(rounds):
            assert count % 2 == 1, "must stay escaped at every pass"
            count -= (count + 1) // 2
        assert count == literal


class TestEscape:
    """Org escapes a placeholder with a preceding backslash, and only there."""

    @pytest.mark.parametrize(
        "text",
        [
            "%t",
            "%T",
            "%<%Y>",
            "%:link",
            "%(shell-command)",
            "%^{prompt}",
            "%[/etc/passwd]",
            r"%\1",
        ],
    )
    def test_placeholders_are_escaped(self, text):
        assert escape(text) == "\\\\\\" + text

    @pytest.mark.parametrize(
        "text",
        ["100% done", "50%", "a % b", "%%", "%?", "% ", "%z"],
    )
    def test_non_placeholders_are_left_alone(self, text):
        """A stray backslash would survive into the note, so add none."""
        assert escape(text) == text

    def test_existing_backslashes_are_grown(self):
        """One literal backslash before an escaped % needs 4*1+3 of them."""
        assert escape(r"\%t") == "\\" * 7 + "%t"

    def test_backslash_not_before_placeholder_untouched(self):
        assert escape(r"C:\path") == r"C:\path"


class TestCheckExpandable:
    """org-roam's ${...} has no escape, so it must be refused outright."""

    @pytest.mark.parametrize(
        "text", ["set ${CMAKE_PREFIX_PATH}", "${shell}", "a ${x=1} b"]
    )
    def test_refused(self, text):
        with pytest.raises(TemplateError, match="no escape available"):
            check_expandable(text)

    @pytest.mark.parametrize("text", ["$HOME", "${unclosed", "cost $5", "a } b"])
    def test_allowed(self, text):
        check_expandable(text)

    def test_names_the_offending_field(self):
        with pytest.raises(TemplateError, match="^body contains"):
            check_expandable("${x}", "body")

    def test_fill_refuses_in_title_and_body(self):
        with pytest.raises(TemplateError, match="^title contains"):
            fill(DAILY, "${x}", "")
        with pytest.raises(TemplateError, match="^body contains"):
            fill(DAILY, "ok", "${x}")


class TestFill:
    def test_prompt_takes_title_and_marker_precedes_body(self):
        filled = fill(DAILY, "Fixed the thing", "Took all day.")
        assert filled.text == "* Fixed the thing\n%T\n%?Took all day."
        assert filled.warnings == ()

    def test_template_without_prompt_leads_with_title(self):
        filled = fill(STOCK, "Fixed the thing", "Took all day.")
        assert filled.text == "* %?Fixed the thing\n\nTook all day."

    def test_title_only(self):
        assert fill(DAILY, "Just this", "").text == "* Just this\n%T\n%?"

    def test_user_percent_is_escaped(self):
        filled = fill(DAILY, "100% done", "Used %t of the budget")
        # "% d" is not a placeholder; "%t" is, and needs two rounds of escape.
        assert filled.text == (
            "* 100% done\n%T\n%?Used " + "\\" * 3 + "%t of the budget"
        )

    def test_extra_prompts_are_emptied_with_a_warning(self):
        template = Template("x", "extra", "entry", "* %^{Title}\n%^{Mood}\n%?")
        filled = fill(template, "Title", "Body")
        assert filled.text == "* Title\n\n%?Body"
        assert filled.warnings == ("left template prompt 'Mood' empty",)

    @pytest.mark.parametrize("escape_form", ["%^t", "%^{When}u", "%^{Prop}p"])
    def test_uninhabitable_interactive_escapes_are_refused(self, escape_form):
        template = Template("i", "interactive", "entry", f"* %^{{Title}}\n{escape_form}\n%?")
        with pytest.raises(TemplateError, match="interactive"):
            fill(template, "Title", "Body")

    def test_missing_marker_is_appended(self):
        template = Template("n", "no marker", "entry", "* Fixed")
        filled = fill(template, "Title", "Body")
        assert filled.text == "* Fixed\n%?Title\n\nBody"

    def test_nil_body_uses_org_type_default(self):
        template = Template("z", "empty", "entry", None, body_kind="nil")
        # org-capture-set-plist substitutes "* %?\n  %a" for entry.
        assert fill(template, "Title", "").text == "* %?Title\n  %a"

    def test_percent_question_in_title_warns(self):
        """Org's cursor search honours no escaping, so say so rather than lie."""
        filled = fill(DAILY, "what %? means", "Body")
        assert any("cursor marker" in w for w in filled.warnings)

    def test_percent_question_in_body_survives(self):
        """Our marker comes first, so Org consumes ours and the body is safe."""
        filled = fill(DAILY, "Title", "what %? means")
        assert filled.text.endswith("%?what %? means")
        assert filled.warnings == ()


class TestJoinBody:
    def test_paragraphs_are_blank_line_separated(self):
        assert join_body(["one", "two"]) == "one\n\ntwo"

    def test_empty_messages_are_dropped(self):
        assert join_body(["one", "  ", "two"]) == "one\n\ntwo"

    def test_no_messages(self):
        assert join_body([]) == ""


class TestTodoTemplate:
    def test_is_offered_after_the_users_own(self):
        assert offered([DAILY, DIRECTORY]) == [DAILY, DIRECTORY, TODO]

    @pytest.mark.parametrize("spec", ["todo", "2", "TODO", "todo headline"])
    def test_selectable(self, spec):
        assert select([DAILY, DIRECTORY], spec) is TODO

    def test_resolves_to_the_first_template_marked_todo(self):
        assert resolve([DIRECTORY, DAILY], "todo") == (DIRECTORY, True)

    def test_other_templates_are_not_todo(self):
        assert resolve([DAILY], "d") == (DAILY, False)
        assert resolve([DAILY], None) == (DAILY, False)

    def test_a_template_of_the_users_own_called_todo_wins(self):
        mine = Template("todo", "my todos", "entry", "* TODO %^{Title}\n%?")
        assert resolve([DAILY, mine], "todo") == (mine, False)

    def test_needs_a_template_to_decorate(self):
        with pytest.raises(TemplateError, match="no usable"):
            resolve([Template("b", "Bookmarks", group=True)], "todo")

    def test_is_listed_when_nothing_matches(self):
        with pytest.raises(TemplateError, match="todo"):
            select([DAILY], "nope")


class TestParseTags:
    @pytest.mark.parametrize(
        "values,expected",
        [
            (["work"], ["work"]),
            (["a,b"], ["a", "b"]),
            (["a:b"], ["a", "b"]),
            ([":a:b:"], ["a", "b"]),
            (["a", "b,c", "d:e"], ["a", "b", "c", "d", "e"]),
            (["a,b", "b,a"], ["a", "b"]),
            ([" a , b "], ["a", "b"]),
            ([",,", ""], []),
            ([], []),
            (["x_1@home#2"], ["x_1@home#2"]),
        ],
    )
    def test_accepted(self, values, expected):
        assert parse_tags(values) == expected

    @pytest.mark.parametrize("value", ["two words", "50%", "a-b", "a;b"])
    def test_rejected(self, value):
        with pytest.raises(TemplateError, match="cannot be a tag"):
            parse_tags([value])


FRIDAY = Moment(datetime(2026, 12, 4))


class TestDecorate:
    def test_nothing_asked_changes_nothing(self):
        assert decorate(DAILY) is DAILY

    def test_todo_keyword(self):
        assert decorate(DAILY, todo=True).body == "* TODO %^{Title}\n%T\n%?"

    def test_todo_keyword_is_not_doubled(self):
        template = Template("t", "t", "entry", "* TODO %^{Title}\n%?")
        assert decorate(template, todo=True).body == template.body

    def test_deadline_follows_the_headline(self):
        got = decorate(DAILY, todo=True, when=FRIDAY).body
        assert got == "* TODO %^{Title}\nDEADLINE: <2026-12-04 Fri>\n%T\n%?"

    def test_reference_date_without_todo_is_inactive(self):
        got = decorate(DAILY, when=FRIDAY).body
        assert got == "* %^{Title}\n[2026-12-04 Fri]\n%T\n%?"

    def test_tags_end_the_headline(self):
        got = decorate(DAILY, tags=["a", "b"]).body
        assert got == "* %^{Title} :a:b:\n%T\n%?"

    def test_tags_join_the_templates_own(self):
        template = Template("t", "t", "entry", "* %^{Title} :x:a:\n%?")
        assert decorate(template, tags=["a", "b"]).body == "* %^{Title} :x:a:b:\n%?"

    def test_everything_at_once(self):
        got = decorate(DAILY, todo=True, when=FRIDAY, tags=["w"]).body
        assert got == "* TODO %^{Title} :w:\nDEADLINE: <2026-12-04 Fri>\n%T\n%?"

    def test_only_the_first_headline_is_touched(self):
        template = Template("t", "t", "entry", "* %^{Title}\n** sub\n%?")
        assert decorate(template, todo=True).body == "* TODO %^{Title}\n** sub\n%?"

    def test_capture_point_on_the_headline_moves_below_it(self):
        """Org's own entry default, `* %?`, is what a bare setup uses."""
        template = Template("z", "empty", "entry", None, body_kind="nil")
        got = decorate(template, todo=True, when=FRIDAY, tags=["w"]).body
        assert got == (
            "* TODO %^{Title} :w:\nDEADLINE: <2026-12-04 Fri>\n%?\n  %a"
        )

    def test_capture_point_on_the_headline_beside_a_prompt_is_refused(self):
        template = Template("t", "t", "entry", "* %^{Title} %?")
        with pytest.raises(TemplateError, match="capture point"):
            decorate(template, todo=True)

    def test_no_headline_is_refused(self):
        item = Template("i", "item", "item", "- %?")
        with pytest.raises(TemplateError, match="no headline"):
            decorate(item, tags=["a"])

    def test_filled_result(self):
        got = fill(
            decorate(DAILY, todo=True, when=FRIDAY, tags=["w", "v"]),
            "Ship it",
            "Soon.",
        )
        assert got.text == (
            "* TODO Ship it :w:v:\nDEADLINE: <2026-12-04 Fri>\n%T\n%?Soon."
        )
        assert got.warnings == ()

    def test_filled_result_with_the_capture_point_moved(self):
        template = Template("z", "empty", "entry", None, body_kind="nil")
        got = fill(decorate(template, tags=["w"]), "Title", "Body")
        assert got.text == "* Title :w:\n%?Body\n  %a"

    def test_properties_follow_the_headline(self):
        got = decorate(DAILY, properties=[("HOST", "h")]).body
        assert got == "* %^{Title}\n:PROPERTIES:\n:HOST: h\n:END:\n%T\n%?"

    def test_properties_follow_planning_and_join_a_drawer(self):
        template = Template(
            "x", "x", "entry",
            "* %^{Title}\nSCHEDULED: %t\n:PROPERTIES:\n:Host: old\n:KIND: memo\n:END:\n%?",
        )  # fmt: skip
        got = decorate(template, todo=True, when=FRIDAY, properties=[("HOST", "h")])
        assert got.body == (
            "* TODO %^{Title}\nDEADLINE: <2026-12-04 Fri> SCHEDULED: %t\n"
            ":PROPERTIES:\n:KIND: memo\n:HOST: h\n:END:\n%?"
        )

    def test_a_reference_date_does_not_part_a_headline_from_its_drawer(self):
        template = Template("x", "x", "entry", "* %^{Title}\n:PROPERTIES:\n:A: b\n:END:\n%?")
        got = decorate(template, when=FRIDAY).body
        assert got == "* %^{Title}\n:PROPERTIES:\n:A: b\n:END:\n[2026-12-04 Fri]\n%?"

    def test_property_values_are_literal(self):
        got = decorate(DAILY, properties=[("DIRECTORY", "/100%t")]).body
        assert f":DIRECTORY: {escape('/100%t')}\n" in got

    @pytest.mark.parametrize("value", ["a\nb", "${title}"])
    def test_property_values_that_cannot_be_literal_are_refused(self, value):
        with pytest.raises(TemplateError):
            decorate(DAILY, properties=[("USER", value)])
