# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""An index keeping up with the org files it follows."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from org_store.backends import SqliteStore
from org_store.refresh import refresh
from org_store.search import SearchQuery
from org_store.service import OrgStore
from org_store.store import ReadOnly, StoreError
from org_store.sync import Outcome
from orgface.cli import main

#: Long enough ago that a file's time is to be believed.
OLD = 1_600_000_000


def write(path: Path, text: str, when: int = OLD) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    os.utime(path, (when, when))
    return path


@pytest.fixture
def org(tmp_path) -> Path:
    root = tmp_path / "org"
    write(root / "top.org", "#+title: Top\n\nalpha\n")
    write(root / "roam" / "deep.org", "#+title: Deep\n\nbeta\n")
    return root


def outcomes(report) -> dict[str, Outcome]:
    return {Path(c.doc_id).name: c.outcome for c in report.changes}


def finds(store: OrgStore, text: str) -> list[str]:
    return [Path(r.doc_id).name for r in store.search(SearchQuery(text=text))]


def test_files_are_indexed_under_their_full_paths(store, org) -> None:
    report = refresh(store, [org])
    assert set(outcomes(report).values()) == {Outcome.CREATED}
    assert store.list() == [str(org / "roam/deep.org"), str(org / "top.org")]
    assert finds(store, "beta") == ["deep.org"]


def test_a_second_refresh_reads_nothing(store, org, monkeypatch) -> None:
    refresh(store, [org])

    def unexpected(self):
        raise AssertionError(f"read {self}")

    monkeypatch.setattr(Path, "read_bytes", unexpected)
    assert set(outcomes(refresh(store, [org])).values()) == {Outcome.UNCHANGED}


def test_only_what_changed_is_taken(store, org) -> None:
    refresh(store, [org])
    write(org / "top.org", "#+title: Top\n\ngamma\n", OLD + 1)
    assert outcomes(refresh(store, [org])) == {
        "top.org": Outcome.UPDATED, "deep.org": Outcome.UNCHANGED,
    }
    assert finds(store, "alpha") == []
    assert finds(store, "gamma") == ["top.org"]


def test_a_new_time_on_the_same_text_is_no_change(store, org) -> None:
    refresh(store, [org])
    os.utime(org / "top.org", (OLD + 9, OLD + 9))
    announced = []
    report = refresh(store, [org], announce=announced.append)
    assert report.written == 0 and announced == []


def test_an_edit_within_one_tick_of_the_clock_is_noticed(store, org) -> None:
    """A file only just written may change again with its time unmoved."""
    import time

    now = int(time.time())
    write(org / "top.org", "alpha\n", now)
    refresh(store, [org])
    write(org / "top.org", "gamma\n", now)  # same size, same time
    refresh(store, [org])
    assert finds(store, "gamma") == ["top.org"]


def test_a_deleted_file_is_dropped(store, org) -> None:
    refresh(store, [org])
    (org / "top.org").unlink()
    assert outcomes(refresh(store, [org]))["top.org"] is Outcome.DELETED
    assert finds(store, "alpha") == []


def test_a_missing_source_drops_nothing(store, org) -> None:
    """More likely a disk not mounted than everything deleted."""
    refresh(store, [org])
    org.rename(org.with_name("away"))
    report = refresh(store, [org])
    assert report.missing == [org] and report.changes == []
    assert finds(store, "alpha") == ["top.org"]


def test_what_was_added_by_hand_is_not_dropped(store, org, doc) -> None:
    store.create(doc, path_hint="by-hand.org")
    refresh(store, [org])
    refresh(store, [org])
    assert "by-hand.org" in store.list()


def test_hidden_files_are_not_documents(store, org) -> None:
    write(org / ".stversions" / "old.org", "alpha\n")
    write(org / ".hidden.org", "alpha\n")
    refresh(store, [org])
    assert finds(store, "alpha") == ["top.org"]


def test_a_source_may_be_a_file(store, org) -> None:
    refresh(store, [org / "top.org"])
    assert store.list() == [str(org / "top.org")]


