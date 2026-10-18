# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""The directory of org files made of what ``slurp indico`` kept.

It runs in a separate process against real HPI and orger, because HPI keeps its
configuration in module globals that one process can only set once.  What
matters most here is that views added over time change what is in the files
without changing the paths, IDs and CUSTOM_IDs of what was in them.
"""

from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
import uuid
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import fake_indico as fake
import pytest
from test_indico import client, settings, site, view, with_downloads

from orgface.sources.indico import core
from orgface.sources.indico.selection import Instance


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
TODAY = date.today()  # noqa: DTZ011 -- the agenda files look ahead from the day it is


def soon(days: int) -> str:
    return (TODAY + timedelta(days=days)).isoformat()


def coming():
    """Events around today, in categories 2 and 3 (under 1) and 5 (apart)."""
    return [
        fake.FakeEvent(10, "Next week favorite", soon(7), category=2),
        fake.FakeEvent(11, "Months away favorite", soon(200), category=2),
        fake.FakeEvent(12, "Not a favorite", soon(5), category=5),
        fake.FakeEvent(13, "Long over favorite", soon(-30), category=2),
        fake.FakeEvent(14, "Managed one", soon(3), soon(4), category=3),
        fake.FakeEvent(
            15, "Running now", soon(-1), soon(1), category=2,
            contributions=[fake.contribution(150, "A talk", [fake.person("Doe, Jane")])],
        ),
    ]


@pytest.fixture
def world(tmp_path):
    with with_downloads(site(coming(), token="t", favorites={1: "Cat one"}, managed={3: "Cat three"})) as server:
        data = tmp_path / "data"
        hpi = tmp_path / "hpi"
        (hpi / "my" / "config").mkdir(parents=True)
        (hpi / "my" / "config" / "__init__.py").write_text(
            f"class indico:\n    export_path = {str(data / 'journal')!r}\n"
        )
        yield server


def slurp(world, tmp_path, name="v", when=NOW, **options):
    options = {"category": 1, "since": "2025-01-01", "until": "2027-12-31", **options}
    found = replace(view(**options), name=name)
    where = Instance("fnal", world.url, token="t", emails=("bv@bnl.gov",), names=("Viren, Brett",), username="bv")
    return core.run_view(
        where, found, {**settings(tmp_path), "directory": tmp_path / "data"},
        client=client(world, token="t"), now=when,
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


def make(tmp_path, *args) -> dict[str, str]:
    """Make the directory, and return every file in it, by path."""
    result = orgface(tmp_path, "--to", str(tmp_path / "out"), *args)
    assert result.returncode == 0, result.stderr
    return tree(tmp_path)


def tree(tmp_path) -> dict[str, str]:
    root = tmp_path / "out"
    return {p.relative_to(root).as_posix(): p.read_text() for p in sorted(root.rglob("*")) if p.is_file()}


def entry(text, heading):
    """The lines of the entry whose heading contains ``heading``, up to the next heading."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("*") and heading in line)
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("*")), len(lines))
    return "\n".join(lines[start:end])


def ids(files: dict[str, str]) -> dict[str, str]:
    """CUSTOM_ID -> ID, for every entry of every file."""
    found: dict[str, str] = {}
    for text in files.values():
        lines = text.splitlines()
        for i, line in enumerate(lines):
            if line.startswith(":CUSTOM_ID:"):
                assert line.split()[1] not in found, f"{line} is in two places"
                found[line.split()[1]] = lines[i - 1].split()[1]
    return found


