# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Embedding vectors kept in files, for stores on several machines to share.

A vector is a function of a text and a model and of nothing else, so one
machine's is as good as another's.  Kept in a directory that something
like syncthing copies about, each text need be embedded only once.

What makes that safe is that nothing is ever modified.  Vectors are
written in *packs*, each named by a digest of what it holds, so two
machines writing at the same time write different files, or the same file
twice, and there is never a conflict to resolve.  What is shared is simply
the union of the packs present; one that has yet to arrive only means that
its texts look new here.

The layout is ``ROOT/IDENTITY/DIMENSIONS/DIGEST.vec``.  A pack is a header
line, then the digests of its texts, then their vectors in the same order
as little-endian float32.  With the digests in front, finding out what a
pack holds does not mean reading the vectors.
"""

from __future__ import annotations

import hashlib
import logging
import os
import tempfile
from collections.abc import Collection, Mapping
from pathlib import Path
from urllib.parse import quote

log = logging.getLogger(__name__)

#: The first word of a pack's header.  A change of format changes this, so
#: that an older reader passes over what it cannot read.
MAGIC = b"orgface-vectors-1"

SUFFIX = ".vec"

#: Bytes in a text's digest, and in one number of a vector.
_DIGEST, _FLOAT = 32, 4

#: The longest header worth reading before deciding a file is not a pack.
_HEADER_LIMIT = 200

#: How many vectors go in one pack.  Bounds both what is held in memory
#: and what is lost when embedding is interrupted.
PACK = 1024


class SharedVectors:
    """A directory of vector packs.

    Text digests are sha256 in hex, vectors are packed float32: the forms
    the sqlite store keeps.  Reading tolerates anything -- a file that is
    not a pack, or that vanishes, is passed over -- since other programs
    and other machines write here too.
    """

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)
        #: Per space, where each digest's vector is: (pack, offset).
        self._places: dict[Path, dict[str, tuple[Path, int]]] = {}
        self._seen: dict[Path, set[str]] = {}

    def digests(self, identity: str, dimensions: int) -> Collection[str]:
        """The digests of the texts with a vector here."""
        return self._index(identity, dimensions).keys()

    def read(
        self, identity: str, dimensions: int, wanted: Collection[str]
    ) -> dict[str, bytes]:
        """The vectors here for those of the WANTED digests that have one."""
        places = self._index(identity, dimensions)
        by_pack: dict[Path, list[tuple[int, str]]] = {}
        for digest in set(wanted):
            if digest in places:
                pack, offset = places[digest]
                by_pack.setdefault(pack, []).append((offset, digest))

        width = dimensions * _FLOAT
        found: dict[str, bytes] = {}
        for pack, entries in by_pack.items():
            try:
                with pack.open("rb") as stream:
                    for offset, digest in sorted(entries):
                        stream.seek(offset)
                        vector = stream.read(width)
                        if len(vector) == width:
                            found[digest] = vector
            except OSError as exc:
                log.debug("%s: %s", pack, exc)
        return found

    def add(
        self, identity: str, dimensions: int, vectors: Mapping[str, bytes]
    ) -> int:
        """Write those of VECTORS not already here; returns how many.

        VECTORS maps the digest of each text to its vector.
        """
        known = self._index(identity, dimensions)
        new = sorted(digest for digest in vectors if digest not in known)
        for start in range(0, len(new), PACK):
            self._write(
                identity,
                dimensions,
                {digest: vectors[digest] for digest in new[start : start + PACK]},
            )
        return len(new)

    # -- internals ----------------------------------------------------------

    def _space(self, identity: str, dimensions: int) -> Path:
        """The directory of one space.

        An identity is any string, often with a slash in it, so it is
        quoted into one path component -- dots too, for ``..``.
        """
        name = quote(identity, safe="").replace(".", "%2E")
        return self.root / name / str(dimensions)

    def _index(self, identity: str, dimensions: int) -> dict[str, tuple[Path, int]]:
        """Where every vector of a space is, reading only packs not yet seen."""
        space = self._space(identity, dimensions)
        places = self._places.setdefault(space, {})
        seen = self._seen.setdefault(space, set())
        try:
            present = sorted(
                path for path in space.iterdir()
                if path.suffix == SUFFIX and not path.name.startswith(".")
            )
        except OSError:
            return places
        for path in present:
            if path.name in seen:
                continue
            digests, start = _contents(path, dimensions)
            if digests is None:
                log.debug("%s: not a whole pack of this width; ignored", path)
                continue  # may yet arrive whole, so it is not marked as seen
            seen.add(path.name)
            for number, digest in enumerate(digests):
                places.setdefault(
                    digest, (path, start + number * dimensions * _FLOAT)
                )
        return places

    def _write(
        self, identity: str, dimensions: int, vectors: dict[str, bytes]
    ) -> None:
        """Write one pack, so that it appears whole or not at all."""
        digests = b"".join(bytes.fromhex(digest) for digest in vectors)
        body = b"".join(
            [b"%s %d %d\n" % (MAGIC, dimensions, len(vectors)), digests]
            + list(vectors.values())
        )
        space = self._space(identity, dimensions)
        space.mkdir(parents=True, exist_ok=True)
        path = space / (hashlib.sha256(body).hexdigest() + SUFFIX)
        handle, partial = tempfile.mkstemp(dir=space, prefix=".", suffix="~")
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(body)
            os.chmod(partial, 0o644)  # mkstemp's own mode shuts others out
            os.replace(partial, path)
        except BaseException:
            Path(partial).unlink(missing_ok=True)
            raise
        log.debug("%s: wrote %d vector(s)", path, len(vectors))


def _contents(path: Path, dimensions: int) -> tuple[list[str] | None, int]:
    """The digests in the pack at PATH and where its vectors start.

    None for the digests when it is not a pack of that width, or its size
    is not what its header calls for.
    """
    try:
        with path.open("rb") as stream:
            header = stream.readline(_HEADER_LIMIT)
            words = header.split()
            if len(words) != 3 or words[0] != MAGIC or not header.endswith(b"\n"):
                return None, 0
            width, count = int(words[1]), int(words[2])
            start = len(header) + count * _DIGEST
            size = os.fstat(stream.fileno()).st_size
            if width != dimensions or size != start + count * width * _FLOAT:
                return None, 0
            raw = stream.read(count * _DIGEST)
    except (OSError, ValueError) as exc:
        log.debug("%s: %s", path, exc)
        return None, 0
    return [
        raw[at : at + _DIGEST].hex() for at in range(0, len(raw), _DIGEST)
    ], start
