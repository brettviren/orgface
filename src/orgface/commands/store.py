# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""``org store`` -- the content store, and keeping it up to date."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import click

from .. import ui
from ..cli import Context, pass_context
from ..completers import (
    complete_backend,
    complete_document,
    complete_editable,
    complete_ref,
    complete_removable,
)
from . import (
    HELP,
    announce_refresh,
    colour_option,
    identity_option,
    opened_store,
)

log = logging.getLogger(__name__)


@click.group(context_settings=HELP, no_args_is_help=True)
def store() -> None:
    """Look in the store, and fill it.

    The default store is an index of the org files under the configured
    [store] sources. It follows them by itself, and is read-only: to
    change a document, edit its file.
    """


@store.command(context_settings=HELP)
@click.option(
    "--force",
    is_flag=True,
    help="Read every file again, not only those that changed.",
)
@colour_option
@pass_context
def refresh(ctx: Context, force: bool, colour: str) -> None:
    """Bring the store up to date with the org files it follows.

    Commands that read the store do this first anyway, so it is only
    needed to do it ahead of time, to see what changed and what could not
    be read, or to --force it after orgface changes how it reads files.

    A document whose file is gone is dropped. If a whole source is
    missing, what came from it is kept.
    """
    from ..storage import StorageError
    from ..storage import refresh as run_refresh

    with opened_store(ctx) as store_:
        try:
            report = run_refresh(
                ctx.config, store_, force=force, announce=announce_refresh
            )
        except StorageError as exc:
            raise click.ClickException(str(exc)) from exc
    if report is None:
        raise click.ClickException("this store follows no org files")

    for source in report.missing:
        click.echo(f"warning: no such source: {source}", err=True)
    use_colour = ui.resolve_colour(colour)
    heading = "refresh from " + ", ".join(map(str, ctx.config.store_sources))
    ui.write(
        ui.format_sync_report(report, heading, use_colour) + "\n", colour=use_colour
    )
    if report.failed:
        raise SystemExit(1)


@store.command(context_settings=HELP, no_args_is_help=True)
@click.argument(
    "sources",
    metavar="SOURCE...",
    nargs=-1,
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
)
@click.option(
    "--id",
    "doc_id",
    metavar="ID",
    help="Store under this id instead of a generated one "
    "(only with a single SOURCE). The default is the file's full path.",
)
@pass_context
def add(ctx: Context, sources: tuple[Path, ...], doc_id: str | None) -> None:
    """Add one or more documents to the store.

    This is for documents outside the configured [store] sources, which
    are indexed without being added. One added is not followed: to take up
    a later change to its file, `store rm` it and add it again.

    Each SOURCE is either an org file, read with the standalone parser and
    so needing no Emacs, or a JSON file in the canonical schema such as
    ox-json's exporter produces. Refs are recomputed on the way in, so
    whatever produced the file, the nodes end up addressable the same way.

    Sources are added in the order given, one id printed per line. Unless
    --id says otherwise a document is named by its file's full path, so two
    files of the same name in different directories are different
    documents. One whose id is already in the store is skipped with a warning and the run
    carries on. The first that cannot be read stops the run; those before
    it stay added.
    """
    if doc_id is not None and len(sources) > 1:
        raise click.UsageError("--id names one document; give a single SOURCE.")
    from org_store.store import DocumentExists

    with opened_store(ctx) as store_:
        for source in sources:
            try:
                added = store_.create(
                    _read(source), path_hint=doc_id or str(source.resolve())
                )
            except DocumentExists as exc:
                click.echo(f"warning: {source}: {exc}; skipped", err=True)
                continue
            click.echo(added)


def _read(source: Path):
    """Read SOURCE as whichever of the two accepted forms it is."""
    try:
        text = source.read_text(encoding="utf-8")
    except OSError as exc:
        raise click.ClickException(f"{source}: {exc.strerror or exc}") from exc

    if source.suffix.lower() == ".json":
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise click.ClickException(f"{source}: {exc}") from exc

    from org_store.adapters.orgparser import parse

    return parse(text)


