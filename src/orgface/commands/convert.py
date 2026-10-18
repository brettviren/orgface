# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""``orgface convert`` -- make text of what a slurp kept that is not text."""

from __future__ import annotations

from .sourcegroup import SourceGroup


class Convert(SourceGroup):
    """Make text of what a SOURCE has kept that is not text.

    A slurp may keep files such as slides and papers.  Converting extracts
    their text into org files, so that they can be found by searching and
    linked to.  It reads what is already on this computer and fetches nothing;
    a file that has been converted is not converted again.

    Each source is configured in its own `[convert.SOURCE]` table of the
    config file; see `orgface config show`.
    """


convert = Convert("convert", name="convert", help=Convert.__doc__)
