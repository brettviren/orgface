# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Naming formats, and telling them from file names."""

from __future__ import annotations

import pytest

from orgface.conversion import formats


@pytest.mark.parametrize(
    "name, expected",
    [
        ("org", "org"),
        ("HTML", "html"),
        ("tex", "latex"),
        ("md", "markdown"),
        ("gfm", "markdown"),
        ("roff", "man"),
        ("troff", "man"),
        ("nroff", "man"),
        # Not ours, so pandoc's, and exactly as given.
        ("docx", "docx"),
        ("markdown+smart", "markdown+smart"),
        ("Markdown_Strict", "Markdown_Strict"),
    ],
)
def test_canonical_names(name, expected) -> None:
    assert formats.canonical(name) == expected


def test_markdown_is_github_flavoured_for_pandoc() -> None:
    assert formats.pandoc_name("markdown") == "gfm"
    assert formats.pandoc_name("md") == "gfm"
    assert formats.pandoc_name("rst") == "rst"


@pytest.mark.parametrize(
    "filename, expected",
    [
        ("notes.org", "org"),
        ("a/b/page.html", "html"),
        ("page.HTM", "html"),
        ("paper.tex", "latex"),
        ("paper.pdf", "pdf"),
        ("README.md", "markdown"),
        ("tool.man", "man"),
        ("tool.roff", "man"),
        ("tool.nroff", "man"),
        ("ls.1", "man"),
        ("printf.3p", "man"),
        ("dir.5", "man"),
        ("notes.txt", None),
        ("-", None),
        ("noextension", None),
        ("archive.tar.gz", None),
    ],
)
def test_format_from_filename(filename, expected) -> None:
    assert formats.from_filename(filename) == expected
