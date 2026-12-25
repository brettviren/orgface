# SPDX-FileCopyrightText: 2026 Brett Viren
# SPDX-License-Identifier: GPL-3.0-or-later

"""Boolean expressions over the state of a headline, such as ``TODO or NEXT``.

From loosest to tightest binding the operators are ``or``, also spelled ``|``
or ``,``; ``and``, also ``&``; and ``not``, also ``!``.  Parentheses group.
Anything else is a state, as org lets people define their own.  Case does not
matter, in states or operators.
"""

from __future__ import annotations

import re
from collections.abc import Callable

#: Says whether a state, None for a headline without one, is wanted.
Matcher = Callable[["str | None"], bool]

_TOKEN_RE = re.compile(r"[|,&!()]|[^\s|,&!()]+")
_SYMBOLS = {"|": "or", ",": "or", "&": "and", "!": "not"}
_OPERATORS = {"or", "and", "not", "(", ")"}


class StateError(Exception):
    """An expression that cannot be understood."""


def parse(text: str) -> Matcher:
    """The matcher that the expression TEXT describes."""
    words = (word.casefold() for word in _TOKEN_RE.findall(text))
    tokens = [_SYMBOLS.get(word, word) for word in words]

    def fail(problem: str) -> StateError:
        return StateError(f"bad state expression {text!r}: {problem}")

    def accept(token: str) -> bool:
        if tokens and tokens[0] == token:
            tokens.pop(0)
            return True
        return False

    def either() -> Matcher:
        terms = [both()]
        while accept("or"):
            terms.append(both())
        return lambda state: any(term(state) for term in terms)

    def both() -> Matcher:
        terms = [single()]
        while accept("and"):
            terms.append(single())
        return lambda state: all(term(state) for term in terms)

    def single() -> Matcher:
        if accept("not"):
            negated = single()
            return lambda state: not negated(state)
        if accept("("):
            inner = either()
            if not accept(")"):
                raise fail("missing ')'")
            return inner
        if not tokens or tokens[0] in _OPERATORS:
            found = f"before {tokens[0]!r}" if tokens else "at the end"
            raise fail(f"a state is missing {found}")
        wanted = tokens.pop(0)
        return lambda state: state is not None and state.casefold() == wanted

    matcher = either()
    if tokens:
        raise fail(f"unexpected {tokens[0]!r}")
    return matcher