class TestLayout:
    def test_the_pages_are_where_the_numbers_say(self, tmp_path, world):
        slurp(world, tmp_path, category=1)
        slurp(world, tmp_path, "agenda", NOW.replace(hour=13), event=[2], detail="agenda", category=[])
        files = make(tmp_path)
        assert {"agenda/favorites.org", "agenda/managing.org", "presentations/index.org",
                "presentations/fnal/index.org"} <= files.keys()
        assert {f"presentations/fnal/category/{n}.org" for n in (1, 2, 3)} <= files.keys()
        assert "presentations/fnal/event/0000/2/event.org" in files  # its agenda was kept
        assert "presentations/fnal/event/0000/1/event.org" not in files  # only the event itself was

    def test_a_category_page_says_where_it_is_and_what_is_in_it(self, tmp_path, world):
        slurp(world, tmp_path)
        files = make(tmp_path)
        page = files["presentations/fnal/category/2.org"]
        assert "#+title: Category 2 (fnal)" in page
        assert ":CUSTOM_ID: indico_fnal_cat2" in page
        assert "[[file:1.org][Category 1]]" in page  # the category above it
        assert "[[file:../index.org][fnal]]" in page
        assert "*** 2025 (1)" in page and "Old meeting" in page
        assert "[[https://" in page  # no page for the event yet: it links to the site
        top = files["presentations/fnal/category/1.org"]
        assert "[[file:2.org][Category 2]]" in top and "[[file:3.org][Category 3]]" in top

    def test_an_event_with_an_agenda_is_linked_to_its_page_not_the_site(self, tmp_path, world):
        slurp(world, tmp_path, detail="agenda")
        files = make(tmp_path)
        line = next(line for line in files["presentations/fnal/category/3.org"].splitlines() if "My workshop" in line)
        assert "[[file:../event/0000/2/event.org::#indico_fnal_e2][My workshop]]" in line

    def test_an_event_page_has_the_event_and_its_talks(self, tmp_path, world):
        slurp(world, tmp_path, detail="agenda", mine=True)
        page = make(tmp_path)["presentations/fnal/event/0000/2/event.org"]
        assert page.startswith("# This file is AUTOGENERATED")
        assert "#+title: My workshop" in page
        event = entry(page, "My workshop")
        assert ":CUSTOM_ID: indico_fnal_e2\n" in event and ":EVENT_ID: 2" in event and ":mine:" in event.splitlines()[0]
        assert "Chairs: Doe, Jane" in event
        assert "[[file:../../../category/3.org][Category 3]]" in event
        talk = entry(page, "My talk")
        assert ":CUSTOM_ID: indico_fnal_e2_c20" in talk and "Speakers: Viren, Brett" in talk
        assert "** " in talk.splitlines()[0] or talk.startswith("**")

    def test_nothing_is_written_that_was_not_asked_for(self, tmp_path, world):
        slurp(world, tmp_path)
        files = make(tmp_path)
        assert all(not name.startswith("..") for name in files)
        assert not [p for p in (tmp_path / "out").rglob("*") if p.name.endswith(".orger-tmp")]


class TestAgenda:
    def test_favorites_are_the_events_coming_up_in_those_categories(self, tmp_path, world):
        slurp(world, tmp_path, favorites=True, category=[], until="2027-12-31", since=soon(-60))
        text = make(tmp_path)["agenda/favorites.org"]
        assert "#+category: Indico" in text
        assert "Next week favorite" in text
        assert "Running now" in text  # it began yesterday and is still on
        assert "Months away favorite" not in text  # beyond the horizon
        assert "Long over favorite" not in text
        assert "Not a favorite" not in text  # category 5 is not below a favorite
        assert "Managed one" in text  # category 3 is below favorite 1

    def test_an_item_is_an_active_timestamp_for_org_agenda(self, tmp_path, world):
        slurp(world, tmp_path, favorites=True, category=[], since=soon(-60))
        text = make(tmp_path)["agenda/favorites.org"]
        week = entry(text, "Next week favorite")
        assert re.match(rf"\* <{soon(7)} \w{{3}} \d\d:\d\d> \[\[http", week.splitlines()[0]), week  # it has no end time
        assert ":fnal:" in week.splitlines()[0]
        assert ":CATEGORY: Category 1 » Category 2" in week
        away = entry(text, "Managed one")  # two days: a range
        assert re.match(r"\* <\d{4}-\d\d-\d\d \w{3} \d\d:\d\d>--<\d{4}-\d\d-\d\d \w{3} \d\d:\d\d> ", away)

    def test_the_horizon_is_the_number_of_days_ahead(self, tmp_path, world):
        slurp(world, tmp_path, favorites=True, category=[], since=soon(-60))
        assert "Months away favorite" not in make(tmp_path)["agenda/favorites.org"]
        assert "Months away favorite" in make(tmp_path, "--horizon", "250")["agenda/favorites.org"]
        assert "Next week favorite" not in make(tmp_path, "--horizon", "3")["agenda/favorites.org"]

    def test_the_horizon_can_be_configured(self, tmp_path, world):
        slurp(world, tmp_path, favorites=True, category=[], since=soon(-60))
        (tmp_path / "config" / "orgface").mkdir(parents=True)
        (tmp_path / "config" / "orgface" / "config.toml").write_text("[orger.indico]\nhorizon = 250\n")
        assert "Months away favorite" in make(tmp_path)["agenda/favorites.org"]

    def test_managed_categories_have_their_own_file(self, tmp_path, world):
        slurp(world, tmp_path, favorites=True, managing=True, category=[], since=soon(-60))
        files = make(tmp_path)
        managing = files["agenda/managing.org"]
        assert "Managed one" in managing
        assert "Next week favorite" not in managing  # category 2 is not below 3
        assert "Managed one" in files["agenda/favorites.org"]

    def test_an_item_links_to_its_event_page_when_there_is_one(self, tmp_path, world):
        slurp(world, tmp_path, favorites=True, category=[], since=soon(-60))
        slurp(world, tmp_path, "agenda", NOW.replace(hour=13), event=[15], detail="agenda", category=[])
        text = make(tmp_path)["agenda/favorites.org"]
        assert "[[file:../presentations/fnal/event/0000/15/event.org::#indico_fnal_e15][event page]]" in entry(text, "Running now")
        assert "event page" not in entry(text, "Next week favorite")

    def test_ids_are_not_those_of_the_event_pages(self, tmp_path, world):
        slurp(world, tmp_path, favorites=True, managing=True, category=[], since=soon(-60), detail="agenda")
        files = make(tmp_path)
        assert "Managed one" in files["agenda/favorites.org"] and "Managed one" in files["agenda/managing.org"]
        mapping = ids(files)  # fails if a CUSTOM_ID is in two places
        assert len(set(mapping.values())) == len(mapping)

    def test_with_no_favorites_known_the_file_is_there_and_empty(self, tmp_path, world):
        slurp(world, tmp_path)
        text = make(tmp_path)["agenda/favorites.org"]
        assert "#+title: Indico: favorites" in text and "\n* " not in text


