# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""The Indico source: ``slurp indico``.

The site is a stand-in server on localhost (``fake_indico``) with the habits
of a real one, so the client that runs is the real one.  The org side is in
``test_indico_org.py``, which needs HPI and orger.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, date, datetime
from hashlib import md5
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import fake_indico as fake
import pytest
from click.testing import CliRunner

from orgface.cli import main
from orgface.config import ConfigError, parse_size
from orgface.sources.indico import core
from orgface.sources.indico.client import Client, IndicoError, windows
from orgface.sources.indico.selection import (
    Instance,
    View,
    parse_instances,
    parse_views,
    when,
)

ME = fake.person("Viren, Brett", fake.EMAIL_HASH)
ELSE = fake.person("Doe, Jane", "0" * 32)

NOW = datetime(2026, 10, 18, 12, 0, tzinfo=UTC)


def site(extra: list | tuple = (), **options) -> fake.FakeIndico:
    """Three events in a small tree, one of them protected, one of them mine."""
    events = [
        fake.FakeEvent(
            1, "Old meeting", "2025-01-10", category=2,
            contributions=[fake.contribution(10, "Old talk", [ELSE], [fake.attachment(100, "old.pdf")])],
        ),
        fake.FakeEvent(
            2, "My workshop", "2026-03-04", "2026-03-06", category=3,
            chairs=[ELSE],
            contributions=[
                fake.contribution(20, "My talk", [ME], [fake.attachment(200, "mine.pdf"), fake.attachment(201, "slides", kind="link")]),
                fake.contribution(21, "Their talk", [ELSE], [fake.attachment(210, "theirs.pdf"), fake.attachment(211, "big.pdf", size=999)]),
            ],
            files=[fake.attachment(220, "minutes.pdf")],
        ),
        fake.FakeEvent(3, "Secret review", "2026-05-01", category=3, protected=True, chairs=[ME]),
        fake.FakeEvent(4, "Other category", "2026-06-01", category=5),
        *extra,
    ]
    return fake.FakeIndico(
        events,
        tree={1: 0, 2: 1, 3: 1, 5: 0},
        files={
            "/download/100": b"old", "/download/200": b"mine slides", "/download/210": b"theirs!!!!!",
            "/download/220": b"minutes", "/download/211": b"x" * 999,
        },
        **options,
    )


def with_downloads(server: fake.FakeIndico) -> fake.FakeIndico:
    """Give every file of every event the URL its bytes are served at."""
    for event in server.events.values():
        holders = [event.record, *event.contributions]
        for holder in holders:
            for folder in holder.get("folders", ()):
                for item in folder["attachments"]:
                    if item["type"] == "file":
                        item["download_url"] = f"{server.url}/download/{item['id']}"
                        item["checksum"] = md5(server.files.get(f"/download/{item['id']}", b"")).hexdigest()
    return server


@pytest.fixture
def server():
    with with_downloads(site()) as s:
        yield s


def instance(server, **options) -> Instance:
    return Instance(
        "fnal", server.url, emails=("bv@bnl.gov",), names=("Viren, Brett",), username="bv", **options
    )


def client(server, **options) -> Client:
    return Client(server.url, pause=0, sleep=lambda seconds: None, **options)


def settings(tmp_path: Path) -> dict:
    return {"directory": tmp_path / "indico", "pause": 0, "instance": None, "view": None}


def view(**options) -> View:
    return parse_views({"v": options})["v"]


def journal(path: Path) -> dict:
    return json.loads(path.read_text())


class TestSelection:
    def test_instances_are_read_strictly(self):
        found = parse_instances({"fnal": {"url": "https://i.fnal.gov/", "email": "A@B.c", "username": "bv", "names": ["X, Y"]}})
        assert found["fnal"] == Instance("fnal", "https://i.fnal.gov", emails=("a@b.c",), names=("X, Y",), username="bv")
        with pytest.raises(ConfigError, match="unknown key 'urll'"):
            parse_instances({"a": {"urll": "x"}})
        with pytest.raises(ConfigError, match="url is needed"):
            parse_instances({"a": {}})
        with pytest.raises(ConfigError, match="https://"):
            parse_instances({"a": {"url": "ftp://x"}})
        with pytest.raises(ConfigError, match="not a usable name"):
            parse_instances({"a~b": {"url": "https://x"}})
        with pytest.raises(ConfigError, match="must be a table"):
            parse_instances("fnal")

    def test_views_are_read_strictly(self):
        v = view(instance="fnal", category=[10, 11], event=5, detail="agenda", materials=True, types=[".PDF"], max_size="2MB")
        assert (v.instances, v.categories, v.events, v.materials) == (("fnal",), (10, 11), (5,), "all")
        assert (v.types, v.max_size, v.detail) == (("pdf",), 2_000_000, "agenda")
        for bad, message in [
            ({"detail": "all"}, "detail must be one of"),
            ({"materials": "some"}, "materials must be one of"),
            ({"title": "("}, "regular expression"),
            ({"since": "yesterday"}, "since"),
            ({"until": "incremental"}, "until"),
            ({"category": "ten"}, "number"),
            ({"mine": "yes"}, "true or false"),
            ({"window": 0}, "window"),
            ({"colour": "red"}, "unknown key 'colour'"),
        ]:
            with pytest.raises(ConfigError, match=message):
                view(**bad)

    def test_what_asks_for_the_agenda(self):
        assert not view().needs_agenda
        assert view(detail="agenda").needs_agenda
        assert view(mine=True).needs_agenda
        assert view(materials="mine").needs_agenda

    def test_a_view_may_name_only_instances_there_are(self):
        with pytest.raises(ConfigError, match="no instance 'bnl'"):
            parse_views({"v": {"instance": "bnl"}}, {"fnal": Instance("fnal", "https://x")})

    def test_days(self):
        today, last = date(2026, 10, 18), date(2026, 10, 1)
        assert when("all", today, last) is None
        assert when("today", today, last) == today
        assert when("2025-03-01", today, last) == date(2025, 3, 1)
        assert when("-90d", today, last) == date(2026, 7, 20)
        assert when("90d", today, last) == date(2026, 7, 20)
        assert when("+1w", today, last) == date(2026, 10, 25)
        assert when("incremental", today, last, incremental=True) == last
        assert when("incremental", today, None, incremental=True) is None
        with pytest.raises(ConfigError):
            when("incremental", today, last)
        with pytest.raises(ConfigError):
            when("next week", today, last)

    def test_sizes(self):
        assert (parse_size("50MB"), parse_size("1GiB"), parse_size(7), parse_size("none")) == (50_000_000, 1 << 30, 7, None)
        with pytest.raises(ConfigError):
            parse_size("lots")

    def test_choosing_what_to_run(self):
        instances = {"fnal": Instance("fnal", "https://f"), "bnl": Instance("bnl", "https://b")}
        views = parse_views({"a": {"instance": "fnal"}, "b": {}})
        assert [(i.name, v.name) for i, v in core.select(instances, views)] == [("fnal", "a"), ("fnal", "b"), ("bnl", "b")]
        assert [(i.name, v.name) for i, v in core.select(instances, views, ["b"], ["bnl"])] == [("bnl", "b")]
        extra = view(event=3)
        assert [v.name for _, v in core.select(instances, views, extra=extra)] == ["v", "v"]
        with pytest.raises(core.IndicoSourceError, match="no view 'c'"):
            core.select(instances, views, ["c"])
        with pytest.raises(core.IndicoSourceError, match="no instance 'x'"):
            core.select(instances, views, only=["x"])
        with pytest.raises(core.IndicoSourceError, match="nothing to slurp"):
            core.select(instances, {})


