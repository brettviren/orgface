# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Conversion by pandoc, the last resort when nothing better matches."""

from __future__ import annotations

import logging
import shutil
import subprocess
import tempfile
from collections.abc import Sequence
from pathlib import Path

log = logging.getLogger(__name__)

PROGRAM = "pandoc"


class PandocError(Exception):
    """pandoc is missing or could not do the conversion."""


def convert(
    inputs: Sequence[str],
    source: str,
    target: str,
    stdin: bytes | None = None,
    program: str = PROGRAM,
) -> bytes:
    """Convert INPUTS from SOURCE to TARGET, as pandoc names them.

    An input of ``-`` is STDIN.  pandoc is asked to write a file rather
    than to write to a pipe, since some of its formats -- ``docx``,
    ``pdf`` -- will not go to a terminal.
    """
    found = shutil.which(program)
    if found is None:
        raise PandocError(f"{program} is not installed, and nothing else can convert {source} to {target}")
    with tempfile.TemporaryDirectory(prefix="orgface-") as folder:
        out = Path(folder) / "output"
        argv = [found, "-f", source, "-t", target, "-o", str(out), *inputs]
        log.debug("running %s", " ".join(argv))
        try:
            done = subprocess.run(argv, input=stdin, capture_output=True, check=False)
        except OSError as exc:
            raise PandocError(f"could not run {program}: {exc}") from exc
        if done.returncode != 0:
            detail = done.stderr.decode("utf-8", "replace").strip()
            raise PandocError(f"{program} failed ({done.returncode}): {detail}")
        if done.stderr:
            log.warning("%s", done.stderr.decode("utf-8", "replace").strip())
        return out.read_bytes() if out.exists() else b""