def test_the_timestamps_org_agenda_reads(monkeypatch):
    import time

    from orger.modules.indico import _when

    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    try:
        utc = UTC
        at = datetime(2026, 10, 21, 10, 0, tzinfo=utc)
        assert _when(at, None) == "<2026-10-21 Wed 10:00>"
        assert _when(at, at) == "<2026-10-21 Wed 10:00>"
        assert _when(at, at.replace(hour=11, minute=30)) == "<2026-10-21 Wed 10:00-11:30>"
        assert _when(at, at.replace(day=23, hour=17)) == "<2026-10-21 Wed 10:00>--<2026-10-23 Fri 17:00>"
        # the time zone of the computer, not the event's
        assert _when(datetime(2026, 10, 21, 23, 30, tzinfo=utc), None) == "<2026-10-21 Wed 23:30>"
        monkeypatch.setenv("TZ", "Asia/Tokyo")
        time.tzset()
        assert _when(datetime(2026, 10, 21, 23, 30, tzinfo=utc), None) == "<2026-10-22 Thu 08:30>"
    finally:
        monkeypatch.undo()
        time.tzset()


class TestStability:
    def test_ids_are_unique_valid_and_the_same_every_time(self, tmp_path, world):
        slurp(world, tmp_path, detail="agenda", materials="all", favorites=True, managing=True)
        first = make(tmp_path)
        mapping = ids(first)
        assert len(mapping) > 10
        assert len(set(mapping.values())) == len(mapping)
        for identifier in mapping.values():
            assert uuid.UUID(identifier)
        for custom in mapping:
            assert re.fullmatch(r"[A-Za-z0-9_.-]+", custom)
        assert make(tmp_path) == first

    def test_every_link_between_the_files_finds_its_target(self, tmp_path, world):
        slurp(world, tmp_path, detail="agenda", favorites=True, managing=True)
        files = make(tmp_path)
        customs = {name: set(re.findall(r"^:CUSTOM_ID: (\S+)$", text, re.MULTILINE)) for name, text in files.items()}
        count = 0
        for name, text in files.items():
            for target, anchor in re.findall(r"\[\[file:([^\]:]+?)(?:::#([^\]]+))?\]", text):
                if target.startswith(("~", "/")):
                    continue
                path = os.path.normpath(os.path.join(os.path.dirname(name), target))
                assert path in files, f"{name} links to {target}, which is not made"
                if anchor:
                    assert anchor in customs[path], f"{name} links to #{anchor}, which {path} does not have"
                count += 1
        assert count > 10

    def test_nothing_is_written_again_when_nothing_changed(self, tmp_path, world):
        slurp(world, tmp_path, detail="agenda")
        make(tmp_path)
        out = tmp_path / "out"
        before = {p: p.stat().st_mtime_ns for p in out.rglob("*") if p.is_file()}
        make(tmp_path)
        assert {p: p.stat().st_mtime_ns for p in out.rglob("*") if p.is_file()} == before

    def test_what_was_made_keeps_its_paths_and_ids_as_views_are_added(self, tmp_path, world):
        slurp(world, tmp_path, "events")
        before_files = make(tmp_path)
        before = ids(before_files)
        slurp(world, tmp_path, "agendas", NOW.replace(hour=13), category=1, detail="agenda", materials="all")
        slurp(world, tmp_path, "more", NOW.replace(hour=14), event=[4])
        after_files = make(tmp_path)
        after = ids(after_files)
        assert before.keys() <= after.keys()
        assert all(after[custom] == identifier for custom, identifier in before.items())
        assert before_files.keys() <= after_files.keys()  # every file there was is still made
        assert "indico_fnal_e2_c20" in after
        assert "indico_fnal_cat5" in after  # event 4 is in it, though it has no page of its own

    def test_an_event_moved_to_another_category_keeps_its_page(self, tmp_path, world):
        slurp(world, tmp_path, detail="agenda")
        first = make(tmp_path)
        world.events[2].category = 2  # it was in 3
        world.events[2].record["categoryId"] = 2
        slurp(world, tmp_path, "later", NOW.replace(hour=13), detail="agenda", category=1)
        second = make(tmp_path)
        assert "presentations/fnal/event/0000/2/event.org" in first and "presentations/fnal/event/0000/2/event.org" in second
        assert ":CUSTOM_ID: indico_fnal_e2\n" in second["presentations/fnal/event/0000/2/event.org"]
        assert "My workshop" in second["presentations/fnal/category/2.org"]
        assert ids(first)["indico_fnal_e2"] == ids(second)["indico_fnal_e2"]

    def test_files_are_read_only_and_what_is_beside_them_is_left_alone(self, tmp_path, world):
        slurp(world, tmp_path, detail="agenda")
        files = make(tmp_path)
        out = tmp_path / "out"
        assert not os.access(out / "agenda" / "favorites.org", os.W_OK)
        beside = out / "presentations" / "fnal" / "event" / "0000" / "2" / "a200-mine.org"
        beside.write_text("text made by something else\n")
        make(tmp_path)
        assert beside.read_text() == "text made by something else\n"
        assert files.keys() <= tree(tmp_path).keys()