class TestWindows:
    def test_cover_the_days_without_gaps_or_overlap(self):
        found = list(windows(date(2025, 1, 1), date(2025, 1, 10), 4))
        assert found == [
            (date(2025, 1, 1), date(2025, 1, 4)),
            (date(2025, 1, 5), date(2025, 1, 8)),
            (date(2025, 1, 9), date(2025, 1, 10)),
        ]
        assert list(windows(date(2025, 2, 1), date(2025, 1, 1), 4)) == []

    def test_a_short_last_range_is_joined_to_the_one_before(self):
        # a year and two weeks is one range, not a year and a stub
        assert list(windows(date(2026, 10, 4), date(2027, 10, 18), 366)) == [(date(2026, 10, 4), date(2027, 10, 18))]
        # but a long enough one stands alone
        assert len(list(windows(date(2026, 1, 1), date(2027, 6, 30), 366))) == 2
        assert list(windows(date(2025, 1, 1), date(2025, 1, 9), 8)) == [(date(2025, 1, 1), date(2025, 1, 9))]
        assert list(windows(date(2025, 1, 1), date(2025, 1, 10), 8)) == [
            (date(2025, 1, 1), date(2025, 1, 8)),
            (date(2025, 1, 9), date(2025, 1, 10)),
        ]

    def test_the_beginning_of_time_is_one_range_up_to_2000(self):
        found = list(windows(None, date(2001, 3, 1), 366))
        assert found[0] == (date(1970, 1, 1), date(1999, 12, 31))
        assert found[1] == (date(2000, 1, 1), date(2001, 3, 1))  # the 60 days left over are joined to 2000
        assert list(windows(None, date(1985, 1, 1), 366)) == [(date(1970, 1, 1), date(1985, 1, 1))]


