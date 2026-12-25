# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""``org log`` -- ``org list --long commits``, in the style of git log."""

from __future__ import annotations

from functools import partial
from typing import Any

import click

from .. import ui
from ..cli import Context, pass_context
from . import HELP
from .list import list_entries, listing_options


@click.command(context_settings=HELP)
@click.option("--oneline", is_flag=True, help="One compact line per entry.")
@listing_options
@pass_context
def log(ctx: Context, oneline: bool, **options: Any) -> None:
    """Show recent entries from the org-roam daily notes.

    This is `list --long commits`. Each top level heading in a daily note
    is one entry, newest first. Daily notes are read directly from disk, so
    this works whether or not the Emacs daemon happens to be running.

    An entry made by `commit` shows the user, host and directory it was
    written by and in. With --user, --host or --path only the entries that
    match all of those given are shown:

        org log --path . --children
    """
    list_entries(ctx, "commit", partial(ui.format_log, oneline=oneline), **options)