class TestFiles:
    def test_a_downloaded_file_is_an_attachment_of_the_event(self, tmp_path, world):
        slurp(world, tmp_path, detail="agenda", materials="mine")
        page = make(tmp_path)["presentations/fnal/event/0000/2/event.org"]
        event = entry(page, "My workshop")
        data = (tmp_path / "data" / "files" / "fnal" / "e2").as_posix()
        assert f":ATTACH_DIR: {data}" in event and ":ATTACH_DIR_INHERIT: t" in event
        talk = entry(page, "My talk")
        assert re.search(r"- mine\.pdf \(11 B\) :: \[\[attachment:a200-[0-9a-f]{12}/mine\.pdf\]\[file\]\] \[\[http", talk)
        assert "- [[https://example.org/slides][slides]]" in talk  # a link is just a link

    def test_a_file_not_downloaded_says_so_and_links_the_site(self, tmp_path, world):
        slurp(world, tmp_path, detail="agenda", materials="mine")
        page = make(tmp_path)["presentations/fnal/event/0000/2/event.org"]
        assert re.search(r"- theirs\.pdf \(\d+ B\) not downloaded :: \[\[http", entry(page, "Their talk"))

    def test_the_text_of_a_file_is_linked_when_it_has_been_made(self, tmp_path, world):
        slurp(world, tmp_path, detail="agenda", materials="mine")
        first = make(tmp_path)["presentations/fnal/event/0000/2/event.org"]
        assert "[[file:a200-mine.org][text]]" not in first
        (tmp_path / "out" / "presentations" / "fnal" / "event" / "0000" / "2" / "a200-mine.org").write_text("* Text\n")
        second = make(tmp_path)["presentations/fnal/event/0000/2/event.org"]
        assert "[[file:a200-mine.org][text]]" in entry(second, "My talk")


class TestCommand:
    def test_the_directory_can_be_printed_instead(self, tmp_path, world):
        slurp(world, tmp_path, detail="agenda")
        result = orgface(tmp_path, "--stdout")
        assert result.returncode == 0, result.stderr
        assert "# ==== agenda/favorites.org" in result.stdout and "# ==== presentations/fnal/event/0000/2/event.org" in result.stdout
        assert not (tmp_path / "indico").exists()

    def test_without_a_journal_the_error_says_so(self, tmp_path, world):
        result = orgface(tmp_path, "--to", str(tmp_path / "out"))
        assert "no Indico journal" in result.stdout + result.stderr

    def test_an_output_that_is_a_file_is_an_error_not_a_traceback(self, tmp_path, world):
        slurp(world, tmp_path)
        (tmp_path / "afile").write_text("x")
        result = orgface(tmp_path, "--to", str(tmp_path / "afile"))
        assert result.returncode != 0
        assert "Traceback" not in result.stderr