class TestClient:
    def test_lists_a_category_and_everything_below_it(self, server):
        paths: dict = {}
        found = list(client(server).events(1, date(2025, 1, 1), date(2026, 12, 31), paths=paths))
        assert sorted(e["id"] for e in found) == ["1", "2"]  # 3 is protected, 4 is in another category
        assert paths["2"] == [
            {"id": 0, "title": "Home"}, {"id": 1, "title": "Category 1"}, {"id": 2, "title": "Category 2"},
        ]

    def test_an_event_overlapping_the_days_counts(self, server):
        found = list(client(server).events(0, date(2026, 3, 6), date(2026, 3, 6)))
        assert [e["id"] for e in found] == ["2"]

    def test_short_pages_do_not_end_the_listing(self):
        # five visible events, each behind 1500 that cannot be seen: pages of
        # 1000 are empty, then hold one, and the listing must go on regardless
        events = [fake.FakeEvent(n, f"E{n}", "2026-01-01", category=1) for n in range(1, 6)]
        with fake.FakeIndico(events, tree={1: 0}, padding=1500) as server:
            found = list(client(server).events(0, date(2026, 1, 1), date(2026, 1, 1)))
            assert sorted(e["id"] for e in found) == ["1", "2", "3", "4", "5"]
            assert len(server.requests) > 7

    def test_pages_are_no_longer_than_the_site_allows(self, server):
        list(client(server).events(0, date(2026, 1, 1), date(2026, 1, 2), "events"))
        list(client(server).events(0, date(2026, 1, 1), date(2026, 1, 2), "sessions"))
        limits = [dict(parse_qsl(urlsplit(r).query)).get("limit") for r in server.requests]
        assert limits[0] == "1000"
        assert "100" in limits
        assert not any(r for r in server.requests if "400" in r)

    def test_events_by_number_come_a_few_to_a_request(self, server):
        found = list(client(server).events_by_number([1, 2, 99, 3], batch=2))
        assert sorted(e["id"] for e in found) == ["1", "2"]  # 99 is not there, 3 is protected
        assert [urlsplit(r).path for r in server.requests] == ["/export/event/1-2.json", "/export/event/99-3.json"]
        assert client(server).event(99) is None

    def test_anonymous_sees_no_one_and_says_so(self, server):
        assert not client(server).authenticated
        assert client(server).who() is None

    def test_a_token_is_sent_as_a_bearer_token(self):
        with site(token="indp_secret") as server:
            c = client(server, token="indp_secret")
            assert c.authenticated
            assert c.who()["full_name"] == "Brett Viren"
            assert server.headers[-1]["Authorization"] == "Bearer indp_secret"
            assert [e["id"] for e in c.events(0, date(2026, 5, 1), date(2026, 5, 1))] == ["3"]  # the protected one

    def test_an_api_key_is_sent_as_a_parameter(self):
        with site(api_key="K") as server:
            c = client(server, api_key="K")
            assert c.who()["id"] == 7
            assert "apikey=K" in server.requests[-1]

    def test_a_secret_key_signs_the_request(self):
        c = Client("https://x", api_key="K", secret_key="S", clock=lambda: 1000.0)
        url = c.url("export/categ/0.json", detail="events", limit=1)
        query = dict(parse_qsl(urlsplit(url).query))
        sent = query.pop("signature")
        assert query["timestamp"] == "1000" and query["apikey"] == "K"
        expect = hmac.new(
            b"S", b"/export/categ/0.json?apikey=K&detail=events&limit=1&timestamp=1000", hashlib.sha1
        ).hexdigest()
        assert sent == expect

    def test_a_refused_user_agent_is_reported_by_the_status(self):
        with site(refused_agents=("orgface",)) as server:
            with pytest.raises(IndicoError, match="403"):
                client(server).who()
            assert client(server, user_agent="curl/8").who() is None

    def test_a_refusal_that_is_not_the_sites_own_words_is_tried_again_and_described(self, server):
        server.refused = {1}
        server.refusals = 2
        found = list(client(server).events_by_number([1, 2]))
        assert sorted(e["id"] for e in found) == ["1", "2"]  # the gateway let it through at the third try
        assert len(server.requests) == 3
        server.refusals = None
        c = client(server, retries=1)
        list(c.events_by_number([1]))
        message = c.denied["1"]
        assert "403" in message
        assert "Attention Required" in message
        assert "not in the service's own words" in message

    def test_a_refusal_in_the_sites_own_words_is_final(self, server):
        server.failures["/api/user/"] = [403, 403, 403]
        with pytest.raises(IndicoError, match=r"403 .*go away"):
            client(server).who()
        assert len(server.requests) == 1

    def test_the_events_a_site_refuses_are_set_aside_and_the_rest_come(self):
        events = [fake.FakeEvent(n, f"E{n}", "2026-01-01", category=1) for n in range(1, 8)]
        with fake.FakeIndico(events, tree={1: 0}) as server:
            server.refused = {5}
            c = client(server)
            found = list(c.events_by_number(range(1, 8), batch=7))
            assert sorted(int(e["id"]) for e in found) == [1, 2, 3, 4, 6, 7]
            assert list(c.denied) == ["5"]
            assert len(server.requests) < 30  # a bad event does not make for minutes of waiting

    def test_a_site_that_does_not_answer_is_not_asked_in_pieces(self):
        silent = Client("http://127.0.0.1:1", pause=0, retries=0, sleep=lambda seconds: None)
        with pytest.raises(IndicoError):
            list(silent.events_by_number(range(1, 5), batch=4))
        assert silent.requests == 1

    def test_a_request_the_site_fails_at_is_asked_in_pieces(self):
        events = [fake.FakeEvent(n, f"E{n}", "2026-01-01", category=1) for n in range(1, 5)]
        with fake.FakeIndico(events, tree={1: 0}) as server:
            server.failures["/export/event/1-2-3-4.json"] = [503]
            found = list(client(server, retries=0).events_by_number(range(1, 5), batch=4))
            assert len(found) == 4

    def test_a_file_comes_from_the_site_only(self, server, tmp_path):
        c = client(server, token="t")
        size, digest = c.download(f"{server.url}/download/200", tmp_path / "d" / "f.pdf")
        assert (size, digest) == (11, hashlib.md5(b"mine slides").hexdigest())
        assert (tmp_path / "d" / "f.pdf").read_bytes() == b"mine slides"
        with pytest.raises(IndicoError, match="not a file of"):
            c.download("http://example.org/download/200", tmp_path / "g")
        assert sorted(p.name for p in (tmp_path / "d").iterdir()) == ["f.pdf"]  # no temporary files left

    def test_credentials_do_not_follow_a_redirect_to_another_host(self, tmp_path):
        with site() as elsewhere, site(token="t") as home:
            elsewhere.files["/stolen"] = b"x"
            home.redirect_to = f"{elsewhere.url}/stolen"
            c = client(home, token="t")
            c.download(f"{home.url}/go", tmp_path / "f")
            assert "Authorization" in home.headers[-1]
            assert "Authorization" not in elsewhere.headers[-1]
            home.redirect_to = f"{home.url}/download/200"
            home.files["/download/200"] = b"y"
            c.download(f"{home.url}/go", tmp_path / "g")
            assert home.headers[-1]["Authorization"] == "Bearer t"  # on the same host it goes along

    def test_a_missing_file_is_an_error_and_leaves_nothing(self, server, tmp_path):
        with pytest.raises(IndicoError, match="404"):
            client(server).download(f"{server.url}/download/nope", tmp_path / "f")
        assert not (tmp_path / "f").exists()


