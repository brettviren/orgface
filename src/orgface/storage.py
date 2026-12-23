# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Turning configuration into an open store.

Which backend is active, and where it keeps its content, is a
configuration question rather than a command-line one, and it is not
argument parsing -- so it is not in a command module.

Each backend declares which setting locates it, so this does not need to
know that sqlite wants a file and the org-file store wants a directory.
Adding a backend is an entry in :data:`org_store.backends.BACKENDS`, not
an edit here.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from org_store.backends import BACKENDS, Backend, get, open_backend
from org_store.service import OrgStore
from org_store.store import StoreError
from org_store.vectors import SharedVectors

from . import xdgpaths
from .config import Config, EmbedService

if TYPE_CHECKING:
    from org_store.refresh import RefreshReport

log = logging.getLogger(__name__)


class StorageError(Exception):
    """The configured store could not be opened."""


def backend(config: Config) -> Backend:
    """The backend configuration selects."""
    try:
        return get(config.store_backend)
    except StoreError as exc:
        raise StorageError(str(exc)) from exc


def location(config: Config) -> Path:
    """Where the active backend keeps its content.

    State rather than cache: what is indexed from the configured sources
    could be read again, but a document added by hand may exist nowhere
    else.  It is this machine's own, and not for sharing with another.
    """
    chosen = backend(config)
    configured = getattr(config, chosen.setting, None)
    if configured is not None:
        return Path(configured)
    return xdgpaths.state_dir() / chosen.default


def document_file(config: Config, doc_id: str) -> Path | None:
    """The file on disk a document id names, if there is one.

    An id is a path for some backends and not others: one added to sqlite
    is usually the absolute path it was read from, while the directory
    backends name files relative to their root.  Whichever it is, only a
    file that exists is returned, so a stale or synthetic id gives None.
    """
    candidate = Path(doc_id).expanduser()
    if not candidate.is_absolute():
        root = location(config)
        if not root.is_dir():
            return None
        candidate = root / candidate
    return candidate if candidate.is_file() else None


def refresh(
    config: Config,
    store: OrgStore,
    *,
    force: bool = False,
    announce: Callable[[int], None] | None = None,
) -> RefreshReport | None:
    """Bring STORE up to date with the configured sources.

    None when there is nothing to keep up with: no sources are
    configured, or the store holds the org files itself.
    """
    from org_store.refresh import refresh as run

    if store.editable or not config.store_sources:
        return None
    try:
        return run(store, config.store_sources, force=force, announce=announce)
    except ImportError as exc:
        raise StorageError(
            "indexing org files needs the orgfs extra: "
            f"install orgface[orgfs] ({exc})"
        ) from exc


def shared_vectors(config: Config) -> SharedVectors | None:
    """Where embedding vectors are shared, if anywhere.

    Nowhere when the directory that would hold it is absent: the default
    is inside ``~/org``, which a machine without one should not be given.
    """
    root = config.store_embeddings
    if root is None or not root.parent.is_dir():
        log.debug("not sharing vectors: no directory for %s", root)
        return None
    return SharedVectors(root)


def check_not_a_source(config: Config, spec: str) -> None:
    """Refuse to copy between an index and the files it is an index of.

    Outward, that would write a rendering of each file, perhaps of an old
    version of it, over the file.  Inward, it would index every file a
    second time under another name.
    """
    name, _, where = spec.partition(":")
    if backend(config).editable or name not in BACKENDS or not where:
        return
    if BACKENDS[name].setting != "store_directory":
        return
    target = Path(where).expanduser().resolve()
    for source in config.store_sources:
        root = source.resolve()
        if target.is_relative_to(root) or root.is_relative_to(target):
            raise StorageError(
                f"{where}: the store already follows the org files in {source}; "
                "`store refresh` brings it up to date with them"
            )


