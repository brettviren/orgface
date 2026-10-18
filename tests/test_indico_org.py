# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""The org file made of what ``slurp indico`` kept.

It runs in a separate process against real HPI and orger, because HPI keeps its
configuration in module globals that one process can only set once.  What
matters most here is that views added over time change what is in the file
without changing the IDs and CUSTOM_IDs of what was in it.
"""

from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
import uuid
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from test_indico import client, instance, settings, site, view, with_downloads

from orgface.sources.indico import core


def _installed() -> bool:
    try:
        return (
            importlib.util.find_spec("orger.modules.indico") is not None
            and importlib.util.find_spec("my.indico.export") is not None
        )
    except (ImportError, ValueError):
        return False


pytestmark = pytest.mark.skipif(
    not _installed(), reason="HPI's my.indico and orger's modules.indico are not installed (see skills/add-source)"
)

NOW = datetime(2026, 10, 18, 12, 0, tzinfo=UTC)


@pytest.fixture
def world(tmp_path):
    with with_downloads(site()) as server:
        data = tmp_path / "data"
        hpi = tmp_path / "hpi"
        (hpi / "my" / "config").mkdir(parents=True)
        (hpi / "my" / "config" / "__init__.py").write_text(
            f"class indico:\n    export_path = {str(data / 'journal')!r}\n"
        )
        yield server


def slurp(world, tmp_path, name="v", when=NOW, **options):
    options = {"category": 1, "since": "2025-01-01", "until": "2026-12-31", **options}
    found = replace(view(**options), name=name)
    return core.run_view(
        instance(world), found, {**settings(tmp_path), "directory": tmp_path / "data"}, client=client(world), now=when
    )


def orgface(tmp_path, *args):
    env = {
        **os.environ,
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "MY_CONFIG": str(tmp_path / "hpi"),
    }
    env.pop("PYTHONPATH", None)
    return subprocess.run(
        [sys.executable, "-c", "from orgface import main; main()", "orger", "indico", "--no-pandoc", *args],
        capture_output=True, text=True, cwd=tmp_path, env=env, check=False,
    )


def make(tmp_path) -> str:
    result = orgface(tmp_path, "--stdout")
    assert result.returncode == 0, result.stderr
    return result.stdout


def entry(text, heading):
    """The lines of the entry whose heading contains ``heading``, up to the next heading."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("*") and heading in line)
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("*")), len(lines))
    return "\n".join(lines[start:end])


def ids(text) -> dict[str, str]:
    """CUSTOM_ID -> ID, for every entry."""
    found = {}
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.startswith(":CUSTOM_ID:"):
            found[line.split()[1]] = lines[i - 1].split()[1]
    return found


def test_a_site_its_categories_and_events(tmp_path, world):
    slurp(world, tmp_path)
    text = make(tmp_path)
    assert "* [[http://127.0.0.1" in text and ":indico:" in text
    assert ":CUSTOM_ID: indico_fnal\n" in text
    assert ":USERNAME: bv" in text
    assert "** [[" in entry(text, "Category 2") or "Category 2" in text
    mine = entry(text, "My workshop")
    assert ":CUSTOM_ID: indico_fnal_e2\n" in mine
    assert ":EVENT_ID: 2" in mine and ":TYPE: meeting" in mine
    assert "Chairs: Doe, Jane" in mine
    assert "Old meeting" in text
    assert "Secret review" not in text  # protected, and no credentials


def test_events_without_agendas_have_no_talks(tmp_path, world):
    slurp(world, tmp_path)
    text = make(tmp_path)
    assert "My talk" not in text


def test_an_agenda_and_files_are_added_by_a_later_view(tmp_path, world):
    slurp(world, tmp_path, "events")
    first = make(tmp_path)
    slurp(world, tmp_path, "workshops", NOW.replace(hour=13), event=[2], detail="agenda", materials="mine")
    second = make(tmp_path)

    assert "My talk" not in first and "My talk" in second
    talk = entry(second, "My talk")
    assert ":mine:" in talk.splitlines()[0]
    assert "Speakers: Viren, Brett" in talk
    assert re.search(r"- \[\[file:.+/files/fnal/e2/a200-[0-9a-f]{12}/mine\.pdf\]\[mine\.pdf\]\] \(11 B\)", talk)
    assert "slides" in talk  # the link
    theirs = entry(second, "Their talk")
    assert "theirs.pdf" in theirs and "not downloaded" in theirs  # only mine were fetched
    assert ":mine:" not in theirs.splitlines()[0]
    assert ":mine:" in entry(second, "My workshop").splitlines()[0]


def test_what_was_in_the_file_keeps_its_ids_as_views_are_added(tmp_path, world):
    slurp(world, tmp_path, "events")
    before = ids(make(tmp_path))
    slurp(world, tmp_path, "agendas", NOW.replace(hour=13), category=1, detail="agenda", materials="all")
    slurp(world, tmp_path, "more", NOW.replace(hour=14), event=[4])
    after = ids(make(tmp_path))
    assert len(before) >= 4
    assert len(after) > len(before)
    for custom, identifier in before.items():
        assert after[custom] == identifier
    assert "indico_fnal_e4" in after and "indico_fnal_e2_c20" in after


def test_a_later_view_that_only_fetches_events_does_not_hide_the_agenda(tmp_path, world):
    slurp(world, tmp_path, "agendas", category=1, detail="agenda")
    slurp(world, tmp_path, "events", NOW.replace(hour=13), category=1)
    assert "My talk" in make(tmp_path)


def test_ids_are_unique_valid_and_the_same_every_time(tmp_path, world):
    slurp(world, tmp_path, category=1, detail="agenda", materials="all")
    first = make(tmp_path)
    mapping = ids(first)
    assert len(mapping) == len(set(mapping)) > 6
    assert len(set(mapping.values())) == len(mapping)
    for identifier in mapping.values():
        assert uuid.UUID(identifier)
    for custom in mapping:
        assert re.fullmatch(r"[A-Za-z0-9_.-]+", custom)
    assert make(tmp_path) == first


def test_the_file_is_written_read_only(tmp_path, world):
    slurp(world, tmp_path)
    result = orgface(tmp_path, "--to", "out.org")
    assert result.returncode == 0, result.stderr
    assert not os.access(tmp_path / "out.org", os.W_OK)


def test_without_a_journal_the_error_says_so(tmp_path, world):
    result = orgface(tmp_path, "--stdout")
    assert "no Indico journal" in result.stdout + result.stderr


def test_events_left_alone_as_settled_keep_their_agendas_in_the_file(tmp_path, world):
    slurp(world, tmp_path, "agendas", category=1, detail="agenda")
    slurp(world, tmp_path, "again", NOW.replace(hour=13), category=1, detail="agenda", settle="30d")
    text = make(tmp_path)
    assert "My talk" in text and "Their talk" in text