class TestRunning:
    def run(self, server, tmp_path, now=NOW, **options):
        return core.run_view(instance(server), view(**options), settings(tmp_path), client=client(server), now=now)

    def test_events_only_by_default(self, server, tmp_path):
        result = self.run(server, tmp_path, category=1, since="2025-01-01", until="2026-12-31")
        assert result.path.name == "20261018T120000Z~fnal~v.json"
        dump = journal(result.path)
        assert dump["format"] == 1 and dump["instance"] == "fnal" and dump["view"] == "v"
        assert [(e["detail"], e["record"]["id"]) for e in dump["events"]] == [("events", "1"), ("events", "2")]
        assert "contributions" not in dump["events"][1]["record"]
        assert dump["selection"]["since"] == "2025-01-01"
        assert dump["identity"] == {
            "email_hashes": [fake.EMAIL_HASH], "names": ["viren, brett"], "username": "bv",
        }
        assert dump["files"] == []

    def test_the_agenda_is_fetched_on_request_without_the_noise(self, server, tmp_path):
        dump = journal(self.run(server, tmp_path, category=1, detail="agenda", until="2026-12-31").path)
        event = dump["events"][1]["record"]
        assert dump["events"][1]["detail"] == "sessions"
        assert [c["title"] for c in event["contributions"]] == ["My talk", "Their talk"]
        assert "material" not in event and "material" not in event["contributions"][0]
        assert "conference" not in event["sessions"][0]

    def test_events_can_be_named_and_need_no_days(self, server, tmp_path):
        dump = journal(self.run(server, tmp_path, event=[4, 2, 99]).path)
        assert [e["record"]["id"] for e in dump["events"]] == ["2", "4"]

    def test_a_title_picks_events(self, server, tmp_path):
        dump = journal(self.run(server, tmp_path, category=0, title="work.hop", detail="agenda", until="2026-12-31").path)
        assert [e["record"]["title"] for e in dump["events"]] == ["My workshop"]
        assert not any("/event/1" in r for r in server.requests if "sessions" in r)  # only the one was fetched whole

    def test_mine_keeps_the_events_the_user_takes_part_in(self, server, tmp_path):
        dump = journal(self.run(server, tmp_path, category=0, mine=True, since="2025-01-01", until="2026-12-31").path)
        assert [e["record"]["id"] for e in dump["events"]] == ["2"]  # a speaker; 1 is not mine, 3 is hidden
        assert dump["events"][0]["detail"] == "sessions"  # mine implies the agenda

    def test_mine_by_name_when_the_email_is_hidden(self, tmp_path):
        hidden = fake.person("Viren, Brett", None)
        event = fake.FakeEvent(1, "E", "2026-01-01", contributions=[fake.contribution(1, "T", [hidden])])
        with fake.FakeIndico([event]) as server:
            dump = journal(self.run(server, tmp_path, category=0, mine=True, until="2026-12-31").path)
            assert len(dump["events"]) == 1
            lonely = core.Identity.of(Instance("x", "https://x", emails=("other@x.org",)))
            assert not core.is_mine(event.at("sessions"), lonely)

    def test_mine_looks_through_the_talks_and_asks_for_the_agendas_of_the_events_that_match_only(self, server, tmp_path):
        self.run(server, tmp_path, category=0, mine=True, since="2025-01-01", until="2026-12-31")
        details = [dict(parse_qsl(urlsplit(r).query)).get("detail") for r in server.requests]
        assert "subcontributions" in details
        asked = [r for r in server.requests if "export/event/" in r]
        assert len(asked) == 1 and "export/event/2.json" in asked[0] and "detail=sessions" in asked[0]

    def test_mine_does_not_skip_an_event_the_listing_missed(self):
        events = [
            fake.FakeEvent(1, "Listed", "2026-01-01", category=1),
            fake.FakeEvent(
                2, "Not listed", "2026-01-02", category=1,
                contributions=[fake.contribution(1, "T", [ME])], unlisted=True,
            ),
        ]
        with fake.FakeIndico(events, tree={1: 0}) as server:
            chosen = {"1": {"id": "1"}, "2": {"id": "2"}}
            found = core.mine_among(
                client(server), view(mine=True), core.Identity.of(instance(server)), chosen, (0,), None, None
            )
            assert found == ["2"]

    def test_an_event_the_site_refuses_does_not_fail_the_run_and_is_written_down(self, server, tmp_path):
        server.refused = {2}
        result = self.run(server, tmp_path, category=1, detail="agenda", until="2026-12-31")
        dump = journal(result.path)
        # 2 is listed, but cannot be had with its agenda: it is kept as the event alone
        assert [(e["detail"], e["record"]["id"]) for e in dump["events"]] == [("sessions", "1"), ("events", "2")]
        assert [d["event"] for d in dump["denied"]] == ["2"]
        assert "403" in dump["denied"][0]["error"]
        assert result.denied == 1 and "1 events the site refused" in result.summary()

    def test_credentials_open_the_protected_events(self, tmp_path):
        with with_downloads(site(token="t")) as server:
            found = core.run_view(
                Instance("fnal", server.url, token="t"), view(category=1, until="2026-12-31"),
                settings(tmp_path), client=client(server, token="t"), now=NOW,
            )
            dump = journal(found.path)
            assert [e["record"]["id"] for e in dump["events"]] == ["1", "2", "3"]
            assert dump["user"]["full_name"] == "Brett Viren"


