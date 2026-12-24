# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""``orgface run`` -- run slurp and orger jobs as a graph, from cron."""

from __future__ import annotations

import logging
from dataclasses import replace

import click

from ..cli import Context, pass_context
from ..completers import complete_run_node
from ..config import ConfigError, parse_duration
from ..jobs import lock, report, runner
from . import HELP

log = logging.getLogger(__name__)

#: The exit status when another run holds the lock; sysexits' EX_TEMPFAIL.
LOCKED = 75


@click.command(context_settings=HELP, no_args_is_help=True)
@click.argument("nodes", nargs=-1, metavar="[NODE]...", shell_complete=complete_run_node)
@click.option("--all", "everything", is_flag=True, help="Run every node.")
@click.option("-n", "--dry-run", is_flag=True, help="Show what would run, and in what order.")
@click.option("--status", is_flag=True, help="Show how the last run went; run nothing.")
@click.option(
    "-j", "--parallel", type=click.IntRange(min=1), metavar="N",
    help="Nodes that may run at once.  Default: [run] parallel.",
)
@click.option(
    "--timeout", metavar="DURATION",
    help="Longest a node may take, e.g. 10m or 'never'.  Default: [run] timeout.",
)
@click.option(
    "--deadline", metavar="DURATION",
    help="Longest the whole run may take.  Default: [run] deadline.",
)
@pass_context
def run(
    ctx: Context,
    nodes: tuple[str, ...],
    everything: bool,
    dry_run: bool,
    status: bool,
    parallel: int | None,
    timeout: str | None,
    deadline: str | None,
) -> None:
    """Run the `slurp`, `convert` and `orger` nodes of the config file, in order.

    A node is one part of a source, named `slurp.github` or
    `orger.github`.  Each NODE is run with everything it needs, so
    `orger.github` fetches first.  A NODE that is a bare source name,
    `github`, is all its parts.  The `[run]` table of the config file
    says which nodes there are and what each needs:

    \b
        [run]
        sources = ["github"]            # slurp.github -> [convert.github ->] orger.github
        parallel = 4
        timeout = "30m"                 # per node
        deadline = "2h"                 # the whole run

    \b
        [run.node."slurp.github"]
        args = ["recent"]               # slurp github recent
        timeout = "10m"

    \b
        [run.node."orger.mail"]
        needs = ["slurp.github"]        # any other edge

    A node starts only when everything it needs has succeeded.  When one
    fails, or takes too long and is killed, what needs it is skipped and
    the rest carries on.  Only one run goes at a time: while one is
    going, another exits with status 75, so cron may start it as often as
    it likes.  Nothing is printed unless something went wrong; `--status`
    shows the last run and `-L debug` the steps.
    """
    try:
        _run(ctx, nodes, everything, dry_run, status, parallel, timeout, deadline)
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from exc


def _run(ctx, nodes, everything, dry_run, status, parallel, timeout, deadline) -> None:
    if status:
        last = report.load(runner.record_file())
        if last is None:
            click.echo("no run recorded")
        else:
            started, outcomes = last
            click.echo(f"run started {started:%Y-%m-%d %H:%M:%S}")
            click.echo(report.format_outcomes(outcomes, tails=False), nl=False)
        return

    if not nodes and not everything:
        raise click.UsageError("give the nodes to run, or --all")

    # The options are the last layer, over the config file.
    config = ctx.config
    if parallel is not None:
        config = replace(config, run_parallel=parallel)
    if timeout is not None:
        config = replace(config, run_timeout=parse_duration(timeout))
    if deadline is not None:
        config = replace(config, run_deadline=parse_duration(deadline))

    chosen = runner.graph(config, () if everything else nodes)
    if not chosen.nodes:
        raise click.ClickException("there are no nodes; list some under [run] in the config file")
    if dry_run:
        click.echo(report.format_plan(chosen), nl=False)
        return

    try:
        outcomes = runner.run(config, chosen, ctx.config_path, ctx.log_sink, ctx.log_level)
    except lock.LockHeld as exc:
        log.info("not running: %s", exc)
        click.get_current_context().exit(LOCKED)
    if not report.succeeded(outcomes):
        click.echo(report.format_outcomes(outcomes), nl=False)
        click.get_current_context().exit(1)