def file_name(config: Config, doc_id: str) -> str:
    """What to call a document of an index in a directory of org files.

    An index names a document by its file's full path.  Under the
    directory common to the configured sources that becomes the path from
    there, and anywhere else the path less its leading slash, so every
    document keeps its directories and no two get one name.
    """
    path = Path(doc_id)
    if path.is_absolute():
        roots = [
            root if root.is_dir() else root.parent
            for root in (source.resolve() for source in config.store_sources)
        ]
        if roots:
            common = Path(os.path.commonpath(roots))
            if path.is_relative_to(common):
                path = path.relative_to(common)
        if path.is_absolute():
            path = path.relative_to(path.anchor)
    name = str(path)
    return name if name.endswith(".org") else f"{name}.org"


def renamer(config: Config, spec: str) -> Callable[[str], str]:
    """How documents are renamed when copied to the store SPEC names."""
    name = spec.partition(":")[0]
    if BACKENDS[name].setting == "store_directory":
        return lambda doc_id: file_name(config, doc_id)
    return lambda doc_id: doc_id


def embedders(config: Config) -> list:
    """Every embedding service configuration names, in the order to try."""
    return [embedder(service) for service in config.embed]


def embedder(service: EmbedService):
    """The embedder for one configured service.

    Built unconditionally but contacted lazily: nothing talks to the
    model until something asks for a vector, so a store opens fine with
    the server down and only says so when semantic search is used.
    """
    from org_store.embed import LlamaCppEmbedder

    return LlamaCppEmbedder(
        url=service.url,
        model=service.model,
        dimensions=service.dimensions,
        api_key=embed_api_key(service),
        identity=service.identity,
        batch=service.batch,
        parallel=service.parallel,
    )


def embed_api_key(service: EmbedService):
    """The embedding service's API key, or a callable that fetches it.

    An explicit ``api_key`` wins.  Otherwise ``api_key_passname`` names a
    pass(1) entry, read only when the service is first contacted so that
    commands which never embed do not trigger a password prompt.
    """
    if service.api_key or not service.api_key_passname:
        return service.api_key
    passname = service.api_key_passname

    def fetch() -> str:
        from org_store.embed import EmbeddingError

        from .passstore import PassError, lookup

        try:
            return lookup(passname)
        except PassError as exc:
            raise EmbeddingError(f"embedding API key: {exc}") from exc

    return fetch


def open_spec(config: Config, spec: str) -> OrgStore:
    """Open a store named on the command line, as ``BACKEND[:PATH]``.

    Sync needs a second store, and configuration describes only one, so
    the other is named where it is used.  Leaving the path off uses that
    backend's default location, which is what makes ``sqlite`` on its own
    mean "the store I normally use".
    """
    name, separator, where = spec.partition(":")
    try:
        chosen = get(name)
    except StoreError as exc:
        raise StorageError(str(exc)) from exc

    if separator and where:
        target = Path(where).expanduser()
    else:
        target = xdgpaths.state_dir() / chosen.default

    emacs = None
    if chosen.needs_emacs:
        from .emacs import Emacs

        emacs = Emacs(config)
    log.debug("opening the %s store at %s", chosen.name, target)
    try:
        return OrgStore(
            open_backend(chosen.name, target, emacs),
            embedders(config),
            shared_vectors(config),
        )
    except StoreError as exc:
        raise StorageError(str(exc)) from exc
    except OSError as exc:
        raise StorageError(f"{target}: {exc.strerror or exc}") from exc


def describe(config: Config) -> str:
    """How the configured store would be written as a spec."""
    return f"{config.store_backend}:{location(config)}"


def open_store(config: Config) -> OrgStore:
    """Open the configured backend and wrap it in the service layer.

    The Emacs client is built only for a backend that reads through one,
    so selecting sqlite never brings the daemon machinery with it.
    """
    chosen = backend(config)
    log.debug("opening the %s store at %s", chosen.name, location(config))
    emacs = None
    if chosen.needs_emacs:
        from .emacs import Emacs

        emacs = Emacs(config)
    try:
        return OrgStore(
            open_backend(chosen.name, location(config), emacs),
            embedders(config),
            shared_vectors(config),
        )
    except StoreError as exc:
        raise StorageError(str(exc)) from exc
    except OSError as exc:
        raise StorageError(f"{location(config)}: {exc.strerror or exc}") from exc