class TestSettle:
    """Events that have ended are not asked for again."""

    @staticmethod
    def world():
        return with_downloads(site())

    def run(self, server, tmp_path, now=NOW, **options):
        options = {"category": 1, "since": "2025-01-01", "until": "2026-12-31", "detail": "agenda", **options}
        return core.run_view(instance(server), view(**options), settings(tmp_path), client=client(server), now=now)

    @staticmethod
    def asked(server, what):
        return [r for r in server.requests if what in r]

    def test_an_agenda_of_an_event_long_over_is_not_fetched_again(self, tmp_path):
        with self.world() as server:
            self.run(server, tmp_path)
            server.requests.clear()
            again = self.run(server, tmp_path, now=NOW.replace(hour=13), settle="30d")
            assert self.asked(server, "export/event/") == []
            assert again.settled == 2 and "2 settled events not asked for again" in again.summary()
            assert journal(again.path)["events"] == []

    def test_without_settle_everything_is_asked_for_again(self, tmp_path):
        with self.world() as server:
            self.run(server, tmp_path)
            server.requests.clear()
            self.run(server, tmp_path, now=NOW.replace(hour=13))
            assert len(self.asked(server, "export/event/")) == 1  # both events, one request

    def test_an_agenda_fetched_too_soon_after_the_event_is_fetched_again_later(self, tmp_path):
        with self.world() as server:
            soon = NOW.replace(month=3, day=7)  # the workshop ended on the 6th
            self.run(server, tmp_path, now=soon, since="2026-03-01", settle="30d")
            # fetched on the 7th, on the 20th and on 10 April, the last after the 5th of April
            # when the workshop settled; from then on it is left alone
            for when, expect in ((soon.replace(day=20), 1), (NOW.replace(month=4, day=10), 1), (NOW, 0), (NOW.replace(hour=14), 0)):
                server.requests.clear()
                self.run(server, tmp_path, now=when, since="2026-03-01", settle="30d")
                assert len(self.asked(server, "export/event/")) == expect, when

    def test_files_of_settled_events_are_still_had_from_the_agenda_already_kept(self, tmp_path):
        with self.world() as server:
            self.run(server, tmp_path)  # agendas, but no files
            server.requests.clear()
            later = self.run(server, tmp_path, now=NOW.replace(hour=13), settle="30d", materials="mine")
            assert self.asked(server, "export/event/") == []
            assert [f["filename"] for f in journal(later.path)["files"] if f["status"] == "ok"] == ["mine.pdf"]
            assert later.files == {"ok": 1, "skipped": 1}

    def test_events_looked_through_for_the_user_are_not_looked_through_again(self, tmp_path):
        with self.world() as server:
            first = self.run(server, tmp_path, mine=True, settle="30d")
            assert journal(first.path)["scanned"] == {"mine": ["2"], "other": ["1"]}
            server.requests.clear()
            again = self.run(server, tmp_path, mine=True, settle="30d", now=NOW.replace(hour=13))
            assert self.asked(server, "subcontributions") == [] and self.asked(server, "export/event/") == []
            assert again.settled == 2 and journal(again.path)["events"] == []

    def test_only_the_days_of_new_events_are_looked_through(self, tmp_path):
        with self.world() as server:
            self.run(server, tmp_path, mine=True, settle="30d")
            server.events[6] = fake.FakeEvent(6, "New", "2026-06-01", category=3)
            server.requests.clear()
            again = self.run(server, tmp_path, mine=True, settle="30d", now=NOW.replace(hour=13))
            listings = self.asked(server, "subcontributions")
            assert listings and all("from=2026-06-01&to=2026-06-01" in r for r in listings)
            assert journal(again.path)["scanned"] == {"mine": [], "other": ["6"]}

    def test_a_look_through_for_someone_else_does_not_count(self, tmp_path):
        with self.world() as server:
            self.run(server, tmp_path, mine=True, settle="30d")
            server.requests.clear()
            stranger = Instance("fnal", server.url, emails=("other@x.org",), names=("Doe, John",))
            core.run_view(
                stranger, view(category=1, since="2025-01-01", until="2026-12-31", mine=True, settle="30d"),
                settings(tmp_path), client=client(server), now=NOW.replace(hour=13),
            )
            assert self.asked(server, "subcontributions")

    def test_the_old_journal_is_read_without_complaint_when_a_file_is_not_json(self, tmp_path):
        with self.world() as server:
            self.run(server, tmp_path, settle="30d")
            (tmp_path / "indico" / "journal" / "20260101T000000Z~fnal~broken.json").write_text("{")
            self.run(server, tmp_path, now=NOW.replace(hour=13), settle="30d")

    def test_settle_is_a_span(self):
        assert view().settle is None
        assert view(settle="30d").settle == 30
        assert view(settle="4w").settle == 28
        assert view(settle="never").settle is None
        assert view(settle=7).settle == 7
        for bad in ("soon", "-3d", True):
            with pytest.raises(ConfigError, match="settle"):
                view(settle=bad)

    def test_describe_says_so(self, tmp_path):
        text = core.describe(Instance("fnal", "https://x"), view(settle="30d"), settings(tmp_path))
        assert "leave alone events that ended 30 days before they were last fetched" in text


