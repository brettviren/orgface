# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""The InspireHEP source: ``slurp inspirehep`` and ``orger inspirehep``.

The API is a stand-in server on localhost (``fake_inspire``), so the client
that runs is the real one.  The org side runs in a separate process against
real HPI and orger, because HPI keeps its configuration in module globals
that one process can only set once.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import uuid
from datetime import UTC, date, datetime
from pathlib import Path

import fake_inspire as fake
import pytest
from click.testing import CliRunner

from orgface.cli import main
from orgface.sources.inspirehep import core
from orgface.sources.inspirehep.client import Client, InspireError


@pytest.fixture
def world():
    with fake.author_world() as server:
        yield server


@pytest.fixture
def client(world) -> Client:
    return Client(world.url, pause=0, sleep=lambda seconds: None)


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


class TestClientUrl:
    def test_encodes_what_the_api_insists_on(self):
        url = Client("https://x/api/").url("seminars", q="speakers.record.$ref:7 or a b")
        assert url == "https://x/api/seminars?q=speakers.record.%24ref%3A7%20or%20a%20b"

    def test_a_list_is_joined_with_commas_and_none_is_left_out(self):
        url = Client("https://x/api").url("/literature/", fields=["a", "b"], sort=None, size=5)
        assert url == "https://x/api/literature?fields=a,b&size=5"


class TestClientSearch:
    def test_follows_the_pages_to_the_end(self, world, client):
        hits = list(client.search("literature", f"authors.recid:{fake.AUTHOR}"))
        assert [h["id"] for h in hits] == ["3", "2", "1"]
        pages = [r for r in world.requests if r.startswith("/api/literature")]
        assert len(pages) == 2

    def test_sends_the_query_encoded(self, world, client):
        list(client.search("seminars", f"speakers.record.$ref:{fake.AUTHOR}"))
        assert "%24ref" in world.requests[0]
        assert world.queries == [("seminars", f"speakers.record.$ref:{fake.AUTHOR}")]

    def test_a_next_page_on_another_host_is_not_followed(self, world, client):
        world.next_host = "elsewhere.example"
        with pytest.raises(InspireError, match="another host"):
            list(client.search("literature", f"authors.recid:{fake.AUTHOR}"))
        assert not any("elsewhere" in r for r in world.requests)

    def test_a_search_with_no_hits_is_empty(self, client):
        assert list(client.search("authors", "ids.value:nobody")) == []


class TestClientRetries:
    def test_a_rate_limit_is_waited_out_for_as_long_as_the_server_says(self, world):
        waits: list[float] = []
        client = Client(world.url, pause=0, sleep=waits.append)
        world.failures["authors/1001"] = [(429, 3)]
        assert client.record("authors", fake.AUTHOR)["id"] == str(fake.AUTHOR)
        assert 3.0 in waits

    def test_a_server_error_is_tried_again(self, world):
        client = Client(world.url, pause=0, sleep=lambda seconds: None)
        world.failures["authors/1001"] = [503, 502]
        assert client.record("authors", fake.AUTHOR)["id"] == str(fake.AUTHOR)
        assert len([r for r in world.requests if r.endswith("authors/1001")]) == 3

    def test_it_gives_up_after_the_retries_and_says_what_happened(self, world):
        client = Client(world.url, pause=0, retries=2, sleep=lambda seconds: None)
        world.failures["authors/1001"] = [429, 429, 429, 429]
        with pytest.raises(InspireError, match="429"):
            client.record("authors", fake.AUTHOR)
        assert len([r for r in world.requests if r.endswith("authors/1001")]) == 3

    def test_a_missing_record_is_not_tried_again(self, world, client):
        with pytest.raises(InspireError, match="404.*PID does not exist"):
            client.record("experiments", 999)
        assert len(world.requests) == 1

    def test_a_server_that_is_not_there_is_an_error_not_a_traceback(self):
        client = Client("http://127.0.0.1:1/api", pause=0, retries=1, sleep=lambda seconds: None)
        with pytest.raises(InspireError):
            client.record("authors", 1)


