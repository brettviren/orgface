# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Read man page source -- man macros and the roff under them -- as org.

The org that comes out follows what ``ox-man`` expects, so that exporting
it again gives back a man page equivalent to the one read:

- ``.TH`` becomes ``#+title:``, ``#+date:`` and a ``#+man_class_options:``
  carrying the section, release and header;
- ``.SH`` is a level one headline and ``.SS`` a level two;
- ``.TP`` and ``.IP`` are list items, a definition list when they have a
  term, which ``ox-man`` writes as ``.TP``;
- ``.nf``/``.fi`` and ``.EX``/``.EE`` are example blocks;
- ``.RS``/``.RE`` around anything else is a quote block;
- bold is ``*bold*``, italic ``/italic/`` and constant width ``~code~``.

This is not a roff.  It understands the macros that man pages are made of
and the escapes that are in them, and forgets the typesetting around those.
Requests that only affect layout are dropped, and so are macros it does not
know: what they would have done to the page is not something org can say.
BSD ``mdoc`` pages are a different macro set and are refused, not misread.

The reader works in two steps.  :func:`parse` turns the source into a short
list of blocks; :func:`render` writes them as org.  Neither knows about
files, so both can be tested on strings.
"""

from __future__ import annotations

import re
import textwrap
from dataclasses import dataclass, field


class RoffError(Exception):
    """The source cannot be read as man page source."""


# -- the characters ----------------------------------------------------------

#: ``\(xx`` and ``\[xxx]`` special characters, as text.
SPECIAL_CHARACTERS: dict[str, str] = {
    "em": "—", "en": "–", "hy": "-", "mi": "-", "minus": "-", "-": "-",
    "bu": "•", "dg": "†", "dd": "‡", "sq": "□",
    "aq": "'", "cq": "’", "oq": "‘", "lq": "“", "rq": "”",
    "Fo": "«", "Fc": "»", "dq": '"', "ha": "^", "ti": "~", "ga": "`",
    "a\"": "˝", "co": "©", "rg": "®", "tm": "™", "sc": "§",
    "ps": "¶", "de": "°", "+-": "±", "mu": "×", "di": "÷",
    "->": "→", "<-": "←", "<>": "↔", "=>": "⇒", "12": "½",
    "14": "¼", "34": "¾", "ba": "|", "bv": "|", "br": "|", "or": "|",
    "ru": "_", "ul": "_", "sl": "/", "rs": "\\", "ff": "ff", "fi": "fi", "fl": "fl",
    "Fi": "ffi", "Fl": "ffl", "ge": "≥", "le": "≤", "ne": "≠",
    "eq": "=", "pl": "+", "**": "*", "lB": "[", "rB": "]", "lC": "{", "rC": "}",
    "lA": "⟨", "rA": "⟩", "sh": "#", "at": "@", "Do": "$", "ct": "¢",
    "Eu": "€", "eu": "€", "Po": "£", "Ye": "¥", "pc": "·",
    "r!": "¡", "r?": "¿", "ao": "°", "AE": "Æ", "ae": "æ",
    "oe": "œ", "OE": "Œ", "ss": "ß", "*a": "α", "*b": "β",
    "*l": "λ", "*m": "μ", "*p": "π", "if": "∞", "pm": "±",
    "~=": "≅", "ap": "~", "sr": "√", "gr": "∇", "pd": "∂",
}

#: ``\*(xx`` strings the man macros define.
DEFINED_STRINGS: dict[str, str] = {
    "R": "®", "S": "", "Tm": "™", "lq": "“", "rq": "”",
    "(lq": "“", "(rq": "”", "(Tm": "™", "(R": "®",
}

# Fonts.  A style is what org can say about one: '' roman, 'b' bold,
# 'i' italic, 'c' constant width.
_FONT_STYLES = {
    "": "", "R": "", "1": "", "I": "i", "2": "i", "B": "b", "3": "b",
    "BI": "b", "4": "b", "C": "c", "CW": "c", "CR": "c", "CB": "c", "CI": "c",
}

#: Escapes taking an argument between delimiters, like ``\w'text'``.
_DELIMITED = set("whvxlLobBDHNXZC")


@dataclass
class Run:
    """A stretch of text in one style."""

    style: str
    text: str


@dataclass
class Heading:
    level: int
    text: str


@dataclass
class Para:
    runs: list[Run]


@dataclass
class Example:
    lines: list[str]


@dataclass
class Quote:
    blocks: list


@dataclass
class Item:
    """A list item; a definition if it has a TERM, else a bullet or a number."""

    kind: str  # 'bullet', 'number' or 'term'
    term: list[Run] = field(default_factory=list)
    number: int = 0
    blocks: list = field(default_factory=list)


@dataclass
class Document:
    title: str = ""
    section: str = ""
    date: str = ""
    release: str = ""
    header: str = ""
    blocks: list = field(default_factory=list)


# -- escapes -----------------------------------------------------------------

def _style(font: str) -> str:
    return _FONT_STYLES.get(font, "")


def _name(text: str, at: int) -> tuple[str, int]:
    """The name after an escape: ``x``, ``(xx`` or ``[xxx]``; and where it ends."""
    if at >= len(text):
        return "", at
    if text[at] == "(":
        return text[at + 1 : at + 3], at + 3
    if text[at] == "[":
        end = text.find("]", at)
        end = len(text) if end < 0 else end
        return text[at + 1 : end], end + 1
    return text[at], at + 1


def _special(name: str) -> str:
    if re.fullmatch(r"u[0-9A-Fa-f]{4,6}", name):
        return chr(int(name[1:], 16))
    return SPECIAL_CHARACTERS.get(name, "")


def unescape(
    text: str, font: str = "R", strings: dict[str, str] | None = None
) -> tuple[list[Run], str]:
    """Runs for TEXT, starting in FONT, and the font it ends in."""
    strings = strings or {}
    runs: list[Run] = []
    buf: list[str] = []
    previous = font

    def flush() -> None:
        if buf:
            runs.append(Run(_style(font), "".join(buf)))
            buf.clear()

    at = 0
    size = len(text)
    while at < size:
        char = text[at]
        at += 1
        if char != "\\":
            buf.append(char)
            continue
        if at >= size:
            break
        escape = text[at]
        at += 1
        if escape == "f":
            name, at = _name(text, at)
            flush()
            if name == "P":
                font, previous = previous, font
            else:
                font, previous = name, font
        elif escape == "(":
            buf.append(_special(text[at : at + 2]))
            at += 2
        elif escape == "[":
            name, at = _name(text, at - 1)
            buf.append(_special(name))
        elif escape == "*":
            name, at = _name(text, at)
            buf.append(strings.get(name, DEFINED_STRINGS.get(name, "")))
        elif escape in "ns":
            # A register or a size: neither has text.  A size may carry a
            # sign and digits, or be quoted or bracketed.
            if at < len(text) and text[at] in "+-":
                at += 1
            if at < len(text) and text[at] in "([":
                _, at = _name(text, at)
            else:
                start = at
                while at < size and text[at].isdigit() and at - start < 2:
                    at += 1
                if escape == "n" and at == start:
                    at += 1
        elif escape in _DELIMITED and at < size:
            end = text.find(text[at], at + 1)
            if escape == "N" and end > 0:
                buf.append(chr(int(text[at + 1 : end])) if text[at + 1 : end].isdigit() else "")
            elif escape == "C" and end > 0:
                buf.append(_special(text[at + 1 : end]))
            at = size if end < 0 else end + 1
        elif escape == "z":
            at += 1
        elif escape == "c":
            flush()
            runs.append(Run("continue", ""))
        elif escape == "e" or escape == "\\":
            buf.append("\\")
        elif escape in "&:%dur|^pa{}":
            continue
        elif escape in " ~0t":
            buf.append(" ")
        elif escape == "$":
            at += 1
        elif escape in "\"#":
            at = size
        elif escape == "-":
            buf.append("-")
        else:
            buf.append(escape)
    flush()
    return runs, font


# -- the macros --------------------------------------------------------------

#: Macros that write their arguments in alternating fonts, one per argument.
_ALTERNATING = {
    "B": "B", "I": "I", "SM": "R", "SB": "B",
    "BI": "BI", "BR": "BR", "IB": "IB", "IR": "IR", "RB": "RB", "RI": "RI",
}
_TWO_FONTS = {"BI", "BR", "IB", "IR", "RB", "RI"}

_BULLETS = {"•", "—", "–", "†", "*", "-", "o", "+", "□", "·"}

_MDOC = re.compile(r"^\.(Dd|Dt|Sh|Nm)\b", re.MULTILINE)

_NUMBER = re.compile(r"(\d+)[.)]")


def split_arguments(text: str) -> list[str]:
    """TEXT as a macro's arguments: words, or quoted phrases (``""`` is a quote)."""
    args: list[str] = []
    at = 0
    size = len(text)
    while at < size:
        while at < size and text[at] in " \t":
            at += 1
        if at >= size:
            break
        if text[at] == '"':
            at += 1
            word = []
            while at < size:
                if text[at] == '"':
                    if text[at : at + 2] == '""':
                        word.append('"')
                        at += 2
                        continue
                    at += 1
                    break
                word.append(text[at])
                at += 1
            args.append("".join(word))
        else:
            word = []
            while at < size and text[at] not in " \t":
                if text[at] == "\\" and at + 1 < size and text[at + 1] == " ":
                    word.append("\\ ")
                    at += 2
                    continue
                word.append(text[at])
                at += 1
            args.append("".join(word))
    return args


def _condition(cond: str) -> bool | None:
    """Whether a roff condition holds for nroff; None if it can't be said."""
    cond = cond.strip()
    negate = cond.startswith("!")
    cond = cond.lstrip("!")
    if cond in ("n", "\\n(.g", "\\n[.g]", "1"):
        value = True
    elif cond in ("t", "0", "v", "o", "e"):
        value = False
    else:
        return None
    return value != negate


def _plain(runs: list[Run]) -> str:
    return "".join(run.text for run in runs).strip()


class _Parser:
    """The state of a pass over the lines of one page."""

    def __init__(self) -> None:
        self.doc = Document()
        self.strings: dict[str, str] = {}
        #: Open scopes; the first is the page, each ``.RS`` adds one.
        self.scopes: list[_Scope] = [_Scope()]
        self.runs: list[Run] = []
        self.font = "R"
        self.literal: list[str] | None = None
        self.table: list[str] | None = None
        #: The item waiting for its term, which is the next line.
        self.awaiting: Item | None = None
        #: The state of an ``.ie`` for the ``.el`` that follows.
        self.last_condition: bool | None = None
        #: Where a ``.UR``/``.MT`` began, and what it links to.
        self.link: tuple[int, str] | None = None
        self.heading_level: int | None = None

    # blocks

    @property
    def scope(self) -> _Scope:
        return self.scopes[-1]

    def add(self, block) -> None:
        scope = self.scope
        (scope.item.blocks if scope.item else scope.blocks).append(block)

    def flush(self) -> None:
        """End the paragraph being collected."""
        runs = _tidy(self.runs)
        self.runs = []
        self.font = "R"
        self.awaiting = None
        self.link = None
        if runs:
            self.add(Para(runs))

    def close_item(self) -> None:
        self.scope.item = None

    def close_scopes(self, down_to: int = 1) -> None:
        while len(self.scopes) > down_to:
            self.end_indent()

    def end_indent(self) -> None:
        inner = self.scopes.pop()
        if not inner.blocks:
            return
        parent = self.scope
        if parent.item is not None:
            parent.item.blocks.extend(inner.blocks)
        elif len(inner.blocks) == 1 and isinstance(inner.blocks[0], Example):
            parent.blocks.append(inner.blocks[0])
        else:
            parent.blocks.append(Quote(inner.blocks))

    # text

    def text(self, line: str) -> None:
        # The break between lines is in the font the line began in.
        joint = _style(self.font)
        runs, self.font = unescape(line, self.font, self.strings)
        self.append(runs, joint)

    def append(self, runs: list[Run], joint: str = "") -> None:
        if self.awaiting is not None:
            item, self.awaiting = self.awaiting, None
            item.term = _tidy(runs)
            return
        if self.runs and self.runs[-1].style == "continue":
            self.runs.pop()
        elif self.runs:
            self.runs.append(Run(joint, " "))
        self.runs.extend(runs)

    # the macros

    def macro(self, name: str, args: list[str], rest: str) -> None:
        if name in _ALTERNATING:
            return self.fonts(name, args)
        handler = getattr(self, "m_" + name.replace("\\", ""), None)
        if handler is not None:
            return handler(args)
        # An unknown macro, or a layout request: nothing org can keep.

    def fonts(self, name: str, args: list[str]) -> None:
        sequence = _ALTERNATING[name]
        # BI, BR... give each argument the next font and join them without
        # a space; B, I, SM and SB take one font and read as words.
        alternating = name in _TWO_FONTS
        fonts = list(sequence) if alternating else [sequence[0]]
        runs: list[Run] = []
        for index, arg in enumerate(args):
            if index and not alternating:
                runs.append(Run(_style(fonts[0]), " "))
            runs.extend(unescape(arg, fonts[index % len(fonts)], self.strings)[0])
        if self.literal is not None:
            self.literal.append("".join(run.text for run in runs))
        elif not args:
            # Applies to the next line of text.
            self.font = fonts[0]
        else:
            self.append(runs)

    def m_TH(self, args: list[str]) -> None:
        args = [_plain(unescape(arg, strings=self.strings)[0]) for arg in args]
        args += [""] * (5 - len(args))
        (self.doc.title, self.doc.section, self.doc.date,
         self.doc.release, self.doc.header) = args[:5]

    def heading(self, level: int, args: list[str]) -> None:
        self.flush()
        self.close_scopes()
        self.close_item()
        if args:
            title = " ".join(_plain(unescape(arg, strings=self.strings)[0]) for arg in args)
            self.scope.blocks.append(Heading(level, title))
        else:
            self.heading_level = level

    def m_SH(self, args: list[str]) -> None:
        self.heading(1, args)

    def m_SS(self, args: list[str]) -> None:
        self.heading(2, args)

    def paragraph(self, args: list[str]) -> None:
        self.flush()
        self.close_item()

    m_PP = m_P = m_LP = m_HP = paragraph

    def m_sp(self, args: list[str]) -> None:
        if self.literal is not None:
            self.literal.append("")
        else:
            self.flush()

    def m_br(self, args: list[str]) -> None:
        if self.literal is None:
            self.runs.append(Run("break", ""))

    def m_TP(self, args: list[str]) -> None:
        self.flush()
        item = Item("term")
        self.scope.blocks.append(item)
        self.scope.item = item
        self.awaiting = item

    def m_TQ(self, args: list[str]) -> None:
        # Another term for the item before: one body, several terms.
        item = self.scope.item
        if item is None or item.kind != "term":
            return self.m_TP(args)
        self.flush()
        self.awaiting = _Extra(item)  # type: ignore[assignment]

    def m_IP(self, args: list[str]) -> None:
        self.flush()
        tag = _plain(unescape(args[0], strings=self.strings)[0]) if args else ""
        if not tag:
            # Another paragraph of the item before, if there is one.
            return
        number = _NUMBER.fullmatch(tag)
        if tag in _BULLETS:
            item = Item("bullet")
        elif number:
            item = Item("number", number=int(number.group(1)))
        else:
            item = Item("term", term=_tidy(unescape(args[0], strings=self.strings)[0]))
        self.scope.blocks.append(item)
        self.scope.item = item

    def m_RS(self, args: list[str]) -> None:
        self.flush()
        self.scopes.append(_Scope())

    def m_RE(self, args: list[str]) -> None:
        self.flush()
        if len(self.scopes) > 1:
            self.end_indent()

    def begin_literal(self, args: list[str]) -> None:
        self.flush()
        self.literal = []

    m_nf = m_EX = begin_literal

    def end_literal(self, args: list[str]) -> None:
        lines = self.literal or []
        self.literal = None
        while lines and not lines[0].strip():
            lines.pop(0)
        while lines and not lines[-1].strip():
            lines.pop()
        if lines:
            self.add(Example(lines))

    m_fi = m_EE = end_literal

    def m_TS(self, args: list[str]) -> None:
        # A table in tbl's own language, which is kept as it was written.
        self.flush()
        self.table = []

    def m_TE(self, args: list[str]) -> None:
        lines = self.table or []
        self.table = None
        if lines:
            self.add(Example(lines))

    def m_ds(self, args: list[str]) -> None:
        if args:
            value = " ".join(args[1:])
            self.strings[args[0]] = "".join(
                run.text for run in unescape(value, strings=self.strings)[0]
            )

    def start_link(self, prefix: str, args: list[str]) -> None:
        target = _plain(unescape(args[0], strings=self.strings)[0]) if args else ""
        self.link = (len(self.runs), prefix + target)

    def m_UR(self, args: list[str]) -> None:
        self.start_link("", args)

    def m_MT(self, args: list[str]) -> None:
        self.start_link("mailto:", args)

    def end_link(self, args: list[str]) -> None:
        if self.link is None:
            return
        start, target = self.link
        self.link = None
        label = _plain(self.runs[start:])
        del self.runs[start:]
        if self.runs and self.runs[-1].style != "continue":
            self.runs.append(Run("", " "))
        text = f"[[{target}][{label}]]" if label else f"[[{target}]]"
        if args:
            text += _plain(unescape(args[0], strings=self.strings)[0])
        self.runs.append(Run("", text))

    m_UE = m_ME = end_link

    def m_OP(self, args: list[str]) -> None:
        runs = [Run("", "["), Run("b", _plain(unescape(args[0], strings=self.strings)[0]) if args else "")]
        if len(args) > 1:
            runs += [Run("", " "), Run("i", _plain(unescape(args[1], strings=self.strings)[0]))]
        runs.append(Run("", "]"))
        self.append(runs)

    def m_SY(self, args: list[str]) -> None:
        self.flush()
        self.close_item()
        if args:
            self.append([Run("b", _plain(unescape(args[0], strings=self.strings)[0]))])

    def m_YS(self, args: list[str]) -> None:
        self.flush()


@dataclass
class _Scope:
    blocks: list = field(default_factory=list)
    item: Item | None = None


@dataclass
class _Extra:
    """A term to be added to an item that already has one."""

    item: Item

    @property
    def term(self) -> list[Run]:
        return self.item.term

    @term.setter
    def term(self, runs: list[Run]) -> None:
        self.item.term = [*self.item.term, Run("", ", "), *runs]


def _tidy(runs: list[Run]) -> list[Run]:
    """RUNS with neighbours in one style merged and spaces collapsed."""
    merged: list[Run] = []
    for run in runs:
        if run.style == "continue":
            continue
        text = run.text if run.style == "break" else re.sub(r"\s+", " ", run.text)
        if merged and merged[-1].style == run.style and run.style != "break":
            merged[-1].text += text
        elif text or run.style == "break":
            merged.append(Run(run.style, text))
    # Strip the paragraph, without disturbing the spaces within it.
    while merged and merged[0].style == "" and not merged[0].text.strip():
        merged.pop(0)
    while merged and merged[-1].style == "" and not merged[-1].text.strip():
        merged.pop()
    if merged and merged[0].style == "":
        merged[0].text = merged[0].text.lstrip()
    if merged and merged[-1].style == "":
        merged[-1].text = merged[-1].text.rstrip()
    return [run for run in merged if run.text or run.style == "break"]


def _skip_block(lines: list[str], at: int) -> int:
    """Where the block that starts at AT ends: past the line with only ``..``."""
    while at < len(lines):
        at += 1
        if at <= len(lines) and lines[at - 1].strip().startswith(".."):
            break
    return at


def parse(source: str) -> Document:
    """The page SOURCE is, as blocks."""
    if _MDOC.search(source):
        raise RoffError(
            "this page is written in mdoc macros, which are not understood; "
            "only man macros and plain roff are"
        )
    lines = _logical_lines(source)
    parser = _Parser()
    at = 0
    skipping_to_brace = False
    while at < len(lines):
        line = lines[at]
        at += 1
        if skipping_to_brace:
            if "\\}" in line:
                skipping_to_brace = False
            continue
        if parser.table is not None and not line.startswith((".TE", "'TE")):
            parser.table.append(line)
            continue
        if line.startswith((".", "'")):
            body = line[1:].lstrip()
            if body.startswith(('\\"', "\\#")) or not body:
                continue
            name, _, rest = body.partition(" ")
            name = name.split("\t")[0]
            if name in ("de", "am", "ig", "de1", "am1"):
                at = _skip_block(lines, at - 1)
                continue
            if name in ("if", "ie", "el"):
                at = _conditional(parser, name, rest, lines, at)
                if at < 0:
                    skipping_to_brace = True
                    at = -at
                continue
            _request(parser, name, rest)
            continue
        if parser.literal is not None:
            runs, parser.font = unescape(line, parser.font, parser.strings)
            parser.literal.append("".join(run.text for run in runs if run.style != "continue"))
        elif parser.heading_level is not None:
            level, parser.heading_level = parser.heading_level, None
            runs, _ = unescape(line, strings=parser.strings)
            parser.close_scopes()
            parser.close_item()
            parser.scope.blocks.append(Heading(level, _plain(runs)))
        elif not line.strip():
            parser.flush()
        else:
            parser.text(line)
    parser.flush()
    if parser.literal is not None:
        parser.end_literal([])
    parser.close_scopes()
    parser.doc.blocks = parser.scopes[0].blocks
    return parser.doc


def _request(parser: _Parser, name: str, rest: str) -> None:
    """Run one request or macro; the name is the first word of its line."""
    # `.B -o` has args; `.ds name value` wants the rest as it was written.
    if name == "ds":
        words = rest.split(None, 1)
        if words:
            value = words[1].lstrip('"') if len(words) > 1 else ""
            parser.strings[words[0]] = "".join(
                run.text for run in unescape(value, strings=parser.strings)[0]
            )
        return
    # A macro name may be glued to a comment: `.PP\" note`.
    name = name.split("\\")[0] or name
    parser.macro(name, split_arguments(rest), rest)


def _conditional(parser: _Parser, name: str, rest: str, lines: list[str], at: int) -> int:
    """Handle ``.if``, ``.ie`` and ``.el``; return the next line to read.

    A negative result means the lines up to a closing ``\\}`` are to be
    skipped, and carries the line to resume from (as its negative).
    """
    if name == "el":
        taken = None if parser.last_condition is None else not parser.last_condition
        body = rest.strip()
    else:
        match = re.match(r"\s*(!?(?:\\n\(\.g|\\n\[\.g\]|[ntvoe01]))\s+(.*)", rest)
        if match:
            taken, body = _condition(match.group(1)), match.group(2)
        else:
            taken, body = None, ""
        if name == "ie":
            parser.last_condition = taken
        else:
            parser.last_condition = None
    opens = body.startswith("\\{")
    if taken:
        body = body[2:].lstrip() if opens else body
        if body.startswith((".", "'")):
            inner = body[1:].lstrip()
            head, _, tail = inner.partition(" ")
            _request(parser, head, tail)
        elif body.strip():
            parser.text(body)
        return at
    if opens and "\\}" not in body:
        return -at
    return at


def _logical_lines(source: str) -> list[str]:
    """SOURCE as roff reads it: a backslash at the end joins two lines."""
    lines: list[str] = []
    pending = ""
    for line in source.replace("\r\n", "\n").split("\n"):
        joined = pending + line
        count = len(joined) - len(joined.rstrip("\\"))
        if count % 2 == 1:
            pending = joined[:-1]
            continue
        pending = ""
        lines.append(joined)
    if pending:
        lines.append(pending)
    return lines


# -- org ---------------------------------------------------------------------

# Where org will end an emphasis, and where it can start one.
_BEFORE = set(" \t-({'\"")
_AFTER = set(" \t-.,:!?;'\")}[\\")
_MARKER = {"b": "*", "i": "/", "c": "~"}
#: A wrapped line must not begin with what org would take for markup.
_DANGEROUS = re.compile(r"^([-+*#|:]|\d+[.)]$|\[\[)")


def _word_before(parts: list[Run], at: int) -> str:
    """Take the word that ends just before PARTS[AT] out of the parts before it."""
    taken = ""
    for index in range(at - 1, -1, -1):
        text = parts[index].text
        word = _tail(text)
        parts[index].text = text[: len(text) - len(word)]
        taken = word + taken
        if parts[index].text:
            break
    return taken


def _tail(text: str) -> str:
    """The characters at the end of TEXT after its last whitespace."""
    return re.split(r"\s", text)[-1]


def _word_after(parts: list[Run], at: int) -> str:
    """Take the word that begins just after PARTS[AT] out of the parts after it."""
    taken = ""
    for index in range(at + 1, len(parts)):
        text = parts[index].text
        word = re.split(r"\s", text, maxsplit=1)[0]
        parts[index].text = text[len(word) :]
        taken += word
        if parts[index].text:
            break
    return taken


def _before(parts: list[Run], at: int) -> str:
    """The character just before PARTS[AT]'s text, or '' at the start."""
    for index in range(at - 1, -1, -1):
        if parts[index].text:
            return parts[index].text[-1]
    return ""


def _after(parts: list[Run], at: int) -> str:
    """The character just after PARTS[AT]'s text, or '' at the end."""
    for index in range(at + 1, len(parts)):
        if parts[index].text:
            return parts[index].text[0]
    return ""


def emphasize(runs: list[Run]) -> str:
    """RUNS as one line of org text.

    Org marks emphasis only where a word boundary is on both sides, so
    ``\\fBfoo\\fR(1)`` -- bold up to the bracket, which is a perfectly good
    man page -- cannot be ``*foo*(1)``.  Where a style cannot be marked
    exactly, the word it touches takes it: ``*foo(1)*``.
    """
    parts = [Run(run.style, run.text) for run in runs if run.text]
    for at, run in enumerate(parts):
        if not run.style or not run.text.strip():
            continue
        if not run.text[0].isspace():
            previous = _before(parts, at)
            if previous and not previous.isspace() and previous not in _BEFORE:
                run.text = _word_before(parts, at) + run.text
        if not run.text[-1].isspace():
            following = _after(parts, at)
            if following and not following.isspace() and following not in _AFTER:
                run.text += _word_after(parts, at)
    out: list[str] = []
    for run in parts:
        core = run.text.strip()
        if not run.style or not core:
            out.append(run.text)
            continue
        lead = run.text[: len(run.text) - len(run.text.lstrip())]
        trail = run.text[len(run.text.rstrip()) :]
        # Punctuation that ends a phrase belongs outside the emphasis.
        inner = core.rstrip(",.;:!?")
        if not inner:
            out.append(run.text)
            continue
        marker = _MARKER[run.style]
        out.append(f"{lead}{marker}{inner}{marker}{core[len(inner):]}{trail}")
    return "".join(out)


def _wrap(text: str, width: int) -> list[str]:
    """TEXT in lines no longer than WIDTH, but never beginning with org syntax."""
    lines: list[str] = []
    current = ""
    for word in text.split(" "):
        if not current:
            current = word
        elif len(current) + 1 + len(word) > width and not _DANGEROUS.match(word):
            lines.append(current)
            current = word
        else:
            current += " " + word
    lines.append(current)
    return lines


def paragraph_lines(runs: list[Run], width: int) -> list[str]:
    """A paragraph as lines of org text; a roff ``.br`` becomes ``\\\\``."""
    chunks: list[list[Run]] = [[]]
    for run in runs:
        if run.style == "break":
            chunks.append([])
        else:
            chunks[-1].append(run)
    lines: list[str] = []
    for index, chunk in enumerate(chunks):
        chunk = _tidy(chunk)
        wrapped = _wrap(emphasize(chunk), width) if chunk else []
        if index < len(chunks) - 1 and wrapped:
            wrapped[-1] += " \\\\"
        lines.extend(wrapped)
    return lines


def _example_lines(lines: list[str]) -> list[str]:
    """Lines of an example block, protecting what org would read as markup."""
    return [f",{line}" if re.match(r"\s*(\*|#\+)", line) else line for line in lines]


def _blocks(blocks: list, width: int) -> list[str]:
    """BLOCKS as org lines, a blank line between each."""
    out: list[str] = []
    items = False
    for block in blocks:
        chunk = _block(block, width)
        if not chunk:
            continue
        if out and not (items and isinstance(block, Item)):
            out.append("")
        out.extend(chunk)
        items = isinstance(block, Item)
    return out


def _block(block, width: int) -> list[str]:
    if isinstance(block, Heading):
        return [f"{'*' * block.level} {block.text}"]
    if isinstance(block, Para):
        return paragraph_lines(block.runs, width)
    if isinstance(block, Example):
        return ["#+begin_example", *_example_lines(block.lines), "#+end_example"]
    if isinstance(block, Quote):
        return ["#+begin_quote", *_blocks(block.blocks, width), "#+end_quote"]
    if isinstance(block, Item):
        return _item(block, width)
    raise TypeError(block)


def _item(item: Item, width: int) -> list[str]:
    if item.kind == "bullet":
        marker = "- "
    elif item.kind == "number":
        marker = f"{item.number}. "
    else:
        # ox-man sets a term in bold itself, so bold of ours would double it.
        plain = [Run("" if run.style == "b" else run.style, run.text) for run in item.term]
        term = emphasize(_tidy(plain)).replace(" :: ", " : : ")
        marker = f"- {term} :: " if term else "- "
    indent = " " * (len(marker) if item.kind == "number" else 2)
    inner = max(width - len(indent), 20)
    first = item.blocks[0] if item.blocks else None
    if isinstance(first, Para):
        lines = paragraph_lines(first.runs, inner) or [""]
        head, rest = marker + lines[0], lines[1:]
        more = _blocks(item.blocks[1:], inner)
        if more:
            # A list of its own follows the text without a gap.
            gap = [] if isinstance(item.blocks[1], Item) else [""]
            rest = [*rest, *gap, *more]
    else:
        head, rest = marker.rstrip(), _blocks(item.blocks, inner)
    return [head, *(f"{indent}{line}" if line else "" for line in rest)]


def render(doc: Document, width: int = 78) -> str:
    """DOC as org text that ``ox-man`` exports."""
    head: list[str] = []
    if doc.title:
        head.append(f"#+title: {doc.title}")
    if doc.date:
        head.append(f"#+date: {doc.date}")
    options = []
    if doc.section:
        options.append(f':section-id "{doc.section}"')
    if doc.release:
        options.append(f':release "{doc.release}"')
    if doc.header:
        options.append(f':header "{doc.header}"')
    if options:
        head.append(f"#+man_class_options: {' '.join(options)}")
    # Org's own markup is off where it would meddle with a man page: a
    # subscript out of a_b, an en dash out of --, a table of contents.
    head.append("#+options: toc:nil num:nil ^:nil -:nil")
    body = _blocks(doc.blocks, width)
    return "\n".join([*head, "", *body]).rstrip("\n") + "\n"


def roff_to_org(source: str) -> str:
    """Man page SOURCE, as org that ``ox-man`` will export."""
    return render(parse(source))