@store.command("list", context_settings=HELP)
@colour_option
@pass_context
def list_documents(ctx: Context, colour: str) -> None:
    """List the documents in the store."""
    with opened_store(ctx, fresh=True) as store_:
        summaries = store_.briefs()
    use_colour = ui.resolve_colour(colour)
    ui.write(ui.format_store_list(summaries, use_colour) + "\n", colour=use_colour)


@store.command(context_settings=HELP, no_args_is_help=True)
@click.argument("doc_id", metavar="ID", shell_complete=complete_document)
@click.option("--json", "as_json", is_flag=True, help="Print the canonical JSON.")
@colour_option
@pass_context
def show(ctx: Context, doc_id: str, as_json: bool, colour: str) -> None:
    """Show one document, summarised or in full."""
    with opened_store(ctx, fresh=True) as store_:
        if as_json:
            payload = store_.read(doc_id).dump()
            click.echo(json.dumps(payload, indent=2, sort_keys=True))
            return
        summary = store_.summarise(doc_id)

    use_colour = ui.resolve_colour(colour)
    ui.write(ui.format_store_summary(summary, use_colour) + "\n", colour=use_colour)


@store.command("rm", context_settings=HELP, no_args_is_help=True)
@click.argument("doc_id", metavar="ID", shell_complete=complete_removable)
@pass_context
def remove(ctx: Context, doc_id: str) -> None:
    """Delete a document and everything derived from it.

    One indexed from a configured source is refused, since it would only
    be indexed again: delete its file instead.
    """
    with opened_store(ctx) as store_:
        store_.delete(doc_id)
    click.echo(f"deleted {doc_id}")


@store.command(context_settings=HELP, no_args_is_help=True)
@click.argument("doc_id", metavar="ID", shell_complete=complete_document)
@click.argument("ref", shell_complete=complete_ref)
@click.option("--json", "as_json", is_flag=True, help="Print the node as JSON.")
@colour_option
@pass_context
def node(ctx: Context, doc_id: str, ref: str, as_json: bool, colour: str) -> None:
    """Show one node of a document, addressed by its ref."""
    with opened_store(ctx, fresh=True) as store_:
        if as_json:
            found = store_.read_node(doc_id, ref)
            payload = found.model_dump(mode="json", by_alias=True)
            click.echo(json.dumps(payload, indent=2, sort_keys=True))
            return
        summary = store_.summarise_node(doc_id, ref)

    use_colour = ui.resolve_colour(colour)
    ui.write(ui.format_node(summary, use_colour) + "\n", colour=use_colour)


@store.command("rm-node", context_settings=HELP, no_args_is_help=True)
@click.argument("doc_id", metavar="ID", shell_complete=complete_editable)
@click.argument("ref")
@pass_context
def remove_node(ctx: Context, doc_id: str, ref: str) -> None:
    """Delete one node from a document, in a store that holds the org files.

    That is one with the 'orgfs' or 'emacs' backend, and its file is
    rewritten. The default 'sqlite' store is an index and refuses.

    Refs name positions, so the refs of later nodes change as a result.
    Re-read the document before using a ref taken before this ran.
    """
    with opened_store(ctx) as store_:
        store_.delete_node(doc_id, ref)
    click.echo(f"deleted {ref}; refs after it have changed")


@store.command(context_settings=HELP)
@pass_context
def reindex(ctx: Context) -> None:
    """Rebuild the derived tables from the stored documents.

    The indexes are computed from the canonical JSON, so this restores
    them exactly after the extraction rules change.
    """
    with opened_store(ctx) as store_:
        count = store_.reindex()
    click.echo(f"reindexed {count} document(s)")


