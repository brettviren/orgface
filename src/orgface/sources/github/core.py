# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""GitHub: getting its data into files, and making org of it.

Two kinds of file are kept, because GitHub offers two kinds of data:

``recent``
    What the API says, fetched by ghexport.  The API remembers only the
    last few weeks of events, so each fetch is a dated file and the older
    ones are kept.

``archive``
    The account export GitHub emails on request (Settings, Account,
    Export account data).  It holds everything, but most of its bulk is
    the git repositories, which are of no use here, so only its metadata
    -- the JSON files at its top level -- is kept.

HPI, which the org side reads through, takes both as directories of files.
The ``HPI config`` it uses must point at the directories used here.

Nothing in this module needs ghexport, orger or HPI until it is asked to
use them, so it can be imported to find out whether they are missing.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import tarfile
import tempfile
from datetime import date
from pathlib import Path
from typing import Any

from ... import dumps, hpi, passstore
from ...config import parse_bool, parse_path, parse_str
from .. import setting

log = logging.getLogger(__name__)


class GithubError(Exception):
    """Something the user can act on went wrong."""


SLURP_SETTINGS = (
    setting(
        "slurp", "github", "token", None, parse_str,
        "GitHub API token; prefer token_passname or the environment variable.",
        secret=True,
    ),
    setting(
        "slurp", "github", "token_passname", None, parse_str,
        "pass(1) entry whose first line is the API token, used when token is unset.",
    ),
    setting(
        "slurp", "github", "recent_directory", None, parse_path,
        "Where the dated API dumps go; defaults under the XDG data directory.",
    ),
    setting(
        "slurp", "github", "archive_directory", None, parse_path,
        "Where the account export's JSON files go; defaults under the XDG data directory.",
    ),
    setting(
        "slurp", "github", "include_traffic", False, parse_bool,
        "Also fetch repository traffic; slow, and only allowed on repositories you can push to.",
    ),
)

#: The styles orger can give timestamps.
TIMESTAMPS = hpi.TIMESTAMPS

ORGER_SETTINGS = hpi.orger_settings("github", "github.org")


# -- slurp ------------------------------------------------------------------


def recent_directory(settings: dict[str, Any]) -> Path:
    return dumps.data_directory(settings["recent_directory"], "slurp", "github", "recent")


def archive_directory(settings: dict[str, Any]) -> Path:
    return dumps.data_directory(settings["archive_directory"], "slurp", "github", "archive")


def token(settings: dict[str, Any]) -> str:
    """The API token, from wherever it was configured."""
    try:
        found = passstore.secret(settings["token"], settings["token_passname"])
    except passstore.PassError as exc:
        raise GithubError(f"GitHub token: {exc}") from exc
    if not found:
        raise GithubError(
            "no GitHub token: give --token, set ORGFACE_SLURP_GITHUB_TOKEN, "
            "or set token or token_passname under [slurp.github] in the config"
        )
    return found


def export_recent(api_token: str, include: tuple[str, ...], traffic: bool) -> Any:
    """Ask GitHub's API for the account's data, as ghexport does."""
    import github
    from ghexport import export

    fields = getattr(export, "_ALL_FIELDS", None)
    unknown = [name for name in include if fields is not None and name not in fields]
    if unknown:
        raise GithubError(
            f"cannot include {', '.join(unknown)}; the choices are {', '.join(fields)}"
        )
    log.info("fetching from the GitHub API")
    try:
        return export.get_json(
            token=api_token,
            include=list(include) or None,
            include_repos_traffic=traffic,
        )
    except github.GithubException as exc:
        raise GithubError(f"GitHub API: {exc}") from exc


def write_dump(data: Any, directory: Path, today: date | None = None) -> Path:
    """Keep ``data`` as the dump for ``today``; see :func:`orgface.dumps.write_dump`."""
    return dumps.write_dump(data, directory, "ghexport", today)


_TOP_LEVEL_JSON = re.compile(r"^(?:\./)?([^/]+\.json)$")


def unpack_archive(archive: Path, directory: Path) -> list[str]:
    """Keep the JSON files at the top level of a GitHub account export.

    Everything else in the archive, which is nearly all of it, is skipped
    without being written, and names are matched, never used as paths, so
    nothing can land outside ``directory``.  The files already in
    ``directory`` are replaced by the new ones only once all of those
    have been read, so an archive that fails part way changes nothing.
    ``schema.json`` has to be among them: it is how HPI recognises the
    directory as an unpacked export.

    Returns the names of the files kept.
    """
    directory.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{directory.name}.", dir=directory.parent))
    try:
        names: list[str] = []
        try:
            # Streaming: a gzip tar cannot be searched, only read through.
            with tarfile.open(archive, "r|*") as tar:
                for member in tar:
                    found = _TOP_LEVEL_JSON.match(member.name)
                    if not found or not member.isfile():
                        continue
                    stream = tar.extractfile(member)
                    assert stream is not None  # a regular file
                    (staging / found.group(1)).write_bytes(stream.read())
                    names.append(found.group(1))
        except (tarfile.TarError, OSError, EOFError) as exc:
            raise GithubError(f"{archive}: {exc}") from exc
        if "schema.json" not in names:
            raise GithubError(
                f"{archive}: no schema.json at the top level; "
                "is it a GitHub account export?"
            )
        directory.mkdir(exist_ok=True)
        for old in directory.glob("*.json"):
            old.unlink()
        for name in names:
            os.replace(staging / name, directory / name)
        return sorted(names)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


# -- orger ------------------------------------------------------------------

hpi_config_directory = hpi.hpi_config_directory


def render(
    *,
    to: Path | None,
    stdout: bool,
    pandoc: bool,
    timestamps: str,
    hpi_config: Path | None,
) -> Path | None:
    """Write the org file, as ``python -m orger.modules.github`` does.

    Returns the file written, or None if it went to the standard output.
    """
    try:
        return hpi.render_mirror(
            "github", "Github", to=to, stdout=stdout, pandoc=pandoc,
            timestamps=timestamps, hpi_config=hpi_config, default_output="github.org",
        )
    except hpi.OrgerError as exc:
        raise GithubError(str(exc)) from exc