class TestAuthorId:
    @pytest.mark.parametrize("who", ["1001", " 1001 ", "https://inspirehep.net/authors/1001", "https://inspirehep.net/authors/1001?ui-citation-summary=true"])
    def test_a_number_or_the_page_of_one_needs_no_lookup(self, world, client, who):
        assert core.author_id(client, who) == 1001
        assert world.requests == []

    def test_a_bai_is_looked_up(self, client):
        assert core.author_id(client, "R.Roe.1") == 1001

    def test_an_orcid_is_looked_up_even_as_a_url(self, client):
        assert core.author_id(client, "https://orcid.org/0000-0001-2345-6789") == 1001

    def test_nobody_is_an_error(self, client):
        with pytest.raises(core.InspireHEPError, match="nobody"):
            core.author_id(client, "nobody")

    def test_two_people_are_an_error_that_names_them(self, client):
        with pytest.raises(core.InspireHEPError, match="ambiguous.*Roe, Richard.*Poe, Edgar"):
            core.author_id(client, "Roe")


class TestExport:
    def test_gathers_everything_about_the_author(self, client):
        dump = core.export(client, "R.Roe.1", now=datetime(2026, 10, 18, 12, 0, tzinfo=UTC))
        assert dump["format"] == core.FORMAT
        assert dump["fetched"] == "2026-10-18T12:00:00+00:00"
        assert dump["author_id"] == fake.AUTHOR
        assert dump["author"]["metadata"]["name"]["value"] == "Roe, Richard"
        assert [r["id"] for r in dump["literature"]] == ["3", "2", "1"]
        assert [r["id"] for r in dump["seminars"]] == ["4001"]
        assert [r["id"] for r in dump["students"]] == [str(fake.STUDENT)]
        assert dump["summary"]["h-index"]["value"]["all"] == 2

    def test_keeps_the_records_as_given_minus_the_noise(self, client):
        dump = core.export(client, "1001")
        assert set(dump["literature"][0]) == {"id", "created", "updated", "metadata"}

    def test_fetches_the_experiments_and_institutions_the_records_refer_to(self, client):
        dump = core.export(client, "1001")
        # one from the profile and papers, one only from a paper; the third, from the profile, is gone
        assert sorted(r["id"] for r in dump["experiments"]) == [str(fake.EXPERIMENT), str(fake.OTHER_EXPERIMENT)]
        assert sorted(r["id"] for r in dump["institutions"]) == [str(fake.INSTITUTION), str(fake.SCHOOL)]

    def test_a_record_that_is_gone_is_skipped_not_fatal(self, client, caplog):
        core.export(client, "1001")
        assert any(str(fake.GONE) in r.message for r in caplog.records)

    def test_can_be_limited_and_the_rest_is_not_even_asked_for(self, world, client):
        dump = core.export(client, "1001", include=["seminars"])
        assert set(dump) == {"format", "fetched", "source", "author_id", "author", "seminars"}
        assert {c for c, _ in world.queries} == {"seminars"}

    def test_an_unknown_part_is_refused_before_asking(self, world, client):
        with pytest.raises(core.InspireHEPError, match="nonsense.*literature"):
            core.export(client, "1001", include=["nonsense"])
        assert world.requests == []

    def test_a_failing_api_is_reported_as_this_sources_error(self, world, client):
        world.failures["authors/1001"] = [404]
        with pytest.raises(core.InspireHEPError, match="404"):
            core.export(client, "1001")

    def test_a_deleted_author_is_refused(self, world, client):
        world.records["authors"][fake.AUTHOR]["metadata"]["deleted"] = True
        with pytest.raises(core.InspireHEPError, match="deleted"):
            core.export(client, "1001")

    def test_reports_its_progress(self, client):
        said: list[str] = []
        core.export(client, "1001", progress=said.append)
        assert said[0] == "author 1001" and "literature" in said