@store.command(context_settings=HELP, no_args_is_help=True)
@click.argument("target", metavar="BACKEND[:PATH]", shell_complete=complete_backend)
@click.option(
    "--pull",
    is_flag=True,
    help="Copy from TARGET into the configured store, rather than to it.",
)
@click.option(
    "--prune",
    is_flag=True,
    help="Also delete documents the source does not have.",
)
@click.option(
    "-n",
    "--dry-run",
    is_flag=True,
    help="Report what would change and write nothing.",
)
@colour_option
@pass_context
def sync(
    ctx: Context, target: str, pull: bool, prune: bool, dry_run: bool, colour: str
) -> None:
    """Copy documents between the configured store and another one.

    TARGET names the other store as BACKEND or BACKEND:PATH, for example
    `orgfs:~/copy` or just `sqlite` for that backend's usual location. It
    may not be among the org files the store follows: those are kept up
    with by `store refresh`, and are never written.

    The copy goes one way and the source always wins. Comparing two
    stores says that a document differs, not which side changed it, so a
    document edited on the destination is overwritten. Use --dry-run
    first if that matters.
    """
    from org_store.sync import sync as run_sync

    from ..storage import (
        StorageError,
        check_not_a_source,
        describe,
        open_spec,
        renamer,
    )

    try:
        check_not_a_source(ctx.config, target)
        other = open_spec(ctx.config, target)
    except StorageError as exc:
        raise click.ClickException(str(exc)) from exc

    try:
        with opened_store(ctx, fresh=not pull) as mine:
            source, destination = (other, mine) if pull else (mine, other)
            naming = {} if pull else {"rename": renamer(ctx.config, target)}
            report = run_sync(
                source, destination, prune=prune, dry_run=dry_run, **naming
            )
    finally:
        other.backend.close()

    use_colour = ui.resolve_colour(colour)
    where = describe(ctx.config)
    heading = f"{target} -> {where}" if pull else f"{where} -> {target}"
    ui.write(
        ui.format_sync_report(report, heading, use_colour) + "\n", colour=use_colour
    )
    if report.failed:
        raise SystemExit(1)


@store.group(context_settings=HELP, invoke_without_command=True)
@identity_option
@pass_context
@click.pass_context
def embed(click_ctx: click.Context, ctx: Context, identity: str | None) -> None:
    """
    Build the embeddings from added files that `org search --semantic` needs.

    The configured [[embed]] services are tried in order, and the first
    that answers is used; -i/--identity tries only those of that model
    identity. Vectors are kept per identity, so embedding with one model
    leaves another's alone.

    Only text that changed since it was last embedded is sent to the
    model, so running this again after an edit is cheap. Text that another
    machine has embedded is not sent either, if its vectors have arrived
    in the [store] embeddings directory, where those made here are put.
    """
    if click_ctx.invoked_subcommand is not None:
        return
    with opened_store(ctx, fresh=True) as store_:
        done = store_.embed(identity=identity)
    click.echo(
        f"{done['identity']}: embedded {done['embedded']} node(s), "
        f"reused {done['reused']}, removed {done['removed']}, "
        f"{done['nodes']} in the store"
    )


@embed.command("share", context_settings=HELP)
@click.argument(
    "database",
    required=False,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
)
@pass_context
def embed_share(ctx: Context, database: Path | None) -> None:
    """Share the vectors a store already has.

    New vectors are shared as they are made. This is for those made
    before, or while sharing was off: every vector not yet in the [store]
    embeddings directory is put there. It needs no embedding service.

    With DATABASE, the vectors come from that sqlite store instead of the
    configured one, such as an old store or one from another machine.
    """
    from ..storage import StorageError, open_spec

    if database is None:
        with opened_store(ctx) as store_:
            shared = store_.share_vectors()
    else:
        from org_store.store import StoreError

        try:
            other = open_spec(ctx.config, f"sqlite:{database}")
        except StorageError as exc:
            raise click.ClickException(str(exc)) from exc
        try:
            shared = other.share_vectors()
        except StoreError as exc:
            raise click.ClickException(str(exc)) from exc
        finally:
            other.backend.close()
    for identity, count in sorted(shared.items()):
        click.echo(f"{identity}: shared {count} more vector(s)")
    if not shared:
        click.echo("no vectors to share")


@embed.command("status", context_settings=HELP)
@pass_context
def embed_status(ctx: Context) -> None:
    """Show the vectors each identity has, and which services answer.

    Every configured [[embed]] service is tried, so this can take as long
    as the slowest one takes to answer or time out.
    """
    from ..storage import embedders

    with opened_store(ctx) as store_:
        status = store_.embedding_status()
    total = len(ctx.config.embed)
    services = []
    for number, (service, model) in enumerate(
        zip(ctx.config.embed, embedders(ctx.config)), start=1
    ):
        log.debug("checking service %d of %d: %s", number, total, service.url)
        services.append((service, model.probe()))
    click.echo(ui.format_embed_status(status, services))