class TestDashboard:
    """The categories of the user's dashboard: favorites, and those managed."""

    @staticmethod
    def world(**options):
        return with_downloads(site(token="t", favorites={5: "Fav & Co"}, managed={3: "Managed", 2: "Managed two"}, **options))

    def run(self, server, tmp_path, token="t", dashboard_token=None, **options):
        c = client(server, token=token, dashboard_token=dashboard_token)
        found = core.run_view(
            Instance("fnal", server.url, token=token, emails=("bv@bnl.gov",), names=("Viren, Brett",)),
            view(**{"until": "2026-12-31", **options}), settings(tmp_path), client=c, now=NOW,
        )
        return found, journal(found.path)

    @staticmethod
    def listed(server):
        return sorted({int(urlsplit(r).path.split("/")[3].split(".")[0]) for r in server.requests if "/export/categ/" in r})

    def test_the_favorites_come_from_a_list_and_the_managed_from_the_page(self):
        with self.world() as server:
            c = client(server, token="t").dashboard()
            assert c.favorite_categories() == {5: "Fav & Co"}
            assert c.managed_categories() == {3: "Managed", 2: "Managed two"}  # not "Suggested", not the favorites

    def test_a_managed_category_that_is_also_a_favorite_is_still_managed_and_a_favorite(self):
        with self.world() as server:
            server.favorites[3] = "Managed"
            c = client(server, token="t").dashboard()
            assert 3 in c.favorite_categories() and 3 in c.managed_categories()

    def test_the_page_without_the_box_is_not_an_empty_box(self):
        from orgface.sources.indico.client import parse_dashboard_categories

        assert parse_dashboard_categories("<html>please log in</html>") is None
        assert parse_dashboard_categories('<div id="yourCategories"><ul><li class="no-event">none</li></ul></div>') == {}

    def test_without_the_scope_the_site_says_so(self):
        with (
            self.world(everything_token="e") as server,
            pytest.raises(IndicoError, match="insufficient_scope|higher privileges"),
        ):
            client(server, token="t").dashboard().favorite_categories()

    def test_a_separate_token_is_used_for_these_pages_only(self):
        with self.world(everything_token="e") as server:
            c = client(server, token="t", dashboard_token="e")
            assert c.dashboard().favorite_categories() == {5: "Fav & Co"}
            assert server.headers[-1]["Authorization"] == "Bearer e"
            c.who()
            assert server.headers[-1]["Authorization"] == "Bearer t"

    def test_an_api_key_is_not_accepted_for_them(self):
        with site(api_key="K") as server, pytest.raises(IndicoError, match="need a token"):
            client(server, api_key="K").dashboard()

    def test_favorites_are_what_a_view_looks_in(self, tmp_path):
        with self.world() as server:
            found, dump = self.run(server, tmp_path, favorites=True)
            assert self.listed(server) == [5]  # not the whole site
            assert [e["record"]["id"] for e in dump["events"]] == ["4"]
            assert dump["selection"]["favorites"] and dump["selection"]["looked_in"] == [5]
            assert dump["dashboard"] == {"favorites": {"5": "Fav & Co"}}  # kept, for the agenda files
            assert found.events == 1

    def test_managed_categories_inside_one_another_are_looked_in_once(self, tmp_path):
        with self.world() as server:
            self.run(server, tmp_path, managing=True)
            assert self.listed(server) == [2, 3]  # both under category 1, neither inside the other
            server.requests.clear()
            server.managed[1] = "Outer"
            self.run(server, tmp_path, managing=True)
            assert self.listed(server) == [1]  # 2 and 3 are inside it

    def test_they_add_to_the_categories_a_view_names(self, tmp_path):
        with self.world() as server:
            self.run(server, tmp_path, favorites=True, category=[2])
            assert self.listed(server) == [2, 5]

    def test_no_favorites_means_nowhere_not_everywhere(self, tmp_path, caplog):
        with with_downloads(site(token="t")) as server:
            found, dump = self.run(server, tmp_path, favorites=True)
            assert self.listed(server) == [] and dump["events"] == [] and found.events == 0
            assert "no favorite or managed categories" in caplog.text

    def test_mine_looks_through_those_categories_only(self, tmp_path):
        with self.world() as server:
            _, dump = self.run(server, tmp_path, managing=True, mine=True, since="2025-01-01")
            assert self.listed(server) == [2, 3]
            assert [e["record"]["id"] for e in dump["events"]] == ["2", "3"]  # a talk of mine, and a protected one I chair

    def test_check_says_how_many(self):
        with self.world() as server:
            text = core.check(
                Instance("fnal", server.url, token="t"), {}, client=client(server, token="t")
            )
            assert "signed in as Brett Viren" in text and "1 favorite categories, 2 managed" in text
        with self.world(everything_token="e") as server:
            text = core.check(Instance("fnal", server.url, token="t"), {}, client=client(server, token="t"))
            assert "cannot be had" in text and "higher privileges" in text

    def test_the_views_and_instances_may_say_so(self):
        v = view(favorites=True, managing=True)
        assert v.favorites and v.managing and v.scoped and v.needs_agenda is False
        assert not view().scoped
        found = parse_instances({"a": {"url": "https://x", "dashboard_token_passname": "p"}})
        assert found["a"].dashboard_token_passname == "p"
        with pytest.raises(ConfigError, match="true or false"):
            view(favorites="yes")

    def test_describe_says_so(self, tmp_path):
        text = core.describe(Instance("fnal", "https://x"), view(favorites=True, managing=True), settings(tmp_path))
        assert "my favorite categories; the categories I manage" in text and "whole site" not in text

    def test_the_command_line_makes_a_view_of_them(self, tmp_path):
        with self.world() as server:
            config = tmp_path / "c.toml"
            config.write_text(
                f'[slurp.indico]\ndirectory = "{tmp_path / "data"}"\npause = 0\n'
                f'[slurp.indico.instance.fnal]\nurl = "{server.url}"\ntoken = "t"\n'
            )
            result = CliRunner().invoke(main, ["-c", str(config), "slurp", "indico", "--favorites", "--plan"])
            assert result.exit_code == 0 and "my favorite categories" in result.stdout
            result = CliRunner().invoke(main, ["-c", str(config), "slurp", "indico", "--favorites", "--since", "2026-01-01"])
            assert result.exit_code == 0, result.output
            assert self.listed(server) == [5]


