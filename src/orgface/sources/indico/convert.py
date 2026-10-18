# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Text of the files a slurp of Indico downloaded, as org files to search.

``slurp indico`` can download the slides and papers attached to talks.  They stay
where they were put, on this computer, because there are too many and too big to
synchronise.  What is useful to keep with the notes, and to search, is their
text.  For each downloaded file this makes one org file, beside the page of the
event it belongs to (see ``orger.modules.indico`` for the layout), holding the
text and links back to the talk, the event and the site.

Each file is its own document, so that a search that finds a word in some slides
lands in those slides, whose properties say which talk and which event, and the
index of the content store (``org store add``) takes them one by one.

Converting is by the tools of the file type: ``pdftotext`` for PDF, ``antiword``
for old Word files, and the XML inside the zip of the modern formats (PPTX, DOCX,
ODP, ODT, XLSX), which is read here without a library, taking care that a file
from the internet cannot make it use more memory than a limit.  Other formats
can go through LibreOffice to PDF.  A file whose tool is missing is skipped and
said so.

A file is converted once: the text keeps the site's checksum of the file, and a
file whose checksum is the same is left alone.  Nothing in this module needs
orger or HPI until it is asked to make the files.
"""

from __future__ import annotations

import html
import logging
import re
import shutil
import subprocess
import tempfile
import zipfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ... import hpi
from ...config import ConfigError, parse_int, parse_path, parse_size, parse_str
from .. import setting

log = logging.getLogger(__name__)


class ConvertError(Exception):
    """A file could not be turned into text."""


class IndicoConvertError(Exception):
    """Something the user can act on went wrong."""


CONVERT_SETTINGS = (
    setting(
        "convert", "indico", "output", None, parse_path,
        "The directory of org files, as `orger indico` makes it; the output of [orger.indico] when unset.",
    ),
    setting(
        "convert", "indico", "types", "pdf,pptx,docx,odp,odt,xlsx,doc,txt,md", parse_str,
        "The kinds of file to convert, by extension, separated by commas; add ppt, xls or rtf to "
        "convert those through LibreOffice, which is slow.",
    ),
    setting(
        "convert", "indico", "max_size", "200MB", parse_size,
        "Convert no file bigger than this.",
    ),
    setting(
        "convert", "indico", "max_text", "2MB", parse_size,
        "Keep no more than this much text of a file.",
    ),
    setting(
        "convert", "indico", "timeout", 120, parse_int,
        "Seconds a conversion may take.",
    ),
    setting(
        "convert", "indico", "hpi_config", None, parse_path,
        "HPI's config directory, the one holding my/config; $MY_CONFIG or ~/.config/my when unset.",
    ),
)

#: The most a member of a zip may be when read, whatever its header says.
MEMBER_LIMIT = 64 << 20


# -- the text of one file -----------------------------------------------------------


def extension(path: Path | str) -> str:
    return Path(str(path)).suffix.lstrip(".").lower()


def _member(archive: zipfile.ZipFile, name: str) -> str:
    """One member of a zip as text, reading no more than :data:`MEMBER_LIMIT`."""
    try:
        with archive.open(name) as stream:
            data = stream.read(MEMBER_LIMIT + 1)
    except KeyError as exc:
        raise ConvertError(f"no {name} in the file") from exc
    if len(data) > MEMBER_LIMIT:
        raise ConvertError(f"{name} is more than {MEMBER_LIMIT >> 20} MB unpacked")
    return data.decode("utf-8", "replace")


def _text(xml: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", xml))


def _paragraphs(xml: str, paragraph: str, run: str) -> list[str]:
    """The text of the paragraphs of some XML, each made of the text of its runs."""
    found = []
    for block in re.findall(rf"<{paragraph}[ >].*?</{paragraph}>", xml, re.DOTALL):
        block = re.sub(r"<(?:w:tab|a:tab)\s*/>", f"<{run}>\t</{run}>", block)
        block = re.sub(r"<(?:w:br|a:br)\s*/?>", f"<{run}>\n</{run}>", block)
        pieces = re.findall(rf"<{run}(?:\s[^>]*)?>(.*?)</{run}>", block, re.DOTALL)
        line = html.unescape("".join(pieces))
        if line.strip():
            found.append(line)
    return found


def _number(name: str) -> int:
    found = re.search(r"(\d+)\.xml$", name)
    return int(found.group(1)) if found else 0


def pptx_text(path: Path) -> str:
    """The text of the slides, and of their notes, in order."""
    out = []
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        slides = sorted((n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)), key=_number)
        for index, name in enumerate(slides, 1):
            lines = _paragraphs(_member(archive, name), "a:p", "a:t")
            out.append(f"--- slide {index} ---\n" + "\n".join(lines))
            notes = f"ppt/notesSlides/notesSlide{_number(name)}.xml"
            if notes in names:
                said = _paragraphs(_member(archive, notes), "a:p", "a:t")
                if said:
                    out.append("notes:\n" + "\n".join(said))
    return "\n\n".join(out)


def docx_text(path: Path) -> str:
    with zipfile.ZipFile(path) as archive:
        return "\n".join(_paragraphs(_member(archive, "word/document.xml"), "w:p", "w:t"))


def odf_text(path: Path) -> str:
    """The text of an OpenDocument presentation or text, with its slides told apart."""
    with zipfile.ZipFile(path) as archive:
        xml = _member(archive, "content.xml")
    out = []
    pages = re.split(r"<draw:page[ >]", xml)
    for index, page in enumerate(pages[1:] or [xml], 1):
        lines = []
        for block in re.findall(r"<text:(?:p|h)[ >].*?</text:(?:p|h)>", page, re.DOTALL):
            block = re.sub(r"<text:s[^>]*/>", " ", block)
            block = re.sub(r"<text:tab\s*/>", "\t", block)
            line = _text(block)
            if line.strip():
                lines.append(line)
        out.append((f"--- slide {index} ---\n" if len(pages) > 1 else "") + "\n".join(lines))
    return "\n\n".join(out)


def xlsx_text(path: Path) -> str:
    """The strings of a spreadsheet, which is the words in it; its numbers say little out of place."""
    with zipfile.ZipFile(path) as archive:
        xml = _member(archive, "xl/sharedStrings.xml")
    return "\n".join(
        line for block in re.findall(r"<si>.*?</si>", xml, re.DOTALL) if (line := _text(block)).strip()
    )


def _run(command: list[str], timeout: int) -> str:
    if shutil.which(command[0]) is None:
        raise ConvertError(f"{command[0]} is not installed")
    try:
        done = subprocess.run(command, capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise ConvertError(f"{command[0]} took more than {timeout} seconds") from exc
    if done.returncode != 0:
        said = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise ConvertError(f"{command[0]} failed: {said[-1] if said else done.returncode}")
    return done.stdout.decode("utf-8", "replace")


def pdf_text(path: Path, timeout: int) -> str:
    return _run(["pdftotext", "-enc", "UTF-8", "-q", str(path), "-"], timeout)


def via_pdf(path: Path, timeout: int) -> str:
    """Anything LibreOffice reads, through a PDF it makes in a temporary directory."""
    with tempfile.TemporaryDirectory(prefix="orgface-convert-") as scratch:
        _run(
            ["soffice", "--headless", "--convert-to", "pdf", "--outdir", scratch, str(path)],
            timeout,
        )
        made = list(Path(scratch).glob("*.pdf"))
        if not made:
            raise ConvertError("LibreOffice made nothing")
        return pdf_text(made[0], timeout)


def plain_text(path: Path, limit: int) -> str:
    with path.open("rb") as stream:
        return stream.read(limit + 1).decode("utf-8", "replace")


#: How each kind of file is made into text, with a name for the properties of the result.
CONVERTERS: dict[str, tuple[str, Callable[[Path, int], str]]] = {
    "pdf": ("pdftotext", pdf_text),
    "pptx": ("pptx", lambda p, t: pptx_text(p)),
    "docx": ("docx", lambda p, t: docx_text(p)),
    "odp": ("odf", lambda p, t: odf_text(p)),
    "odt": ("odf", lambda p, t: odf_text(p)),
    "ods": ("odf", lambda p, t: odf_text(p)),
    "xlsx": ("xlsx", lambda p, t: xlsx_text(p)),
    "doc": ("antiword", lambda p, t: _run(["antiword", "-w", "0", str(p)], t)),
    "txt": ("text", lambda p, t: plain_text(p, 8 << 20)),
    "md": ("text", lambda p, t: plain_text(p, 8 << 20)),
    "ppt": ("libreoffice", via_pdf),
    "xls": ("libreoffice", via_pdf),
    "rtf": ("libreoffice", via_pdf),
}


def extract(path: Path, kind: str, timeout: int = 120) -> tuple[str, str]:
    """The text of a file of the extension ``kind``, and the name of what made it.

    Raises :class:`ConvertError` if it cannot be done.
    """
    if kind not in CONVERTERS:
        raise ConvertError(f"no way to make text of a .{kind} file")
    name, convert = CONVERTERS[kind]
    try:
        return convert(path, timeout), name
    except zipfile.BadZipFile as exc:
        raise ConvertError(f"not a {kind} file: {exc}") from exc
    except OSError as exc:
        raise ConvertError(str(exc)) from exc


def tidy(text: str, limit: int) -> tuple[str, bool]:
    """Text fit for an org example block, and whether it had to be cut to ``limit`` bytes.

    Page breaks become blank lines, control characters and trailing spaces go,
    and a run of blank lines is one.  A line org would take for a heading or a
    keyword is protected the way org does it, with a comma.
    """
    text = text.replace("\f", "\n\n").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    lines = [line.rstrip() for line in text.split("\n")]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip("\n")
    cut = len(text.encode("utf-8")) > limit
    if cut:
        text = text.encode("utf-8")[:limit].decode("utf-8", "ignore").rsplit("\n", 1)[0]
    protected = [("," + line) if re.match(r"(,*)(\*|#\+)", line) else line for line in text.split("\n")]
    return "\n".join(protected), cut


# -- the org file ------------------------------------------------------------------------


def document(
    *,
    layout: Any,
    attachment: Any,
    event: Any,
    talk: Any | None,
    text: str,
    converter: str,
    status: str,
    cut: bool,
) -> str:
    """The org file for the text of one attachment.

    ``layout`` is ``orger.modules.indico``, which knows where files go and how entries are named.
    """
    import uuid

    a, e = attachment, event
    here = layout.text_file(a.instance, a.event, a.id, a.filename)
    key = layout._custom_id(a.instance)
    site = e.url.split("/event/")[0]
    name = a.filename or a.title
    links = []
    if e.has_agenda:
        page = layout.event_file(e.instance, e.id)
        if talk is not None:
            links.append(
                f"Talk: [[file:{layout._relative(here, page)}::#indico_{key}_e{e.id}_c{talk.id}][{talk.title}]]"
            )
        links.append(f"Event: [[file:{layout._relative(here, page)}::#indico_{key}_e{e.id}][{e.title}]]")
    else:
        links.append(f"Event: [[{e.url}][{e.title}]]")
    if a.url:
        links.append(f"File on the site: [[{a.url}][{name}]]")
    properties = {
        "ID": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{a.url or site + '/attachment/' + str(a.id)}#text")),
        "CUSTOM_ID": f"indico_{key}_a{a.id}_text",
        "ATTACHMENT_ID": str(a.id),
        "EVENT_ID": str(a.event),
        "CHECKSUM": a.checksum or "",
        "FILENAME": name,
        "CONVERTER": converter,
        "STATUS": status,
    }
    if a.contribution is not None:
        properties["CONTRIBUTION_ID"] = str(a.contribution)
    drawer = "\n".join(f":{k}: {v}" for k, v in properties.items() if v != "")
    title = f"{name}" + (f" -- {talk.title}" if talk is not None else f" -- {e.title}")
    body = "No text was found in the file. It may be pictures only." if status == "empty" else (
        f"#+begin_example\n{text}\n#+end_example" + ("\n(The text is cut short here.)" if cut else "")
    )
    return (
        "# This file is AUTOGENERATED by orgface convert indico\n"
        "# It is the text of a file attached on the site; edit nothing here, it will be made again if that file changes.\n"
        f"#+title: {title}\n#+filetags: :indico:{key}:text:\n\n"
        f"* Text of {name}\n:PROPERTIES:\n{drawer}\n:END:\n" + "\n".join(links) + f"\n{body}\n"
    )


def current(target: Path, checksum: str | None) -> bool:
    """Whether the text already made at ``target`` is of the file with this checksum."""
    if checksum is None or not target.is_file():
        return False
    try:
        head = target.read_text(encoding="utf-8")[:4000]
    except OSError:
        return False
    found = re.search(r"^:CHECKSUM: (\S+)$", head, re.MULTILINE)
    return bool(found and found.group(1) == checksum)


# -- the run ---------------------------------------------------------------------------------


@dataclass
class Result:
    converted: int = 0
    unchanged: int = 0
    empty: int = 0
    failed: list[str] = field(default_factory=list)
    skipped: dict[str, int] = field(default_factory=dict)

    def summary(self) -> str:
        parts = [f"{self.converted} converted", f"{self.unchanged} already done"]
        if self.empty:
            parts.append(f"{self.empty} without text")
        parts += [f"{n} skipped ({why})" for why, n in sorted(self.skipped.items())]
        if self.failed:
            parts.append(f"{len(self.failed)} failed")
        return ", ".join(parts)


def wanted_files(events: Iterable[Any]) -> Iterable[tuple[Any, Any, Any | None]]:
    """Each downloaded file with its event and the talk it is attached to, if any."""
    for e in events:
        if isinstance(e, Exception):
            continue
        for a in e.attachments:
            yield a, e, None
        for c in e.contributions:
            for a in c.all_attachments:
                yield a, e, c


def convert_all(
    events: Iterable[Any],
    output: Path,
    *,
    types: Iterable[str],
    max_size: int | None,
    max_text: int,
    timeout: int,
    again: bool = False,
    dry_run: bool = False,
    progress: Callable[[str], None] = lambda message: None,
) -> Result:
    """Make an org file of the text of each downloaded attachment of ``events`` that wants one."""
    from orger.modules import indico as layout
    from orger.tree import write_if_changed

    wanted = {t.strip().lower().lstrip(".") for t in types if t.strip()}
    result = Result()
    done: set[tuple[str, int]] = set()
    for a, e, talk in wanted_files(events):
        if a.kind != "file" or a.path is None or (a.instance, a.id) in done:
            continue
        done.add((a.instance, a.id))
        kind = extension(a.filename or a.path.name)
        if kind not in wanted:
            result.skipped["other kind"] = result.skipped.get("other kind", 0) + 1
            continue
        if kind not in CONVERTERS:
            result.skipped["no converter"] = result.skipped.get("no converter", 0) + 1
            continue
        if max_size is not None and (a.size or a.path.stat().st_size) > max_size:
            result.skipped["too big"] = result.skipped.get("too big", 0) + 1
            continue
        target = output / layout.text_file(a.instance, a.event, a.id, a.filename)
        if not again and current(target, a.checksum):
            result.unchanged += 1
            continue
        if dry_run:
            progress(f"would convert {a.path}")
            result.converted += 1
            continue
        progress(f"{a.path.name} ({a.size or '?'} bytes)")
        try:
            text, converter = extract(a.path, kind, timeout)
        except ConvertError as exc:
            log.warning("%s: %s", a.path, exc)
            result.failed.append(f"{a.path}: {exc}")
            continue
        text, cut = tidy(text, max_text)
        status = "ok" if text.strip() else "empty"
        if status == "empty":
            result.empty += 1
        write_if_changed(
            target,
            document(
                layout=layout, attachment=a, event=e, talk=talk, text=text,
                converter=converter, status=status, cut=cut,
            ),
        )
        result.converted += 1
    return result


def run(
    *,
    output: Path,
    types: str,
    max_size: int | None,
    max_text: int | None,
    timeout: int,
    hpi_config: Path | None,
    again: bool = False,
    dry_run: bool = False,
    progress: Callable[[str], None] = lambda message: None,
) -> Result:
    """Convert what the journal says was downloaded, into the directory ``output``."""
    hpi.prepare(hpi_config)
    try:
        import my.indico.export as src
        import orger.modules.indico  # noqa: F401
    except ImportError as exc:
        raise IndicoConvertError(f"{exc}; install the extra: uv tool install -e '.[indico]'") from exc
    try:
        events = list(src.events())
    except (RuntimeError, ConfigError) as exc:
        raise IndicoConvertError(str(exc)) from exc
    return convert_all(
        events, output,
        types=types.split(","), max_size=max_size, max_text=max_text or (2 << 20), timeout=timeout,
        again=again, dry_run=dry_run, progress=progress,
    )
