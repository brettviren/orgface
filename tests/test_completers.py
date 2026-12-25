# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""What the shell completes, through the wiring that a real TAB uses."""

from __future__ import annotations

import base64
import json
import subprocess
import sys

import pytest
from click.shell_completion import ShellComplete

from org_store.backends import BACKENDS
from org_store.backends.sqlite import SqliteStore
from org_store.service import OrgStore
from orgface import completers, storage
from orgface.cli import main
from orgface.config import Config

CONFIG = """
[roam]
directory = "{root}/roam"
dailies_directory = "daily"

[[embed]]
model = "small"
identity = "one"

[[embed]]
model = "large"

[slurp.indico.instance.lab]
url = "https://indico.example.org"
token = "SECRET"
[slurp.indico.view.talks]
instance = "lab"
[slurp.indico.view.all]

[run]
sources = ["github"]
"""

ORG = """\
#+title: {title}

* TODO A heading :urgent:work:
:PROPERTIES:
:KIND: memo
:END:
Some text.
"""


def items(*args, prefix=""):
    return ShellComplete(main, {}, "orgface", "").get_completions(list(args), prefix)


def values(*args, prefix=""):
    return [item.value for item in items(*args, prefix=prefix)]


@pytest.fixture
def root(tmp_path, monkeypatch):
    """A config in the XDG place, and a few notes."""
    path = tmp_path / "xdg" / "config" / "orgface" / "config.toml"
    path.parent.mkdir(parents=True)
    path.write_text(CONFIG.format(root=tmp_path), encoding="utf-8")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.delenv("_ORGFACE_COMPLETE", raising=False)
    daily = tmp_path / "roam" / "daily"
    daily.mkdir(parents=True)
    for day in ("2026-07-29", "2026-07-30"):
        (daily / f"{day}.org").write_text(ORG.format(title=day), encoding="utf-8")
    for name, title in (("a", "Alpha"), ("b", "Beta blocker"), ("c", "Beta, too")):
        (tmp_path / "roam" / f"{name}.org").write_text(ORG.format(title=title), encoding="utf-8")
    return tmp_path


@pytest.fixture
def stored(root):
    """The notes in the store, all but one of them followed as a source is."""
    pytest.importorskip("org_parser")
    from org_store.adapters.orgparser import parse
    from org_store.store import SourceFile

    database = root / "xdg" / "state" / "orgface" / "store.sqlite"
    with SqliteStore(database) as backend:
        store = OrgStore(backend)
        for path in sorted((root / "roam").rglob("*.org")):
            store.create(parse(path.read_text()), path_hint=str(path))
            if path.name != "a.org":
                backend.track(str(path), SourceFile(1, 1, "", ""))
    return database


def test_documents_with_their_titles(root, stored):
    found = {item.value: item.help for item in items("store", "show", prefix=f"{root}/roam/")}
    assert found[f"{root}/roam/b.org"] == "Beta blocker"
    assert len(found) == 5
    assert values("store", "show", prefix="/nowhere") == []


def test_documents_already_given_are_left_out(root, stored):
    a, b = f"{root}/roam/a.org", f"{root}/roam/b.org"
    assert b in values("render", a) and a not in values("render", a)
    assert a not in values("search", "-d", a, "-d")


def test_only_what_can_be_removed(root, stored):
    assert values("store", "rm") == [f"{root}/roam/a.org"]
    assert values("store", "rm-node") == []


def test_many_documents_go_a_directory_at_a_time(root, stored, monkeypatch):
    monkeypatch.setattr(completers, "MANY", 3)
    found = values("store", "show")
    assert f"{root}/roam/daily/" in found and f"{root}/roam/a.org" in found
    assert len(found) == 4


def test_the_store_that_the_options_and_environment_name(root, stored, monkeypatch):
    other = root / "other.toml"
    other.write_text(f'[store]\ndatabase = "{root}/none.sqlite"\n', encoding="utf-8")
    assert values("-c", str(other), "store", "show") == []
    monkeypatch.setenv("ORGFACE_STORE_DATABASE", str(root / "none.sqlite"))
    assert values("store", "show") == []
    assert not (root / "none.sqlite").exists()


