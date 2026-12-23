# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Sharing embedding vectors between stores through a directory of files."""

from __future__ import annotations

import shutil
import struct
from hashlib import sha256
from pathlib import Path

import pytest

from org_store.backends import SqliteStore
from org_store.search import SearchQuery
from org_store.service import OrgStore
from org_store.store import StoreError
from org_store.vectors import SharedVectors
from orgface.cli import main

DATA = Path(__file__).parent / "data"


def digest(text: str) -> str:
    return sha256(text.encode()).hexdigest()


def vector(*numbers: float) -> bytes:
    return struct.pack(f"<{len(numbers)}f", *numbers)


A, B, C = digest("a"), digest("b"), digest("c")


# -- the files --------------------------------------------------------------


def test_what_is_added_can_be_read(tmp_path) -> None:
    SharedVectors(tmp_path).add("m", 2, {A: vector(1, 2), B: vector(3, 4)})
    found = SharedVectors(tmp_path).read("m", 2, [A, B, C])
    assert found == {A: vector(1, 2), B: vector(3, 4)}


def test_only_new_vectors_are_written(tmp_path) -> None:
    shared = SharedVectors(tmp_path)
    assert shared.add("m", 1, {A: vector(1)}) == 1
    assert shared.add("m", 1, {A: vector(1)}) == 0
    assert shared.add("m", 1, {A: vector(1), B: vector(2)}) == 1
    assert len(list(tmp_path.rglob("*.vec"))) == 2


def test_no_file_is_ever_changed(tmp_path) -> None:
    """What makes it safe for a file synchroniser."""
    shared = SharedVectors(tmp_path)
    shared.add("m", 1, {A: vector(1)})
    (first,) = tmp_path.rglob("*.vec")
    before = first.read_bytes()
    shared.add("m", 1, {B: vector(2)})
    assert first.read_bytes() == before
    assert first.stem == sha256(before).hexdigest()


def test_machines_writing_at_once_do_not_conflict(tmp_path) -> None:
    one, two = SharedVectors(tmp_path / "1"), SharedVectors(tmp_path / "2")
    one.add("m", 1, {A: vector(1), B: vector(2)})
    two.add("m", 1, {B: vector(2), C: vector(3)})
    shutil.copytree(tmp_path / "2", tmp_path / "1", dirs_exist_ok=True)
    assert set(one.digests("m", 1)) == {A, B, C}  # noticed by an open reader too


def test_spaces_are_apart(tmp_path) -> None:
    shared = SharedVectors(tmp_path)
    shared.add("org/model", 1, {A: vector(1)})
    assert not shared.digests("org/model", 2)
    assert not shared.digests("org", 1)
    assert set(shared.digests("org/model", 1)) == {A}


def test_an_identity_cannot_lead_out_of_the_directory(tmp_path) -> None:
    SharedVectors(tmp_path / "in").add("..", 1, {A: vector(1)})
    assert [p.name for p in tmp_path.iterdir()] == ["in"]


def test_a_partial_or_foreign_file_is_passed_over(tmp_path) -> None:
    SharedVectors(tmp_path).add("m", 1, {A: vector(1)})
    (pack,) = tmp_path.rglob("*.vec")
    whole = pack.read_bytes()
    pack.with_name("foreign.vec").write_bytes(b"\x00" * 500)
    pack.with_name("empty.vec").touch()
    pack.write_bytes(whole[:-1])

    shared = SharedVectors(tmp_path)
    assert not shared.digests("m", 1)
    pack.write_bytes(whole)  # and taken once it is whole
    assert set(shared.digests("m", 1)) == {A}


def test_a_pack_that_vanishes_is_only_a_miss(tmp_path) -> None:
    shared = SharedVectors(tmp_path)
    shared.add("m", 1, {A: vector(1)})
    assert shared.digests("m", 1)
    shutil.rmtree(tmp_path / "m")
    assert shared.read("m", 1, [A]) == {}


# -- stores sharing ---------------------------------------------------------


class Counting:
    """A model that says how many texts it was asked to embed."""

    name, dimensions = "counting", 2

    def __init__(self) -> None:
        self.asked = 0

    def embed_documents(self, texts):
        self.asked += len(texts)
        return [[float(len(text)), 1.0] for text in texts]

    def embed_query(self, text):
        return [float(len(text)), 1.0]

    def available(self) -> bool:
        return True


@pytest.fixture
def machine(tmp_path):
    """Makes a store as another machine would have: its own database, its
    own paths, and the one shared directory."""
    pytest.importorskip("sqlite_vec", reason="the semantic extra is not installed")
    from org_store.adapters.orgparser import parse_file

    opened = []

    def make(name: str, shared: bool = True) -> tuple[OrgStore, Counting]:
        model = Counting()
        store = OrgStore(
            SqliteStore(tmp_path / f"{name}.sqlite"),
            [model],
            SharedVectors(tmp_path / "shared") if shared else None,
        )
        opened.append(store)
        store.create(
            parse_file(DATA / "fixture.org"), path_hint=f"/home/{name}/fixture.org"
        )
        return store, model

    yield make
    for store in opened:
        store.backend.close()