class TestFiles:
    def run(self, server, tmp_path, now=NOW, **options):
        options = {"category": 1, "since": "2025-01-01", "until": "2026-12-31", **options}
        return core.run_view(instance(server), view(**options), settings(tmp_path), client=client(server), now=now)

    def test_only_my_files_with_mine(self, server, tmp_path):
        result = self.run(server, tmp_path, materials="mine")
        dump = journal(result.path)
        done = {f["filename"] or f["title"]: f["status"] for f in dump["files"]}
        assert done == {"mine.pdf": "ok", "slides": "skipped: not a file"}
        assert [f["link"] for f in dump["files"] if f["title"] == "slides"] == ["https://example.org/slides"]
        [mine] = [f for f in dump["files"] if f["filename"] == "mine.pdf"]
        assert mine["path"] == f"files/fnal/e2/a200-{md5(b'mine slides').hexdigest()[:12]}/mine.pdf"
        assert (tmp_path / "indico" / mine["path"]).read_bytes() == b"mine slides"
        assert result.files == {"ok": 1, "skipped": 1}

    def test_all_files_with_all_and_the_filters(self, server, tmp_path):
        dump = journal(self.run(server, tmp_path, materials="all", max_size="500", types=["pdf"]).path)
        done = {f["filename"] or f["title"]: f["status"] for f in dump["files"]}
        assert done["theirs.pdf"] == done["minutes.pdf"] == done["old.pdf"] == "ok"
        assert done["big.pdf"] == "skipped: too big"
        assert done["slides"] == "skipped: not a file"
        none = journal(self.run(server, tmp_path, materials="all", types=["pptx"], now=NOW.replace(minute=1)).path)
        assert {f["status"] for f in none["files"] if f["filename"]} == {"skipped: other kind"}

    def test_a_file_is_not_fetched_again(self, server, tmp_path):
        self.run(server, tmp_path, materials="mine")
        before = sum("/download/200" in r for r in server.requests)
        again = self.run(server, tmp_path, materials="mine", now=NOW.replace(hour=13))
        assert before == 1 and sum("/download/200" in r for r in server.requests) == 1
        assert journal(again.path)["files"][0]["path"]  # but it is in the second journal too

    def test_a_changed_file_is_kept_beside_the_old(self, server, tmp_path):
        self.run(server, tmp_path, materials="mine")
        item = server.events[2].contributions[0]["folders"][0]["attachments"][0]
        server.files["/download/200"] = b"new slides"
        item["checksum"] = md5(b"new slides").hexdigest()
        self.run(server, tmp_path, materials="mine", now=NOW.replace(hour=13))
        found = sorted(p.parent.name for p in (tmp_path / "indico" / "files").rglob("mine.pdf"))
        assert found == sorted(f"a200-{md5(b).hexdigest()[:12]}" for b in (b"mine slides", b"new slides"))
        assert {p.read_bytes() for p in (tmp_path / "indico" / "files").rglob("mine.pdf")} == {b"mine slides", b"new slides"}

    def test_a_file_that_cannot_be_had_is_noted_and_the_rest_goes_on(self, server, tmp_path):
        del server.files["/download/210"]
        dump = journal(self.run(server, tmp_path, materials="all").path)
        status = {f["filename"]: f["status"] for f in dump["files"] if f["filename"]}
        assert status["theirs.pdf"].startswith("error:") and "404" in status["theirs.pdf"]
        assert status["minutes.pdf"] == "ok"

    def test_names_cannot_climb_out_of_the_directory(self, tmp_path):
        item = core.Attachment("2", "20", None, {"id": 5, "filename": "../../etc/passwd", "checksum": "ab"})
        path = core.file_path(tmp_path / "files", "fnal", item)
        assert path.parent.parent.parent == tmp_path / "files" / "fnal"
        assert ".." not in path.relative_to(tmp_path).parts


class TestJournal:
    def test_remembers_when_a_view_last_ran_from_the_names(self, tmp_path):
        d = tmp_path / "journal"
        d.mkdir()
        for name in ["20260101T000000Z~fnal~a.json", "20260301T120000Z~fnal~a.json", "20260401T000000Z~bnl~a.json",
                     "20260501T000000Z~fnal~ab.json", "notes.txt"]:
            (d / name).write_text("{}")
        assert core.last_slurp(d, "fnal", "a") == datetime(2026, 3, 1, 12, tzinfo=UTC)
        assert core.last_slurp(d, "fnal", "zzz") is None
        assert core.last_slurp(tmp_path / "none", "fnal", "a") is None

    def test_incremental_goes_on_from_the_last_run(self, tmp_path):
        v = view(since="incremental", until="today", lookback=10)
        assert core.span(v, date(2026, 10, 18), None) == (None, date(2026, 10, 18))
        last = datetime(2026, 10, 15, 23, tzinfo=UTC)
        assert core.span(v, date(2026, 10, 18), last) == (date(2026, 10, 5), date(2026, 10, 18))

    def test_the_first_run_of_an_incremental_view_starts_where_it_is_told(self):
        v = view(since="incremental", first="-1y", until="today")
        assert core.span(v, date(2026, 10, 18), None) == (date(2025, 10, 18), date(2026, 10, 18))
        last = datetime(2026, 10, 15, tzinfo=UTC)
        assert core.span(v, date(2026, 10, 18), last)[0] == date(2026, 10, 1)  # the history wins
        with pytest.raises(ConfigError, match="first"):
            view(first="incremental")

    def test_a_second_run_asks_only_for_the_new_days(self, server, tmp_path):
        v = {"category": 1, "since": "incremental", "until": "2026-12-31", "lookback": 0}
        core.run_view(instance(server), view(**v), settings(tmp_path), client=client(server), now=NOW.replace(year=2025, month=2))
        server.requests.clear()
        core.run_view(instance(server), view(**v), settings(tmp_path), client=client(server), now=NOW)
        asked = [dict(parse_qsl(urlsplit(r).query)).get("from") for r in server.requests]
        assert asked[0] == "2025-02-18" and min(asked) == "2025-02-18"

    def test_the_journal_is_never_rewritten(self, server, tmp_path):
        a = core.run_view(instance(server), view(category=1), settings(tmp_path), client=client(server), now=NOW)
        b = core.run_view(instance(server), view(category=1), settings(tmp_path), client=client(server), now=NOW.replace(second=1))
        assert a.path != b.path and a.path.exists() and b.path.exists()
        assert sorted(p.name for p in a.path.parent.iterdir()) == [a.path.name, b.path.name]

    def test_nothing_is_left_beside_the_journal(self, server, tmp_path):
        core.run_view(instance(server), view(category=1, materials="all"), settings(tmp_path), client=client(server), now=NOW)
        assert sorted(p.name for p in (tmp_path / "indico").iterdir()) == ["files", "journal"]
        assert all(p.suffix == ".json" for p in (tmp_path / "indico" / "journal").iterdir())