def test_an_unreadable_file_is_reported_once(store, org) -> None:
    bad = write(org / "bad.org", "")
    bad.write_bytes(b"\xff\xfe not utf-8 \xff")
    os.utime(bad, (OLD, OLD))
    first = refresh(store, [org])
    assert [Path(c.doc_id).name for c in first.failed] == ["bad.org"]
    assert first.count(Outcome.CREATED) == 2

    second = refresh(store, [org])
    assert second.failed == []
    (again,) = [c for c in second.changes if c.doc_id == str(bad)]
    assert again.detail  # still known, for whoever asks

    write(bad, "mended\n", OLD + 1)
    refresh(store, [org])
    assert finds(store, "mended") == ["bad.org"]


def test_force_reads_everything_again(store, org) -> None:
    refresh(store, [org])
    assert refresh(store, [org], force=True).count(Outcome.UPDATED) == 2


def test_a_document_written_some_other_way_is_put_right(store, org, doc) -> None:
    refresh(store, [org])
    store.place(str(org / "top.org"), doc)
    assert outcomes(refresh(store, [org]))["top.org"] is Outcome.UPDATED
    assert finds(store, "alpha") == ["top.org"]


def test_many_files_are_read_in_parallel(store, tmp_path) -> None:
    for number in range(30):
        write(tmp_path / "many" / f"{number}.org", f"word{number}\n")
    assert refresh(store, [tmp_path / "many"]).count(Outcome.CREATED) == 30
    assert finds(store, "word17") == ["17.org"]


def test_a_file_that_kills_the_parser_fails_alone(tmp_path, monkeypatch) -> None:
    """The pool dies with it, but every other file is still read."""
    from org_store.adapters import orgparser

    paths = [
        write(tmp_path / f"{number}.org", f"word{number}\n") for number in range(12)
    ]
    real = orgparser.parse

    def deadly(text: str):
        if text == "word5\n":
            os._exit(11)
        return real(text)

    monkeypatch.setattr(orgparser, "parse", deadly)
    answers = dict(orgparser.parse_files(paths, 3))
    assert list(answers) == paths
    assert [p for p, a in answers.items() if isinstance(a, StoreError)] == [paths[5]]


# -- an index is not edited -------------------------------------------------


def test_an_index_refuses_edits(store, stored, doc) -> None:
    ref = store.read(stored).contents[0].ref
    for edit in (
        lambda: store.replace(stored, doc),
        lambda: store.update_node(stored, ref, {"type": "paragraph"}),
        lambda: store.delete_node(stored, ref),
    ):
        with pytest.raises(ReadOnly, match="edit the org file"):
            edit()


def test_a_followed_document_cannot_be_deleted(store, org) -> None:
    refresh(store, [org])
    with pytest.raises(ReadOnly, match="delete the org file"):
        store.delete(str(org / "top.org"))


# -- the commands -----------------------------------------------------------