def test_a_text_is_embedded_on_one_machine_only(machine) -> None:
    one, first = machine("one")
    done = one.embed()
    assert done["embedded"] == done["nodes"] and done["reused"] == 0
    assert 0 < first.asked <= done["nodes"]  # a repeated text is sent once

    two, second = machine("two")
    done = two.embed()
    assert second.asked == 0
    assert (done["embedded"], done["reused"]) == (0, done["nodes"])


def test_searching_needs_no_embedding_here(machine) -> None:
    one, _ = machine("one")
    one.embed()
    two, second = machine("two")
    query = SearchQuery(text="anything", semantic=True)
    assert [r.score for r in two.search(query)] == [r.score for r in one.search(query)]
    assert second.asked == 0


def test_vectors_from_before_sharing_can_be_shared(machine, tmp_path) -> None:
    old, _ = machine("old", shared=False)
    old.embed()
    with pytest.raises(StoreError, match="no directory"):
        old.share_vectors()
    old.shared = SharedVectors(tmp_path / "shared")
    assert old.share_vectors()["counting"] > 0
    assert old.share_vectors() == {"counting": 0}

    two, second = machine("two")
    two.embed()
    assert second.asked == 0


def test_work_is_kept_when_embedding_is_interrupted(machine, monkeypatch) -> None:
    from org_store.backends import sqlite

    monkeypatch.setattr(sqlite, "PACK", 5)
    one, model = machine("one")
    real = model.embed_documents

    def failing(texts):
        if model.asked >= 10:
            raise StoreError("the model went away")
        return real(texts)

    model.embed_documents = failing
    with pytest.raises(StoreError, match="went away"):
        one.embed()
    two, second = machine("two")
    assert two.embed()["reused"] >= 10


def test_failing_to_share_does_not_lose_the_vectors(machine, tmp_path) -> None:
    (tmp_path / "shared").write_text("a file, not a directory")
    one, _ = machine("one")
    done = one.embed()
    assert one.embedding_status()["identities"]["counting"]["vectors"] == done["nodes"]


# -- the commands -----------------------------------------------------------


@pytest.fixture
def configured(tmp_path, service, monkeypatch):
    """A config per machine name, sharing the default way: under ~/org."""
    pytest.importorskip("sqlite_vec", reason="the semantic extra is not installed")
    url, seen = service
    home = tmp_path / "home"
    (home / "org").mkdir(parents=True)
    (home / "org" / "a.org").write_text("#+title: A\n\nsome words\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("ORGFACE_STORE_SOURCES")
    monkeypatch.delenv("ORGFACE_STORE_EMBEDDINGS")

    def config(name: str, extra: str = "") -> list[str]:
        path = tmp_path / f"{name}.toml"
        path.write_text(
            f'[store]\ndatabase = "{tmp_path / name}.sqlite"\n{extra}\n'
            f'[[embed]]\nurl = "{url}"\nmodel = "m"\ndimensions = 4\n'
        )
        return ["-c", str(path)]

    return config, home, seen


def test_the_default_directory_is_in_the_org_directory(runner, configured) -> None:
    config, home, seen = configured
    first = runner.invoke(main, [*config("one"), "store", "embed"])
    assert first.exit_code == 0, first.output
    assert list((home / "org/.embeddings/m/4").glob("*.vec"))

    asked = len(seen)
    second = runner.invoke(main, [*config("two"), "store", "embed"])
    assert "embedded 0 node(s)" in second.output, second.output
    assert len(seen) == asked + 1  # only the probe


def test_the_directory_is_configurable(runner, configured, tmp_path) -> None:
    config, home, _ = configured
    elsewhere = tmp_path / "elsewhere"
    args = config("one", f'embeddings = "{elsewhere}"')
    assert runner.invoke(main, [*args, "store", "embed"]).exit_code == 0
    assert list(elsewhere.rglob("*.vec"))
    assert not (home / "org/.embeddings").exists()


def test_sharing_can_be_turned_off(runner, configured) -> None:
    config, home, _ = configured
    args = config("one", 'embeddings = ""')
    assert runner.invoke(main, [*args, "store", "embed"]).exit_code == 0
    assert not (home / "org/.embeddings").exists()

    shared = runner.invoke(main, [*args, "store", "embed", "share"])
    assert shared.exit_code != 0 and "no directory" in shared.output


def test_no_org_directory_is_made_just_to_share(runner, configured) -> None:
    config, home, _ = configured
    shutil.rmtree(home / "org")
    runner.invoke(main, [*config("one"), "store", "embed"])
    assert not (home / "org").exists()


def test_the_vectors_of_another_database_can_be_shared(
    runner, configured, tmp_path
) -> None:
    config, home, _ = configured
    old = config("old", 'embeddings = ""')
    assert runner.invoke(main, [*old, "store", "embed"]).exit_code == 0

    new = config("new")
    result = runner.invoke(
        main, [*new, "store", "embed", "share", str(tmp_path / "old.sqlite")]
    )
    assert result.exit_code == 0, result.output
    assert "m: shared" in result.output
    assert "embedded 0" in runner.invoke(main, [*new, "store", "embed"]).output
