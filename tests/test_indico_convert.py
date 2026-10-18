# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""``orgface convert indico``: the text of downloaded files, as org files.

The extractors are tested on small files made here.  The whole of it runs in a
separate process against real HPI and orger, as for the org files of ``orger indico``.
"""

from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import sys
import zipfile
from contextlib import contextmanager
from datetime import UTC, datetime
from hashlib import md5
from pathlib import Path

import fake_indico as fake
import pytest
from test_indico import ME, with_downloads
from test_indico_org import _installed, ids, make, slurp, tree

from orgface.sources.indico import convert
from orgface.sources.indico.convert import ConvertError

NOW = datetime(2026, 10, 18, 12, 0, tzinfo=UTC)


def zipped(members: dict[str, str]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, text in members.items():
            archive.writestr(name, text)
    return out.getvalue()


def slide(*paragraphs: str) -> str:
    body = "".join(f"<a:p><a:r><a:t>{p}</a:t></a:r></a:p>" for p in paragraphs)
    return f'<p:sld xmlns:a="x" xmlns:p="y"><p:cSld><p:spTree>{body}</p:spTree></p:cSld></p:sld>'


PPTX = zipped(
    {
        "ppt/slides/slide2.xml": slide("Second", "slide &amp; more"),
        "ppt/slides/slide1.xml": slide("Title of the talk", "A. Speaker"),
        "ppt/slides/slide10.xml": slide("Tenth"),
        "ppt/notesSlides/notesSlide1.xml": slide("Say hello"),
        "ppt/slides/_rels/slide1.xml.rels": "<x/>",
    }
)

DOCX = zipped(
    {
        "word/document.xml": '<w:document><w:body><w:p><w:r><w:t xml:space="preserve">Hello </w:t></w:r>'
        "<w:r><w:t>docx</w:t></w:r></w:p><w:p><w:r><w:t>a</w:t></w:r><w:r><w:tab/></w:r><w:r><w:t>b &lt; c</w:t></w:r></w:p>"
        "<w:p></w:p></w:body></w:document>"
    }
)

ODP = zipped(
    {
        "content.xml": '<office:document-content><draw:page draw:name="a"><text:p>One <text:s/>here</text:p></draw:page>'
        "<draw:page draw:name='b'><text:h>Two</text:h><text:p>x &amp; y</text:p></draw:page></office:document-content>"
    }
)

XLSX = zipped({"xl/sharedStrings.xml": "<sst><si><t>alpha</t></si><si><r><t>be</t></r><r><t>ta</t></r></si></sst>"})


def pdf(text: str) -> bytes:
    stream = f"BT /F1 12 Tf 20 100 Td ({text}) Tj ET".encode() if text else b""
    return (
        b"%PDF-1.1\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
        b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 200]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>endobj\n"
        b"4 0 obj<</Length " + str(len(stream)).encode() + b">>stream\n" + stream + b"\nendstream endobj\n"
        b"5 0 obj<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>endobj\ntrailer<</Root 1 0 R/Size 6>>\n%%EOF\n"
    )


needs_pdftotext = pytest.mark.skipif(shutil.which("pdftotext") is None, reason="pdftotext is not installed")


class TestExtract:
    def test_slides_in_order_with_their_notes(self, tmp_path):
        f = tmp_path / "t.pptx"
        f.write_bytes(PPTX)
        text, how = convert.extract(f, "pptx")
        assert how == "pptx"
        assert text.index("slide 1") < text.index("Second") < text.index("Tenth")  # 2 before 10
        assert "Title of the talk\nA. Speaker" in text
        assert "slide & more" in text  # entities undone
        assert "notes:\nSay hello" in text

    def test_a_word_file(self, tmp_path):
        f = tmp_path / "t.docx"
        f.write_bytes(DOCX)
        assert convert.extract(f, "docx")[0] == "Hello docx\na\tb < c"

    def test_open_document_files_tell_their_slides_apart(self, tmp_path):
        f = tmp_path / "t.odp"
        f.write_bytes(ODP)
        text = convert.extract(f, "odp")[0]
        assert "--- slide 1 ---\nOne  here" in text and "--- slide 2 ---\nTwo\nx & y" in text

    def test_the_strings_of_a_spreadsheet(self, tmp_path):
        f = tmp_path / "t.xlsx"
        f.write_bytes(XLSX)
        assert convert.extract(f, "xlsx")[0] == "alpha\nbeta"

    def test_plain_text(self, tmp_path):
        f = tmp_path / "t.txt"
        f.write_text("just words\n")
        assert convert.extract(f, "txt") == ("just words\n", "text")

    @needs_pdftotext
    def test_a_pdf(self, tmp_path):
        f = tmp_path / "t.pdf"
        f.write_bytes(pdf("Hello slides"))
        text, how = convert.extract(f, "pdf")
        assert text.strip() == "Hello slides" and how == "pdftotext"

    def test_what_cannot_be_converted_is_said(self, tmp_path, monkeypatch):
        bad = tmp_path / "bad.pptx"
        bad.write_bytes(b"not a zip")
        with pytest.raises(ConvertError, match="not a pptx"):
            convert.extract(bad, "pptx")
        empty = tmp_path / "empty.docx"
        empty.write_bytes(zipped({"other": "x"}))
        with pytest.raises(ConvertError, match="no word/document.xml"):
            convert.extract(empty, "docx")
        with pytest.raises(ConvertError, match="no way"):
            convert.extract(bad, "mp4")
        monkeypatch.setenv("PATH", str(tmp_path))
        with pytest.raises(ConvertError, match="pdftotext is not installed"):
            convert.extract(bad, "pdf")

    def test_a_file_cannot_make_us_read_more_than_the_limit(self, tmp_path, monkeypatch):
        f = tmp_path / "bomb.docx"
        f.write_bytes(zipped({"word/document.xml": "<w:p><w:t>" + "a" * 5000 + "</w:t></w:p>"}))
        monkeypatch.setattr(convert, "MEMBER_LIMIT", 1000)
        with pytest.raises(ConvertError, match="unpacked"):
            convert.extract(f, "docx")


class TestTidy:
    def test_lines_org_would_take_for_structure_are_protected(self):
        text, cut = convert.tidy("* bullet\n#+end_example\n,* already\nplain", 10_000)
        assert text.split("\n") == [",* bullet", ",#+end_example", ",,* already", "plain"]
        assert not cut

    def test_page_breaks_control_characters_and_runs_of_blank_lines(self):
        text, _ = convert.tidy("a  \x00b\f\n\n\n\n\nc\r\nd", 10_000)
        assert text == "a  b\n\nc\nd"

    def test_long_text_is_cut_at_a_line(self):
        text, cut = convert.tidy("one\ntwo\nthree\nfour", 12)
        assert cut and text == "one\ntwo"

    def test_multibyte_text_is_not_cut_in_the_middle_of_a_character(self):
        text, cut = convert.tidy("é" * 10, 7)
        assert cut and text.encode("utf-8")


def test_the_text_of_a_file_is_current_if_it_was_made_of_the_same_file(tmp_path):
    f = tmp_path / "a.org"
    f.write_text("* Text\n:PROPERTIES:\n:CHECKSUM: abc\n:END:\n")
    assert convert.current(f, "abc")
    assert not convert.current(f, "abd")
    assert not convert.current(f, None)
    assert not convert.current(tmp_path / "none.org", "abc")


pytestmark_flow = pytest.mark.skipif(
    not _installed() or shutil.which("pdftotext") is None,
    reason="HPI's my.indico, orger's modules.indico or pdftotext are not installed",
)


def serving(**files: bytes):
    """A site whose talk of mine has a file for each of ``files``, by name, and a stand-in for theirs."""
    attachments = [fake.attachment(200 + i, name) for i, name in enumerate(files)]
    events = [
        fake.FakeEvent(
            2, "My workshop", "2026-03-04", category=3, chairs=[fake.person("Doe, Jane")],
            contributions=[fake.contribution(20, "My talk", [ME], attachments)],
        ),
    ]
    served = {f"/download/{200 + i}": data for i, data in enumerate(files.values())}
    return events, served


def hpi_config(tmp_path: Path) -> None:
    hpi = tmp_path / "hpi"
    (hpi / "my" / "config").mkdir(parents=True)
    (hpi / "my" / "config" / "__init__.py").write_text(
        f"class indico:\n    export_path = {str(tmp_path / 'data' / 'journal')!r}\n"
    )


@contextmanager
def serving_site(tmp_path: Path, **files: bytes):
    """A site with one event whose talk, mine, has a file for each of ``files``, served as given."""
    events, served = serving(**files)
    with with_downloads(fake.FakeIndico(events, tree={1: 0, 3: 1}, token="t")) as server:
        server.files.update(served)
        with_downloads(server)  # the checksums of what is served now
        hpi_config(tmp_path)
        yield server


@pytest.fixture
def world(tmp_path):
    with serving_site(tmp_path, **{"slides.pdf": pdf("Hello slides"), "talk.pptx": PPTX, "notes.docx": DOCX}) as server:
        yield server


def convert_command(tmp_path, *args):
    env = {
        **os.environ,
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "MY_CONFIG": str(tmp_path / "hpi"),
    }
    env.pop("PYTHONPATH", None)
    return subprocess.run(
        [sys.executable, "-c", "from orgface import main; main()", "convert", "indico", "--to", str(tmp_path / "out"), *args],
        capture_output=True, text=True, cwd=tmp_path, env=env, check=False,
    )


@pytestmark_flow
class TestFlow:
    @staticmethod
    def texts(tmp_path) -> dict[str, str]:
        return {k: v for k, v in tree(tmp_path).items() if re.search(r"/a\d+-", k)}

    def test_each_downloaded_file_becomes_a_document_beside_its_event(self, tmp_path, world):
        slurp(world, tmp_path, detail="agenda", materials="all", category=3)
        done = convert_command(tmp_path)
        assert done.returncode == 0, done.stderr
        texts = self.texts(tmp_path)
        base = "presentations/fnal/event/0000/2/"
        assert set(texts) == {f"{base}a200-slides.org", f"{base}a201-talk.org", f"{base}a202-notes.org"}
        pdf_doc = texts[f"{base}a200-slides.org"]
        assert "#+title: slides.pdf -- My talk" in pdf_doc
        assert ":CUSTOM_ID: indico_fnal_a200_text" in pdf_doc
        assert f":CHECKSUM: {md5(pdf('Hello slides')).hexdigest()}" in pdf_doc
        assert ":CONVERTER: pdftotext" in pdf_doc and ":STATUS: ok" in pdf_doc and ":CONTRIBUTION_ID: 20" in pdf_doc
        assert "#+begin_example\nHello slides\n#+end_example" in pdf_doc
        assert "Talk: [[file:event.org::#indico_fnal_e2_c20][My talk]]" in pdf_doc  # the page is made next, by orger
        assert "Title of the talk" in texts[f"{base}a201-talk.org"]
        assert "Hello docx" in texts[f"{base}a202-notes.org"]
        assert not [p for p in (tmp_path / "out").rglob("*") if p.name.endswith(".orger-tmp")]

    def test_the_documents_link_to_the_talk_and_the_event_once_there_are_pages(self, tmp_path, world):
        slurp(world, tmp_path, detail="agenda", materials="all", category=3)
        convert_command(tmp_path)
        make(tmp_path)
        doc = self.texts(tmp_path)["presentations/fnal/event/0000/2/a200-slides.org"]
        assert "Talk: [[file:event.org::#indico_fnal_e2_c20][My talk]]" in doc
        assert "Event: [[file:event.org::#indico_fnal_e2][My workshop]]" in doc
        page = tree(tmp_path)["presentations/fnal/event/0000/2/event.org"]
        assert "[[file:a200-slides.org][text]]" in page  # and the page links back
        assert "[[file:a202-notes.org][text]]" in page

    def test_the_ids_are_unique_among_all_the_files(self, tmp_path, world):
        slurp(world, tmp_path, detail="agenda", materials="all", category=3)
        convert_command(tmp_path)
        make(tmp_path)
        mapping = ids(tree(tmp_path))
        assert {"indico_fnal_a200_text", "indico_fnal_a201_text", "indico_fnal_e2"} <= mapping.keys()

    def test_a_file_is_converted_once(self, tmp_path, world):
        slurp(world, tmp_path, detail="agenda", materials="all", category=3)
        first = convert_command(tmp_path)
        assert first.returncode == 0
        out = tmp_path / "out"
        before = {p: p.stat().st_mtime_ns for p in out.rglob("*.org")}
        again = convert_command(tmp_path)
        assert again.returncode == 0 and {p: p.stat().st_mtime_ns for p in out.rglob("*.org")} == before
        assert "0 converted, 3 already done" in again.stderr
        forced = convert_command(tmp_path, "--again")
        assert forced.returncode == 0  # converting again gives the same text, so nothing is written
        assert {p: p.stat().st_mtime_ns for p in out.rglob("*.org")} == before

    def test_a_changed_file_is_converted_again(self, tmp_path, world):
        slurp(world, tmp_path, detail="agenda", materials="all", category=3)
        convert_command(tmp_path)
        world.files["/download/200"] = pdf("A new version")
        with_downloads(world)
        slurp(world, tmp_path, "later", NOW.replace(hour=13), detail="agenda", materials="all", category=3)
        done = convert_command(tmp_path)
        assert done.returncode == 0
        doc = self.texts(tmp_path)["presentations/fnal/event/0000/2/a200-slides.org"]
        assert "A new version" in doc and "Hello slides" not in doc

    def test_a_file_with_no_text_is_noted_and_not_tried_again(self, tmp_path):
        with serving_site(tmp_path, **{"scan.pdf": pdf("")}) as server:
            slurp(server, tmp_path, detail="agenda", materials="all", category=3)
            assert convert_command(tmp_path).returncode == 0
            doc = next(iter(self.texts(tmp_path).values()))
            assert ":STATUS: empty" in doc and "No text was found" in doc and "#+begin_example" not in doc

    def test_a_file_that_will_not_convert_fails_the_command_and_leaves_nothing(self, tmp_path):
        with serving_site(tmp_path, **{"broken.pptx": b"not a zip", "fine.pdf": pdf("fine")}) as server:
            slurp(server, tmp_path, detail="agenda", materials="all", category=3)
            done = convert_command(tmp_path)
            assert done.returncode != 0 and "broken.pptx" in done.stderr and "not a pptx" in done.stderr
            assert list(self.texts(tmp_path)) == ["presentations/fnal/event/0000/2/a201-fine.org"]  # the rest went on

    def test_only_the_kinds_asked_for_are_converted(self, tmp_path, world):
        slurp(world, tmp_path, detail="agenda", materials="all", category=3)
        done = convert_command(tmp_path, "--types", "pdf")
        assert done.returncode == 0
        assert [k.rsplit("/", 1)[1] for k in self.texts(tmp_path)] == ["a200-slides.org"]

    def test_plan_converts_nothing(self, tmp_path, world):
        slurp(world, tmp_path, detail="agenda", materials="all", category=3)
        done = convert_command(tmp_path, "-n")
        assert done.returncode == 0 and not (tmp_path / "out").exists()

    def test_the_directory_defaults_to_that_of_orger(self, tmp_path, world):
        slurp(world, tmp_path, detail="agenda", materials="all", category=3)
        (tmp_path / "config" / "orgface").mkdir(parents=True)
        (tmp_path / "config" / "orgface" / "config.toml").write_text(f'[orger.indico]\noutput = "{tmp_path / "there"}"\n')
        env = {**os.environ, "XDG_CACHE_HOME": str(tmp_path / "cache"), "XDG_CONFIG_HOME": str(tmp_path / "config"),
               "MY_CONFIG": str(tmp_path / "hpi")}
        env.pop("PYTHONPATH", None)
        done = subprocess.run([sys.executable, "-c", "from orgface import main; main()", "convert", "indico"],
                              capture_output=True, text=True, cwd=tmp_path, env=env, check=False)
        assert done.returncode == 0, done.stderr
        assert list((tmp_path / "there").rglob("a200-slides.org"))

    def test_without_a_journal_the_error_says_so(self, tmp_path, world):
        done = convert_command(tmp_path)
        assert done.returncode != 0 and "no Indico journal" in done.stderr + done.stdout
