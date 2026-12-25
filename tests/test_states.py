# SPDX-FileCopyrightText: 2026 Brett Viren
# SPDX-License-Identifier: GPL-3.0-or-later

"""Boolean expressions over headline states."""

import pytest

from orgface.states import StateError, parse

STATES = ["TODO", "NEXT", "DONE", None]


@pytest.mark.parametrize(
    "text,expected",
    [
        ("TODO", ["TODO"]),
        ("todo", ["TODO"]),
        ("TODO|NEXT", ["TODO", "NEXT"]),
        ("TODO,NEXT", ["TODO", "NEXT"]),
        ("TODO OR NEXT", ["TODO", "NEXT"]),
        ("!DONE", ["TODO", "NEXT", None]),
        ("not not DONE", ["DONE"]),
        ("!TODO & !DONE", ["NEXT", None]),
        ("not (TODO or DONE)", ["NEXT", None]),
        ("DONE or not TODO and not NEXT", ["DONE", None]),
        ("(TODO or NEXT) and not NEXT", ["TODO"]),
        ("NEXT or TODO and not NEXT", ["TODO", "NEXT"]),
        ("TODO and DONE", []),
    ],
)
def test_matches(text, expected):
    matcher = parse(text)
    assert [state for state in STATES if matcher(state)] == expected


@pytest.mark.parametrize(
    "text", ["", "  ", "TODO |", "| TODO", "not", "(TODO", "TODO)", "()", "TODO DONE"]
)
def test_nonsense_is_refused(text):
    with pytest.raises(StateError, match="bad state expression"):
        parse(text)