def test_refs_of_the_document_with_headlines_first(root, stored):
    found = items("store", "node", f"{root}/roam/a.org")
    assert found[0].help == "headline A heading"
    assert found[0].value in values("store", "node", f"{root}/roam/a.org", prefix=found[0].value[:8])


def test_search_filters(root, stored):
    assert set(values("search", "-t")) == {"urgent", "work"}
    assert values("search", "-t", "work", "-t") == ["urgent"]
    assert values("search", "-T", prefix="head") == ["headline"]
    assert values("search", "-p", prefix="K") == ["KIND="]
    assert values("search", "-p", prefix="KIND=") == ["KIND=memo"]
    assert values("search", "-i") == ["one", "large"]


def test_who_and_where_entries_were_written(root):
    pytest.importorskip("org_parser")
    from org_store.adapters.orgparser import parse

    with SqliteStore(root / "xdg" / "state" / "orgface" / "store.sqlite") as backend:
        text = "* A\n:PROPERTIES:\n:HOST: somehost\n:USER: someone\n:END:\n"
        OrgStore(backend).create(parse(text), path_hint="a.org")
    for command in ("commit", "log"):
        assert values(command, "--user") == ["someone"]
        assert values(command, "--host", prefix="some") == ["somehost"]


def test_the_last_of_several_tags(root, stored):
    assert values("commit", "--tag", prefix="new,u") == ["new,urgent"]
    assert values("todo", "--tag", prefix="urgent,") == ["urgent,work"]


def test_topics(root, stored, monkeypatch):
    assert values("note", "-T") == ["Alpha", "Beta blocker", "Beta, too"]
    assert values("visit", "-T", "Beta") == ["blocker"]
    monkeypatch.setenv("_ORGFACE_COMPLETE", "bash_complete")
    assert values("note", "-T") == ["Alpha"]
    monkeypatch.setenv("_ORGFACE_COMPLETE", "fish_complete")
    assert values("note", "-T") == ["Alpha", "Beta blocker", "Beta, too"]


def test_days(root):
    assert values("log", "--since") == ["2026-07-30", "2026-07-29"]
    assert values("visit") == ["todo", "2026-07-30", "2026-07-29"]
    assert values("visit", "last") == []


def test_entries(root, monkeypatch):
    monkeypatch.setenv("ORGFACE_TODO_FILE", str(root / "todo.org"))
    assert values("list", "todos", "--state") == ["TODO", "DONE"]
    (root / "todo.org").write_text("* TODO One thing\n* WAIT Other\n", encoding="utf-8")
    assert values("log", "--state", prefix="TODO,") == ["TODO,DONE", "TODO,WAIT"]
    assert values("show", "todo") == ["WAIT Other", "TODO One thing"]
    assert values("show", "todos", prefix="W") == ["WAIT Other"]
    assert values("show", "note") == []


def test_configured_names(root):
    assert values("run") == ["github", "orger.github", "slurp.github"]
    assert values("run", "github") == ["orger.github", "slurp.github"]
    assert values("slurp", "indico") == ["talks", "all"]
    found = items("slurp", "indico", "-i")
    assert [(item.value, item.help) for item in found] == [("lab", "https://indico.example.org")]


def test_fixed_names(root):
    assert values("slurp", "inspirehep", "--include", prefix="s") == ["summary", "seminars", "students"]
    assert values("convert", "indico", "--types", prefix="pdf,do") == ["pdf,docx", "pdf,doc"]
    assert values("slurp", "indico", "--since", prefix="i") == ["incremental"]
    assert {"org", "man", "roff"} <= set(values("convert", "-f"))
    assert {"org", "pdf", "md"} <= set(values("convert", "-t"))


def test_passnames(root, monkeypatch):
    entries = root / "pass"
    (entries / "site").mkdir(parents=True)
    (entries / "site" / "me.gpg").touch()
    monkeypatch.setenv("PASSWORD_STORE_DIR", str(entries))
    assert values("slurp", "github", "recent", "--token-passname") == ["site/me"]