class TestReferences:
    def test_collects_the_numbers_once_and_in_order(self):
        records = [
            {"metadata": {"collaborations": [{"record": fake.ref("experiments", 5)}, {"value": "no record"}]}},
            {"metadata": {"collaborations": [{"record": fake.ref("experiments", 5)}], "accelerator_experiments": [{"record": fake.ref("experiments", 2)}]}},
            {"metadata": {"positions": [{"record": fake.ref("institutions", 9)}]}},
        ]
        assert core.referenced(records, "experiments", "collaborations", "accelerator_experiments") == [2, 5]


class TestSlurpCommand:
    def run(self, runner, tmp_path, world, *args, config="", env=None):
        path = tmp_path / "c.toml"
        path.write_text(f'[slurp.inspirehep]\nurl = "{world.url}"\npause = 0\n{config}')
        return runner.invoke(
            main, ["-c", str(path), "slurp", "inspirehep", "-d", str(tmp_path / "dumps"), *args], env=env
        )

    def test_writes_the_dump_and_says_where(self, runner, tmp_path, world):
        result = self.run(runner, tmp_path, world, "--author", "R.Roe.1")
        assert result.exit_code == 0, result.output
        written = Path(result.stdout.strip())
        assert written.parent == tmp_path / "dumps"
        assert written.name == f"inspirehep-{date.today().isoformat()}.json"  # noqa: DTZ011
        assert json.loads(written.read_text())["author_id"] == fake.AUTHOR

    def test_only_the_dump_is_in_the_directory(self, runner, tmp_path, world):
        self.run(runner, tmp_path, world, "--author", "1001")
        assert len(list((tmp_path / "dumps").iterdir())) == 1

    def test_the_author_comes_from_the_environment_or_the_file_or_the_command_line(self, runner, tmp_path, world):
        env = {"ORGFACE_SLURP_INSPIREHEP_AUTHOR": "not-a-person"}
        failed = self.run(runner, tmp_path, world, env=env)
        assert failed.exit_code == 1 and "not-a-person" in failed.output
        from_file = self.run(runner, tmp_path, world, config='author = "1001"\n', env=env)
        assert from_file.exit_code == 0, from_file.output
        from_cli = self.run(runner, tmp_path, world, "--author", "1001", config='author = "not-a-person"\n')
        assert from_cli.exit_code == 0, from_cli.output

    def test_without_an_author_it_says_where_to_put_one(self, runner, tmp_path, world):
        result = self.run(runner, tmp_path, world)
        assert result.exit_code == 1
        assert "ORGFACE_SLURP_INSPIREHEP_AUTHOR" in result.output and "author" in result.output
        assert world.requests == []

    def test_include_limits_the_dump(self, runner, tmp_path, world):
        result = self.run(runner, tmp_path, world, "--author", "1001", "--include", "seminars")
        assert "literature" not in json.loads(Path(result.stdout.strip()).read_text())

    def test_an_unknown_part_is_an_error_not_a_traceback(self, runner, tmp_path, world):
        result = self.run(runner, tmp_path, world, "--author", "1001", "--include", "nonsense")
        assert result.exit_code == 1 and "literature" in result.output
        assert result.exception is None or isinstance(result.exception, SystemExit)

    def test_the_default_directory_is_under_the_xdg_data_directory(self, runner, tmp_path, world, monkeypatch):
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        config = tmp_path / "c.toml"
        config.write_text(f'[slurp.inspirehep]\nurl = "{world.url}"\npause = 0\nauthor = "1001"\n')
        result = runner.invoke(main, ["-c", str(config), "slurp", "inspirehep"])
        assert result.exit_code == 0, result.output
        assert Path(result.stdout.strip()).parent == tmp_path / "data/orgface/slurp/inspirehep"

    def test_a_setting_in_the_wrong_table_is_noticed(self, runner, tmp_path, world):
        result = self.run(runner, tmp_path, world, "--author", "1001", config="")
        config = tmp_path / "c.toml"
        config.write_text('[slurp.inspirehep]\npandoc = false\n')
        result = runner.invoke(main, ["-c", str(config), "slurp", "inspirehep", "--author", "1"])
        assert result.exit_code != 0 and "pandoc" in result.output


