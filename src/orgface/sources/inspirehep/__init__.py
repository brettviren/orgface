# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""InspireHEP as a source: ``orgface slurp inspirehep`` and ``orgface orger inspirehep``.

Slurping needs nothing beyond the standard library: the client is in
:mod:`.client`.  Making org needs the ``inspirehep`` extra, orger with HPI.
See :mod:`.core`.
"""

from .. import Source
from . import cli, core

SLURP = Source(
    kind="slurp",
    name="inspirehep",
    summary="One author's InspireHEP profile, papers, seminars and students",
    command=cli.slurp,
    settings=core.SLURP_SETTINGS,
)

ORGER = Source(
    kind="orger",
    name="inspirehep",
    summary="An author's InspireHEP data, as an org file",
    command=cli.orger,
    settings=core.ORGER_SETTINGS,
    requires=("orger", "my"),
    extra="inspirehep",
)

__all__ = ["ORGER", "SLURP"]
