# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Indico as a source: ``orgface slurp indico`` and ``orgface orger indico``.

Slurping needs nothing beyond the standard library: the client is in
:mod:`.client`.  Making org needs the ``indico`` extra, orger with HPI.
See :mod:`.core` and :mod:`.selection`.
"""

from .. import Source
from . import cli, convert, core

SLURP = Source(
    kind="slurp",
    name="indico",
    summary="Parts of Indico sites: events, agendas and the files attached",
    command=cli.slurp,
    settings=core.SLURP_SETTINGS,
)

ORGER = Source(
    kind="orger",
    name="indico",
    summary="What was kept from Indico sites, as an org file",
    command=cli.orger,
    settings=core.ORGER_SETTINGS,
    requires=("orger", "my"),
    extra="indico",
)

CONVERT = Source(
    kind="convert",
    name="indico",
    summary="The text of the files downloaded from Indico sites, as org files",
    command=cli.convert,
    settings=convert.CONVERT_SETTINGS,
    requires=("orger", "my"),
    extra="indico",
)

__all__ = ["CONVERT", "ORGER", "SLURP"]