class TestListing:
    def test_both_halves_are_listed(self, runner):
        for kind in ("slurp", "orger"):
            result = runner.invoke(main, [kind, "--list"])
            assert "inspirehep" in result.output and "github" in result.output

    def test_slurping_needs_nothing_installed(self):
        from orgface.sources import registry

        assert registry("slurp")["inspirehep"].requires == ()
        assert registry("orger")["inspirehep"].requires == ("orger", "my")

    def test_the_help_comes_without_arguments_to_orger(self, runner):
        assert "Usage:" in runner.invoke(main, ["orger", "inspirehep", "-h"]).output


# -- the org side, against real HPI and orger


def _orger_has_inspirehep() -> bool:
    try:
        import importlib.util

        return importlib.util.find_spec("orger.modules.inspirehep") is not None and importlib.util.find_spec("my.inspirehep.export") is not None
    except (ImportError, ValueError):
        return False


needs_orger_module = pytest.mark.skipif(
    not _orger_has_inspirehep(),
    reason="HPI's my.inspirehep and orger's modules.inspirehep are not installed (see skills/add-source)",
)


@needs_orger_module
class TestOrgerInspirehep:
    @pytest.fixture
    def account(self, tmp_path, client):
        dumps = tmp_path / "dumps"
        core.write_dump(core.export(client, "1001"), dumps, date(2026, 10, 18))
        hpi = tmp_path / "hpi"
        (hpi / "my" / "config").mkdir(parents=True)
        (hpi / "my" / "config" / "__init__.py").write_text(
            f"class inspirehep:\n    export_path = {str(dumps)!r}\n"
        )
        return hpi

    def orgface(self, tmp_path, *args):
        env = {
            **os.environ,
            "XDG_CACHE_HOME": str(tmp_path / "cache"),
            "XDG_CONFIG_HOME": str(tmp_path / "config"),
            "MY_CONFIG": str(tmp_path / "hpi"),
        }
        env.pop("PYTHONPATH", None)
        return subprocess.run(
            [sys.executable, "-c", "from orgface import main; main()", *args],
            capture_output=True, text=True, cwd=tmp_path, env=env, check=False,
        )

    def test_makes_an_org_file_of_the_author(self, tmp_path, account):
        result = self.orgface(tmp_path, "orger", "inspirehep", "--no-pandoc", "--to", "out.org")
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "out.org"
        text = (tmp_path / "out.org").read_text()
        assert "* Richard Roe" in text
        assert "Lab, Senior" in text and "School, PhD" in text
        assert "Poe, Edgar" in text
        assert "[[https://inspirehep.net/experiments/2001][Experiment One]]" in text
        assert "Publications (3)" in text and "Seminars (1)" in text and "Students (1)" in text
        assert "[2022-01-01" in text  # a paper dated only by year

    def test_an_output_that_cannot_be_written_is_an_error_not_a_traceback(self, tmp_path, account):
        result = self.orgface(tmp_path, "orger", "inspirehep", "--no-pandoc", "--to", "no/such/dir/out.org")
        assert result.returncode == 1
        assert "no/such/dir/out.org" in result.stderr
        assert "Traceback" not in result.stderr

    @staticmethod
    def entry(text, heading):
        """The lines of the entry whose heading contains ``heading``, up to the next heading."""
        lines = text.splitlines()
        start = next(i for i, line in enumerate(lines) if line.startswith("*") and heading in line)
        end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("*")), len(lines))
        return "\n".join(lines[start:end])

    def test_entries_have_ids_to_link_to(self, tmp_path, account):
        text = self.orgface(tmp_path, "orger", "inspirehep", "--no-pandoc", "--stdout").stdout
        ids = re.findall(r"^:ID: (\S+)$", text, re.MULTILINE)
        custom = re.findall(r"^:CUSTOM_ID: (\S+)$", text, re.MULTILINE)
        assert len(ids) == len(set(ids)) > 5
        assert len(custom) == len(set(custom))
        for identifier in ids:
            assert uuid.UUID(identifier)

    def test_a_publication_is_named_by_its_texkey(self, tmp_path, account):
        text = self.orgface(tmp_path, "orger", "inspirehep", "--no-pandoc", "--stdout").stdout
        assert ":CUSTOM_ID: Doe_1abc" in self.entry(text, "First")
        assert ":TEXKEY: Doe:1abc" in self.entry(text, "First")
        assert ":CUSTOM_ID: inspire_3" in self.entry(text, "Third")  # no texkey

    def test_an_experiment_is_named_by_its_sanitized_name(self, tmp_path, account):
        text = self.orgface(tmp_path, "orger", "inspirehep", "--no-pandoc", "--stdout").stdout
        assert ":CUSTOM_ID: ExpOne" in self.entry(text, "Experiment One")

    def test_an_experiment_lists_its_papers_as_links_to_their_entries(self, tmp_path, account):
        text = self.orgface(tmp_path, "orger", "inspirehep", "--no-pandoc", "--stdout").stdout
        listed = self.entry(text, "Experiment One")
        assert "Papers:" in listed
        assert re.search(r"^ - \[2020-05-06 \w+\] \[\[#Doe_1abc\]\[First\]\]$", listed, re.MULTILINE)
        assert "Second" not in listed  # signed with another collaboration

    def test_every_internal_link_finds_its_entry(self, tmp_path, account):
        text = self.orgface(tmp_path, "orger", "inspirehep", "--no-pandoc", "--stdout").stdout
        targets = set(re.findall(r"^:CUSTOM_ID: (\S+)$", text, re.MULTILINE))
        links = re.findall(r"\[\[#([^\]]+)\]", text)
        assert links
        assert set(links) <= targets

    def test_the_ids_are_the_same_every_time_the_file_is_made(self, tmp_path, account):
        first = self.orgface(tmp_path, "orger", "inspirehep", "--no-pandoc", "--stdout").stdout
        second = self.orgface(tmp_path, "orger", "inspirehep", "--no-pandoc", "--stdout").stdout
        assert first == second

    def test_can_print_instead(self, tmp_path, account):
        result = self.orgface(tmp_path, "orger", "inspirehep", "--no-pandoc", "--stdout")
        assert result.returncode == 0, result.stderr
        assert "Third" in result.stdout
        assert not list(tmp_path.glob("*.org"))

    def test_the_timestamp_style_is_taken_from_the_config(self, tmp_path, account):
        (tmp_path / "config" / "orgface").mkdir(parents=True)
        (tmp_path / "config" / "orgface" / "config.toml").write_text(
            '[orger.inspirehep]\npandoc = false\ntimestamps = "active"\n'
        )
        result = self.orgface(tmp_path, "orger", "inspirehep", "--stdout")
        assert result.returncode == 0, result.stderr
        assert "** <2022-01-01" in result.stdout

    def test_a_bad_dump_is_an_error_node_not_a_crash(self, tmp_path, account):
        dump = next((tmp_path / "dumps").iterdir())
        data = json.loads(dump.read_text())
        del data["literature"][0]["metadata"]["titles"]
        data["literature"][0]["metadata"].pop("control_number")
        dump.write_text(json.dumps(data))
        result = self.orgface(tmp_path, "orger", "inspirehep", "--no-pandoc", "--stdout")
        assert result.returncode == 0, result.stderr
        assert "ERROR!" in result.stdout
        assert "Publications (3)" in result.stdout

    def test_without_dumps_the_error_says_so(self, tmp_path, account):
        for dump in (tmp_path / "dumps").iterdir():
            dump.unlink()
        result = self.orgface(tmp_path, "orger", "inspirehep", "--no-pandoc", "--stdout")
        assert "no InspireHEP dumps" in result.stdout + result.stderr
