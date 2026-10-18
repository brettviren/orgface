# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""What sources share to make org through HPI and orger, and to keep dumps."""

from __future__ import annotations

import json
from datetime import date

import pytest

from orgface import dumps, hpi


class TestRenderMirror:
    def render(self, **overrides):
        arguments = {
            "to": None, "stdout": True, "pandoc": False, "timestamps": "inactive",
            "hpi_config": None, "default_output": "x.org", **overrides,
        }
        return hpi.render_mirror("nosuchmodule", "Nothing", **arguments)

    def test_a_bad_timestamp_style_is_refused_and_the_choices_are_named(self):
        with pytest.raises(hpi.OrgerError, match="'sometimes'.*inactive, active, plain, none"):
            self.render(timestamps="sometimes")

    def test_a_module_that_cannot_be_loaded_is_named(self):
        with pytest.raises(hpi.OrgerError, match=r"orger\.modules\.nosuchmodule\.Nothing"):
            self.render()


class TestOrgerSettings:
    def test_every_source_gets_the_same_four_in_its_own_table(self):
        settings = hpi.orger_settings("demo", "demo.org")
        assert [s.key for s in settings] == ["output", "pandoc", "timestamps", "hpi_config"]
        assert {s.section for s in settings} == {"orger.demo"}
        assert settings[0].env == "ORGFACE_ORGER_DEMO_OUTPUT"
        assert "demo.org" in settings[0].help


class TestDumps:
    def test_the_prefix_and_day_name_the_file(self, tmp_path):
        written = dumps.write_dump({"a": 1}, tmp_path / "d", "thing", date(2026, 10, 18))
        assert written == tmp_path / "d" / "thing-2026-10-18.json"
        assert json.loads(written.read_text()) == {"a": 1}

    def test_non_ascii_is_kept_as_it_is(self, tmp_path):
        written = dumps.write_dump({"name": "Martínez"}, tmp_path / "d", "thing", date(2026, 10, 18))
        assert "Martínez" in written.read_text(encoding="utf-8")

    def test_the_directory_is_the_configured_one_or_under_xdg_data(self, tmp_path, monkeypatch):
        assert dumps.data_directory(tmp_path, "a", "b") == tmp_path
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        assert dumps.data_directory(None, "a", "b") == tmp_path / "data/orgface/a/b"
