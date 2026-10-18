# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Making org with orger from data read through HPI.

Every ``orger`` source does the same thing: find HPI's configuration, load
an orger ``Mirror`` module, and run it as ``python -m orger.modules.NAME``
would.  Nothing here needs orger or HPI until it is asked to use them, so a
source can be imported to find out whether they are missing.
"""

from __future__ import annotations

import importlib
import logging
import os
import sys
from argparse import Namespace
from pathlib import Path
from typing import Any

from . import xdgpaths
from .config import parse_bool, parse_path, parse_str
from .sources import setting

log = logging.getLogger(__name__)


class OrgerError(Exception):
    """Something the user can act on went wrong making org."""


#: The styles orger can give timestamps.
TIMESTAMPS = ("inactive", "active", "plain", "none")


def orger_settings(source: str, default_output: str) -> tuple:
    """The settings every ``orger`` source has, built with ``sources.setting``."""
    return (
        setting(
            "orger", source, "output", None, parse_path,
            f"The org file to write; '{default_output}' in the current directory when unset.",
        ),
        setting(
            "orger", source, "pandoc", True, parse_bool,
            "Convert bodies to org with pandoc; nicer, but slow for a lot of text.",
        ),
        setting(
            "orger", source, "timestamps", "inactive", parse_str,
            f"Timestamp style, one of: {', '.join(TIMESTAMPS)}.",
        ),
        setting(
            "orger", source, "hpi_config", None, parse_path,
            "HPI's config directory, the one holding my/config; $MY_CONFIG or ~/.config/my when unset.",
        ),
    )


def hpi_config_directory(configured: Path | None) -> Path | None:
    """The directory holding HPI's ``my/config``, if there is one.

    HPI looks for it in ``$MY_CONFIG``, else ``~/.config/my``.  Modules of
    the ``my`` package found there, such as a replacement for
    ``my.github.all``, take precedence over HPI's own only when that
    directory is searched first, which HPI itself does too late.
    """
    if configured is not None:
        directory = configured
    elif os.environ.get("MY_CONFIG"):
        directory = Path(os.environ["MY_CONFIG"]).expanduser()
    else:
        directory = xdgpaths.config_home() / "my"
    return directory if (directory / "my").is_dir() else None


def prepare(hpi_config: Path | None) -> None:
    """Make HPI's own configuration directory the first place its modules are looked for."""
    directory = hpi_config_directory(hpi_config)
    if directory is not None and str(directory) not in sys.path:
        log.debug("searching %s for HPI modules first", directory)
        sys.path.insert(0, str(directory))


def render_mirror(
    module: str,
    view: str,
    *,
    to: Path | None,
    stdout: bool,
    pandoc: bool,
    timestamps: str,
    hpi_config: Path | None,
    default_output: str,
    arguments: dict[str, Any] | None = None,
) -> Path | None:
    """Run the orger ``Mirror`` (or ``Tree``) class ``view`` of module ``orger.modules.MODULE``.

    ``arguments`` are more for the view to find in ``self.args``.  Returns the
    file or directory written, or None if it went to the standard output.
    """
    if timestamps not in TIMESTAMPS:
        raise OrgerError(f"timestamps: {timestamps!r} is not one of {', '.join(TIMESTAMPS)}")
    prepare(hpi_config)

    try:
        mirror = getattr(importlib.import_module(f"orger.modules.{module}"), view)
    except (ImportError, AttributeError) as exc:
        raise OrgerError(f"orger.modules.{module}.{view}: {exc}") from exc

    instance = mirror(cmdline_args=Namespace(pandoc=pandoc, timestamps=timestamps, **(arguments or {})))
    instance.main_common()
    target = to or Path(default_output)
    try:
        instance._run(to=target, stdout=stdout)
    except OSError as exc:
        raise OrgerError(f"{target}: {exc.strerror or exc}") from exc
    return None if stdout else target