@pytest.fixture
def followed(org, tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("ORGFACE_STORE_SOURCES", str(org))
    monkeypatch.setenv("ORGFACE_STORE_DATABASE", str(tmp_path / "s.sqlite"))
    return org


def test_search_needs_no_filling_of_the_store(runner, followed) -> None:
    result = runner.invoke(main, ["search", "beta"])
    assert result.exit_code == 0, result.output
    assert "deep.org" in result.output

    write(followed / "new.org", "delta\n")
    assert "new.org" in runner.invoke(main, ["search", "delta"]).output


def test_the_default_database_is_in_the_state_directory(
    runner, org, tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("ORGFACE_STORE_SOURCES", str(org))
    assert runner.invoke(main, ["search", "beta"]).exit_code == 0
    assert (tmp_path / "xdg/state/orgface/store.sqlite").is_file()


def test_refresh_command_reports_what_it_did(runner, followed) -> None:
    result = runner.invoke(main, ["store", "refresh"])
    assert result.exit_code == 0, result.output
    assert "2 created" in result.output
    assert "2 unchanged" in runner.invoke(main, ["store", "refresh"]).output


def test_refresh_command_names_a_missing_source(runner, followed, monkeypatch) -> None:
    monkeypatch.setenv(
        "ORGFACE_STORE_SOURCES", os.pathsep.join([str(followed), "/no/such/place"])
    )
    result = runner.invoke(main, ["store", "refresh"])
    assert "no such source: /no/such/place" in result.output


def test_a_store_of_org_files_has_nothing_to_refresh(
    runner, followed, monkeypatch
) -> None:
    monkeypatch.setenv("ORGFACE_STORE_BACKEND", "orgfs")
    monkeypatch.setenv("ORGFACE_STORE_DIRECTORY", str(followed))
    result = runner.invoke(main, ["store", "refresh"])
    assert result.exit_code != 0
    assert "follows no org files" in result.output


def test_sync_out_keeps_directories_and_settles(runner, followed, tmp_path) -> None:
    write(followed / "roam" / "With Space.org", "epsilon\n")
    out = tmp_path / "out"
    first = runner.invoke(main, ["store", "sync", f"orgfs:{out}"])
    assert first.exit_code == 0, first.output
    assert sorted(str(p.relative_to(out)) for p in out.rglob("*.org")) == [
        "roam/With Space.org", "roam/deep.org", "top.org",
    ]
    again = runner.invoke(main, ["store", "sync", f"orgfs:{out}", "--prune"])
    assert "3 unchanged" in again.output
    assert "deleted" not in again.output


@pytest.mark.parametrize("where", ["", "/roam", "/.."])
@pytest.mark.parametrize("pull", [[], ["--pull"]])
def test_sync_will_not_touch_the_files_followed(runner, followed, where, pull) -> None:
    before = (followed / "top.org").read_text()
    result = runner.invoke(main, ["store", "sync", f"orgfs:{followed}{where}", *pull])
    assert result.exit_code != 0
    assert "store refresh" in result.output
    assert (followed / "top.org").read_text() == before


def test_the_served_index_offers_no_edits(runner, followed, monkeypatch) -> None:
    pytest.importorskip("fastmcp", reason="the service extra is not installed")
    tools = runner.invoke(main, ["mcp", "--list-tools"]).output
    assert "search" in tools and "read_node" in tools
    for name in ("create_document", "replace_document", "delete_document",
                 "update_node", "delete_node"):
        assert name not in tools

    monkeypatch.setenv("ORGFACE_STORE_BACKEND", "orgfs")
    assert "update_node" in runner.invoke(main, ["mcp", "--list-tools"]).output


def test_file_names_with_several_sources(tmp_path) -> None:
    from orgface.config import Config
    from orgface.storage import file_name

    for name in ("a/org", "b/org"):
        (tmp_path / name).mkdir(parents=True)
    config = Config(store_sources=(tmp_path / "a/org", tmp_path / "b/org"))
    assert file_name(config, str(tmp_path / "a/org/x.org")) == "a/org/x.org"
    assert file_name(config, str(tmp_path / "b/org/x.org")) == "b/org/x.org"
    assert file_name(config, "/else/where.json") == "else/where.json.org"


def test_two_stores_each_keep_up_alone(org, tmp_path) -> None:
    """What replaces synchronising databases between machines."""
    for name in ("one", "two"):
        store = OrgStore(SqliteStore(tmp_path / f"{name}.sqlite"))
        refresh(store, [org])
        assert finds(store, "beta") == ["deep.org"]
        store.backend.close()


def test_the_context_of_a_commit_is_indexed(store, tmp_path) -> None:
    from orgface.templates import Template, decorate, fill

    template = Template("d", "", "entry", "* %^{Title}\n%?")
    properties = [("DIRECTORY", "/a/b"), ("HOST", "h"), ("USER", "u")]
    text = fill(decorate(template, properties=properties), "gamma", "delta").text
    write(tmp_path / "daily" / "2026-07-31.org", text.replace("%?", ""))
    refresh(store, [tmp_path / "daily"])
    for key, value in properties:
        found = store.search(SearchQuery(text="delta", property_filters={key: value}))
        assert len(found) == 1, key
        assert store.backend.refs_with_property(key, value)