def test_files(root, monkeypatch):
    monkeypatch.chdir(root)
    kinds = [(item.type, item.value) for item in items("convert", prefix="ind")]
    assert kinds == [("plain", "indico")]
    (root / "index.org").touch()
    assert [item.type for item in items("convert", prefix="ind")] == ["plain", "file"]
    assert [item.type for item in items("convert", "a.org", prefix="ind")] == ["file"]
    assert [item.type for item in items("convert", "-o")] == ["file"]
    assert values("-l", prefix="std") == ["stderr", "stdout"]
    assert [item.type for item in items("-l", prefix="x")] == ["file"]


def test_backends_are_those_there_are(root):
    assert values("store", "sync") == list(BACKENDS)
    # Where completers looks for each store when none is configured.
    names = {name: storage.location(Config(store_backend=name)).name for name in BACKENDS}
    assert names == {"sqlite": "store.sqlite", "orgfs": "org", "emacs": "org"}


def test_a_store_of_org_files(root, monkeypatch):
    monkeypatch.setenv("ORGFACE_STORE_BACKEND", "orgfs")
    assert values("store", "show") == []
    assert not (root / "xdg" / "state").exists()
    monkeypatch.setenv("ORGFACE_STORE_DIRECTORY", str(root / "roam"))
    assert values("store", "rm-node") == ["a.org", "b.org", "c.org", "daily/2026-07-29.org", "daily/2026-07-30.org"]


def _client(root, monkeypatch, body):
    """Have BODY, a shell script, stand in for emacsclient."""
    client = root / "client"
    client.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    client.chmod(0o755)
    monkeypatch.setenv("ORGFACE_EMACSCLIENT", str(client))


def test_templates_of_a_running_daemon(root, monkeypatch):
    info = {"templates": [{"key": "d", "description": "default"}, {"key": "g", "group": True}]}
    payload = base64.b64encode(json.dumps(info).encode()).decode()
    _client(root, monkeypatch, f"echo \"$@\" > {root}/asked; echo '\"{payload}\"'")
    assert [(item.value, item.help) for item in items("commit", "-t")][0] == ("d", "default")
    assert values("commit", "-t") == ["d", "todo"]
    asked = (root / "asked").read_text()
    assert "-a false" in asked and "load" not in asked and "orgface-touch" not in asked


@pytest.mark.parametrize("body", ["exit 1", "echo nil", "exec sleep 5"])
def test_templates_without_a_daemon_that_can_say(root, monkeypatch, body):
    _client(root, monkeypatch, body)
    assert values("todo", "-t") == ["todo"]


COMPLETED = [
    ("store", "show"), ("store", "rm"), ("store", "node", "x"), ("render",), ("search", "-t"),
    ("search", "-T"), ("search", "-p"), ("search", "-i"), ("commit", "--tag"), ("note", "-T"),
    ("visit", "-T"), ("log", "--since"), ("show", "commit"), ("log", "--user"), ("commit", "--host"), ("run",), ("slurp", "indico"), ("slurp", "indico", "-i"),
    ("-s",),
]


@pytest.mark.parametrize("args", COMPLETED)
def test_a_broken_config_completes_nothing(root, args, capfd):
    path = root / "xdg" / "config" / "orgface" / "config.toml"
    path.write_text("not [valid toml", encoding="utf-8")
    assert values(*args) == []
    assert capfd.readouterr() == ("", "")


def test_nothing_is_created_without_a_config(tmp_path, monkeypatch, capfd):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "runtime"))
    for args in COMPLETED:
        if args != ("search", "-i"):  # which has a default
            assert values(*args) == [], args
    assert list(tmp_path.iterdir()) == []
    assert capfd.readouterr() == ("", "")


def test_a_store_that_is_not_a_database(root):
    database = root / "xdg" / "state" / "orgface" / "store.sqlite"
    database.parent.mkdir(parents=True)
    database.write_text("not a database, but long enough to be looked at", encoding="utf-8")
    assert values("store", "show") == []


def test_completing_the_store_does_not_import_it(root, stored):
    """That takes longer than looking in it does."""
    code = (
        "import sys; from orgface.cli import main; from click.shell_completion import ShellComplete;"
        "print(len(ShellComplete(main, {}, 'orgface', '').get_completions(['store', 'show'], '')));"
        "print('org_store' in sys.modules)"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert done.stdout.split() == ["5", "False"]