class TestDescribe:
    def test_says_what_would_be_asked(self, tmp_path):
        v = view(category=[10], mine=True, title="DUNE", materials="mine", types=["pdf"], max_size="1MB", since="2025-01-01", until="today")
        text = core.describe(Instance("fnal", "https://x"), v, settings(tmp_path), date(2026, 10, 18))
        assert "fnal/v: category 10" in text
        assert "2025-01-01 to 2026-10-18" in text and "last run never" in text
        assert "events with their agendas, only those I take part in, titled /DUNE/" in text
        assert "download mine files, of kind pdf, up to 1000000 bytes" in text
        assert "the whole site" in core.describe(Instance("fnal", "https://x"), view(), settings(tmp_path))


class TestCommand:
    def config(self, tmp_path, server, extra="") -> Path:
        path = tmp_path / "c.toml"
        path.write_text(
            f'''[slurp.indico]
directory = "{tmp_path / "data"}"
pause = 0

[slurp.indico.instance.fnal]
url = "{server.url}"
email = "bv@bnl.gov"
names = ["Viren, Brett"]

[slurp.indico.view.workshops]
category = [1]
title = "workshop"
detail = "agenda"
materials = "mine"
since = "2025-01-01"
until = "2026-12-31"
{extra}'''
        )
        return path

    def invoke(self, tmp_path, server, *args, extra=""):
        return CliRunner().invoke(main, ["-c", str(self.config(tmp_path, server, extra)), "slurp", "indico", *args])

    def test_runs_the_views_of_the_config(self, server, tmp_path):
        result = self.invoke(tmp_path, server)
        assert result.exit_code == 0, result.output
        [path] = (tmp_path / "data" / "journal").iterdir()
        assert result.stdout.strip() == str(path)
        assert [e["record"]["title"] for e in journal(path)["events"]] == ["My workshop"]
        assert (tmp_path / "data" / "files" / "fnal" / "e2").is_dir()

    def test_plan_fetches_nothing(self, server, tmp_path):
        result = self.invoke(tmp_path, server, "--plan")
        assert result.exit_code == 0 and "fnal/workshops: category 1" in result.output
        assert server.requests == [] and not (tmp_path / "data").exists()

    def test_check_tries_the_site(self, server, tmp_path):
        result = self.invoke(tmp_path, server, "--check")
        assert result.exit_code == 0 and "no credentials, so only public events" in result.output
        with site(token="t") as signed:
            config = self.config(tmp_path, signed, extra="")
            text = config.read_text().replace('email = ', 'token = "t"\nemail = ')
            config.write_text(text)
            result = CliRunner().invoke(main, ["-c", str(config), "slurp", "indico", "--check"])
            assert "signed in as Brett Viren (bv@bnl.gov)" in result.output

    def test_a_view_is_made_on_the_command_line(self, server, tmp_path):
        result = self.invoke(tmp_path, server, "--event", "1", "--event", "2", "--detail", "agenda")
        assert result.exit_code == 0, result.output
        names = sorted(p.name.split("~")[2] for p in (tmp_path / "data" / "journal").iterdir())
        assert names == ["adhoc.json"]  # asking for a view on the command line runs that alone

    def test_a_named_view_alone(self, server, tmp_path):
        extra = '[slurp.indico.view.other]\nevent = [1]\n'
        result = self.invoke(tmp_path, server, "other", extra=extra)
        assert result.exit_code == 0
        assert [p.name.split("~")[2] for p in (tmp_path / "data" / "journal").iterdir()] == ["other.json"]

    def test_errors_are_said_plainly(self, server, tmp_path):
        assert "no view 'nope'" in self.invoke(tmp_path, server, "nope").output
        assert "no instance 'bnl'" in self.invoke(tmp_path, server, "-i", "bnl").output
        assert "needs --category" in self.invoke(tmp_path, server, "--since", "-3d").output
        bad = self.invoke(tmp_path, server, extra='[slurp.indico.view.bad]\ncolour = "red"\n')
        assert bad.exit_code != 0 and "unknown key 'colour'" in bad.output

    def test_a_failing_site_does_not_stop_the_other_views_and_is_reported(self, server, tmp_path):
        server.failures["/export/categ/1.json"] = [403] * 20
        extra = '[slurp.indico.view.fine]\nevent = [1]\n'
        result = self.invoke(tmp_path, server, extra=extra)
        assert result.exit_code != 0 and "1 of 2 runs failed" in result.output and "403" in result.output
        assert [p.name.split("~")[2] for p in (tmp_path / "data" / "journal").iterdir()] == ["fine.json"]

    def test_the_source_is_listed(self):
        for kind in ("slurp", "orger"):
            assert "indico" in CliRunner().invoke(main, [kind, "--list"]).output
        assert "Usage:" in CliRunner().invoke(main, ["slurp", "indico", "-h"]).output
