---
name: add-source
description: Add a new data "source" (a web service, an export, a local log) so that it flows through karlicoss's HPI, orger, and orgface. Use when asked to add support for a new service or data set to `orgface slurp` / `orgface orger`, to HPI (`my.NAME`), or to orger (`orger.modules.NAME`).
---

# Adding a source to HPI, orger and orgface

A *source* is one place personal data comes from.  This skill describes
what it takes to make one flow end to end, and the order to do it in.  The
worked example in this repository is `github`
(`src/orgface/sources/github/`); the second is `inspirehep`.  Read the one
closest to your case before starting.

## The pipeline and who owns each stage

```
service/API ──slurp──▶ dump files ──HPI──▶ typed Python objects ──orger──▶ .org file
 (outside)    exporter   (durable)   my.NAME    (dataclasses)    Mirror     (disposable)
              └──────── orgface slurp NAME ────┘                └ orgface orger NAME ┘
```

| Stage | Lives in | Job | Must not |
|---|---|---|---|
| Exporter ("slurp") | an `*export` package, **or** `orgface.sources.NAME` | Talk to the service, write the response to disk unchanged | Interpret the data |
| Dump files | `$XDG_DATA_HOME/orgface/slurp/NAME/...` | The durable record. Dated JSON, one file per day | Be hand-edited |
| HPI module | `HPI/src/my/NAME/` | Find the files, parse them, give typed objects | Fetch from the network, import orgface |
| orger module | `orger/src/orger/modules/NAME.py` | Turn HPI's objects into an org tree | Parse raw JSON |
| orgface source | `src/orgface/sources/NAME/` | Run the exporter and orger from the command line, with config | Contain data logic in the Click layer |

The dump is the contract between the first two stages and the third.
Everything after the dump can be regenerated, so fix parsing bugs in HPI and
re-run; never re-fetch to fix a parsing bug.

The three code bases are independent repositories.  HPI and orger must work
with no knowledge of orgface (they are karlicoss's ecosystem and may be sent
upstream as pull requests); orgface depends on them, never the reverse.

## Step 0: decide, with evidence

1. **Is there already an exporter?** karlicoss publishes `ghexport`,
   `hypexport`, `rexport` and others, each with a `dal.py`.  If one exists
   and does what is wanted, use it as `github` does: orgface calls it, HPI
   wraps its DAL, and there is no client to write.  If not, write a small
   client in orgface (`sources/NAME/client.py`) and have HPI read the
   dumps itself (HPI's `MODULE_DESIGN.org` allows a module to contain its own
   parsing).  Do not add a dependency on a third-party client library
   unless it does exactly what is needed.  **Check that a package is what
   its name says** before depending on it: `indico-client` on PyPI is the
   client of indico.io, a machine learning company, not of the Indico event
   system.  Look at its summary, home page and a few lines of its source
   (`uv pip install` it into a scratch venv under the scratchpad, not into
   the project), and search for what the service's own community uses.
   Reuse `orgface.httpclient.JsonClient` (pause, retries, `Retry-After`,
   atomic downloads, credentials that never follow a redirect to another
   host) for a DIY client instead of writing another retry loop.
2. **Make real requests before designing anything.**  Use `curl` and
   `python -m json.tool`.  Find out: authentication; pagination; page-size
   limit; rate limits (and the status code and header used to signal them);
   whether a field-selection parameter exists (it can shrink responses by
   10x); which endpoints exist for *the user's own* data; which of
   them return "nothing" for this user (then the query shape may be wrong:
   test it with a record you know has results before concluding it is empty).
   Probe query syntax variations one at a time: the same idea may need
   `field:value`, a record number or a full URL depending on the field, and
   boolean `or` may work in one collection and silently match nothing in
   another (then fetch one record at a time).  Check the real data for
   inconsistencies you will have to absorb (the same collaboration
   appearing with and without a record number; dates that are only a year).
   Save representative responses in the scratchpad.  Probe the *limits* of
   what you send: the largest page, whether it depends on a detail level,
   whether the page limit is applied before or after items the caller may not
   see are filtered out (then a short page does not mean the end, and an
   empty one may not either), and which user agents a gateway in front of the
   service lets through (one site refused Python, browsers and orgface, and
   allowed `curl`).  Compare two ways of getting the same set until they
   agree; one way returned a fifth of what the other did.  Without the
   credentials a real use needs, say so, build what can be checked
   (`--plan`, `--check`) and test the credential paths against a stand-in
   server, and write in the docs which parts have not met the real service.
3. **Check which repositories are writable.**  Run `touch` in each.  Under
   a sandbox HPI and orger may be read-only: say so up front, stage the new
   files in a writable directory laid out like the repositories
   (`STAGE/HPI/src/my/NAME/`, `STAGE/orger/src/orger/modules/NAME.py`), and
   tell the user what to copy or which path to make writable.  Do not work
   around it.  To test staged files without touching the repositories,
   copy them into orgface's virtualenv `site-packages` (`my/NAME`,
   `orger/modules/NAME.py`) and **remove them afterwards**, so the test
   results do not claim more than the user's installation can do.  Note that
   `orger.modules` is a namespace directory inside a regular package, so a
   `PYTHONPATH` overlay cannot add a module to it; `my` can be overlaid.
4. **Names.**  One name, lowercase, used identically everywhere:
   `my.NAME`, `orger.modules.NAME`, `orgface slurp NAME`, `[slurp.NAME]`,
   `ORGFACE_SLURP_NAME_*`, the pyproject extra `NAME`.  A name containing a
   hyphen is a trap; avoid it.

## Step 1: define the dump

- JSON, UTF-8, written atomically (temp file *beside* the directory, then
  `os.replace`), one file per day: `NAME-YYYY-MM-DD.json`.  A second fetch on
  the same day replaces the first.  HPI reads **every file** in the
  directory, so nothing else may live there.
- Keep what the service returned, minus pure noise (hypermedia `links`,
  fields you asked not to receive).  Add a small envelope, never reshape the
  records: `{"format": 1, "fetched": "<UTC ISO>", ...}`.  `format` lets HPI
  say clearly when it meets a dump it cannot read.
- Say how dumps combine, and write it in the HPI module's docstring.  Two
  cases.  *Snapshots of a whole state* (a person's profile and papers,
  fetched in full each time): for each part of the dump the **newest dump
  that has that part wins**, so older dumps are only history and a partial
  dump (`--include seminars`) does not hide the rest.  Do not union records
  across days: a paper removed from the profile would live on.  *Event
  streams* (GitHub): union the files and de-duplicate by event id.
  *Observations of parts of something too big to keep whole* (Indico: many
  sites, and each run sees the pieces its view selects): a *journal*.  One
  immutable file per run, named for when, where and what
  (`20261018T114720Z~fnal~mine.json`; `dumps.write_json`), each record
  marked with how much of it was fetched.  Reading puts them together
  oldest first, per record and per part: the newest observation of the
  record wins, and the newest observation *that has a part* wins that part,
  so a later, shallower view never hides what an earlier, deeper one
  fetched.  Nothing is deleted; say that in the docs.  Downloaded files go
  outside the directory HPI reads, at a path made from the service's own
  ids and checksum so that the same bytes land in the same place.
- Keep `fetched` and each record's own update timestamp for debugging.
- Request only needed fields.  Unbounded fields (an author list of 3000
  names) can make a response a thousand times bigger than the rest.

## Step 2: HPI module (`HPI/src/my/NAME/`)

HPI is a namespace package: `my/` has no `__init__.py`, and a user may
override any file from their own `$MY_CONFIG/my/`.  So make NAME a
**directory** even if it starts with one file, so later splitting is not a
breaking change.

Typical layout:

```
my/NAME/common.py   dataclasses: the model, shared by every sub-source
my/NAME/export.py   config + reading dump files + parsing into the model
my/NAME/all.py      only if several sub-sources are merged (like my.github.all)
```

Follow `my/hypothesis.py` and `my/github/ghexport.py` for the idiom:

- A module docstring one line long; HPI's docs are generated from it.
- `REQUIRES = [...]` for pip dependencies, only if any.
- Config is a dataclass inheriting `my.config.NAME` and made with
  `make_config`:

  ```python
  from my.config import NAME as user_config
  from my.core import Paths, get_files, make_config

  @dataclass
  class NAME(user_config):
      '''Reads the JSON dumps written by `orgface slurp NAME`.'''
      export_path: Paths
      '''path[s]/glob to the dumps'''

  config = make_config(NAME)
  ```
  Config attributes the user must set have no default; optional ones do.
- `inputs()` returns `get_files(config.export_path)` (sorted).
- Public functions return `Iterator[Res[Thing]]` (`Res[T] = T | Exception`):
  a record that fails to parse is **yielded as the exception**, not raised,
  so one bad record never hides the rest.  Consumers filter with
  `isinstance(x, Exception)`.
- The model is plain `@dataclass(frozen=True)` / `NamedTuple` types with
  only the fields a consumer wants, plus a stable id and the originating
  URL.  Dates become `date`/`datetime` (timezone-aware if the source says),
  partial dates ("2000", "1993-05") are kept as text and also given a best
  effort `date`.
- `stats()` returning `{**stat(fn1), **stat(fn2)}` for `hpi doctor`.
- Add a row to HPI's `README.org` module table and a section to its
  module docs if the repo has them (`doc/MODULES.org` is partly generated).
- A test beside the code (`src/my/tests/NAME.py`) using `tmp_config` and a
  tiny fixture dump.

Keep the module free of network access and of any import from orgface.

## Step 3: orger module (`orger/src/orger/modules/NAME.py`)

A `Mirror` regenerates a read-only file from scratch.  The shape is fixed
and short:

```python
#!/usr/bin/env python3
from orger import Mirror
from orger.common import dt_heading, error
from orger.inorganic import link, node

class NAME(Mirror):
    def get_items(self) -> Mirror.Results:
        import my.NAME.export as src      # import here: --help must work without HPI
        for item in src.things():
            if isinstance(item, Exception):
                yield error(item)
                continue
            yield node(heading=..., tags=..., properties={...}, body=..., children=[...])

if __name__ == '__main__':
    NAME.main()
```

- One `node(...)` per record; group with a parent node and `children=`.
  Several top-level groups are fine: a "Profile", "Publications" and so on.
- `dt_heading(dt, heading)` puts a timestamp in a heading but wants a
  `datetime`; for a plain `date` call `timestamp_with_style(d,
  settings.DEFAULT_TIMESTAMP_STYLE)` from `orger.inorganic`/`orger.common`.
- Bodies: org is sensitive to lines beginning `*`; orger sanitises bodies.
  Convert markup with `orger.pandoc.to_org(text, from_='gfm')` only for text
  that really is Markdown; plain text goes in as is.
- Put identifiers (DOI, arXiv id, record number) in `properties`, not the
  heading; put categories in `tags` (orger sanitises them).
- Make entries linkable from other org files: give each an `ID` and a
  `CUSTOM_ID` property.  The `ID` must be **stable**: derive it with
  `uuid.uuid5(NAMESPACE_URL, <what the entry is, e.g. its URL>)`, never a
  random uuid, or every regeneration breaks the links.  `CUSTOM_ID` should
  be readable (a citation key, a sanitised name), unique in the file (hand
  them out from one registry that suffixes clashes), and made of letters,
  digits, `_`, `.`, `-` so `[[#id]]` works.  Cross-reference within the file
  with `[[#custom-id][title]]`.  Test that ids are unique, links all
  resolve, and two runs give identical output.  When what is slurped grows
  over time (views), derive IDs and CUSTOM_IDs only from the service's own
  numbers, never from titles, from which view found the entry or from its
  place in the file, and test that every ID of the file made after one view
  is unchanged, with the same CUSTOM_ID, after more views are added.  Mind
  which of a service's numbers is unique (a talk's number within its event
  is not the one in its URLs).  Which records belong
  together (papers of an experiment) is data and comes from HPI, not from
  orger.
- Do not parse JSON here.  If orger needs something HPI does not offer, add
  it to HPI.
- One file does not suit every source.  When the data is big, or its parts
  want linking to, searching and synchronising one by one, use orger's `Tree`
  (`orger/tree.py`, which the indico module is the example of): `get_files()`
  yields `(path, header lines, nodes)`, and the output is a directory whose files are
  written only if their text changed, read-only, never deleted.  Make the paths
  stationary: built from the service's own numbers, not from titles or from where
  something sits in a hierarchy that can be edited; say the hierarchy in index
  pages instead.  Give each entry one ID in one file only (`org-id` cannot
  cope with a duplicate), including the items of agenda files, which are not the
  event pages' IDs.  Put anything large (raw downloads) outside the directory;
  `:ATTACH_DIR:` with `~` in the path and `attachment:` links let org-attach
  open files that are not synchronised.
- Check it two ways: `python -m orger.modules.NAME --stdout`, and the module's
  own `make_test` if it has one.

### A `convert` part

If a slurp keeps files that are not text, a `convert` part makes org files of
their text between the slurp and the orger (`orgface.sources.indico.convert` is
the example; `orgface convert NAME`, `[convert.NAME]`, `CONVERT = Source(kind="convert", ...)`).
`org run` runs a name's parts in the order slurp, convert, orger.  Rules that came
from it: the layout functions that say where a text goes live in the orger module
and are imported by the convert, never copied; the text is one org document per file,
in an example block with the lines org would take for structure comma-protected;
store the source file's checksum in a property and skip a file whose checksum is
unchanged; a file with no text gets a document saying so (so it is not retried),
one that fails is reported and left for the next run, and the command fails at
the end; read zip-based formats with the standard library but never unpack more
than a limit; run tools with a timeout; the convert reads the user's data through
HPI like the orger does.

## Step 4: the orgface source (`src/orgface/sources/NAME/`)

Layers, as everywhere in orgface (`CLAUDE.md`): the Click layer contains no
data logic.

```
sources/NAME/__init__.py   builds SLURP and ORGER = Source(...)
sources/NAME/cli.py        Click commands; resolve settings; call core; report errors
sources/NAME/core.py       settings tuples, the NAMEError, slurp and orger logic
sources/NAME/client.py     (DIY exporter only) HTTP + pagination; no Click, no config
```

- Bundled sources are discovered by being subpackages of `orgface.sources`;
  there is no list to add to.
- `core.py` and `__init__.py` must import without the source's third-party
  dependencies, so `orgface slurp --list` can say what is missing.  Import
  `orger`/`my` inside functions.  `Source.requires` names the modules that
  must be importable; give the ORGER half `requires=("orger", "my")`.
- Settings: declare with `setting("slurp", "NAME", key, default, coerce,
  help)`; this fixes the table `[slurp.NAME]` and the variable
  `ORGFACE_SLURP_NAME_KEY`.  Commands call `resolve_section(ctx.config,
  "slurp.NAME", core.SLURP_SETTINGS, {overrides from the command line})`.
  A secret gets `secret=True` and a sibling `KEY_passname` setting; resolve
  with `passstore.secret()`.  Settings put in the wrong half's table are an
  error by design.
- A source with several *instances* (sites, accounts) or several named
  *selections* (views) keeps them as sub-tables
  (`[slurp.NAME.instance.fnal]`, `[slurp.NAME.view.mine]`).  Declare each as
  one setting (`instance`, `view`) whose coercer reads the whole table into
  frozen dataclasses and rejects an unknown key, a bad value or a name that
  cannot go in a file name, saying which table.  Their secrets use
  `KEY_passname` keys inside the sub-table; there are no environment
  variables for them.  Check a view's references to instances when the
  config is loaded, not when it is run.
- Give a source with a selection `--plan` (say what would be asked, ask
  nothing), `--check` (does it answer, whom does it think I am), the
  ability to name views, and a way to make one on the spot.  One failing
  instance must not stop the others; fail at the end, and say how many.
- Raise `NAMEError` from core; the CLI turns it into `click.ClickException`.
- **Reuse, do not copy.**  Shared helpers live outside the source packages:
  `orgface.dumps` (atomic dated JSON files, default directories) and
  `orgface.hpi` (find HPI's config, run an orger `Mirror` to a file or
  stdout).  If the new source needs something a previous source already has
  privately, move it there and make the old source use it, with its tests
  still green.
- Every command emits help when given nothing and accepts `-h/--help`
  (`context_settings=HELP`).
- Add the extra to `pyproject.toml`: `NAME = ["orger", "HPI[optional]", ...]`
  and include it in the `dev` group's `orgface[...]` list; add it to
  `install.sh`.  If orger or HPI changes live only in the user's forks,
  `install.sh` must install those (`--with 'orger@git+https://...'`).
- Docs: add the source to `docs/org/command-slurp.org`,
  `docs/org/command-orger.org`, and the lists in `README.org` and
  `docs/org/sources.org`; a settings example with the defaults.
- Tests (`tests/test_NAME.py`; keep them independent and avoid mocking
  internals):
  - The client against a **local HTTP server** run in a thread
    (`tests/fake_inspire.py` is a model), answering with canned responses
    that are keyed by the exact query, so a test also pins what the client
    must ask (and that it encodes it properly).  Cover pagination, a
    rate-limit answer with `Retry-After`, a server error, a missing record,
    and a next-page link to another host.  Inject the clock (`sleep=`) and
    start the server with a short `poll_interval`, or each test costs half a
    second.  Give any politeness delay a setting so the CLI tests can set it
    to 0.
  - `write_dump`-style file handling through `tmp_path`.
  - The Click commands with `CliRunner`.
  - The org side against **real HPI and orger in a subprocess**: HPI keeps
    its config in module globals that one process can set only once.  Point
    `MY_CONFIG` at a temp directory holding `my/config/__init__.py` with
    the class for NAME.  `pytest.importorskip` the optional parts.
  - Keep the fixture small and shaped like the real response.

## Step 5: the user's own HPI configuration

HPI finds its settings in `$MY_CONFIG` (default `~/.config/my`), file
`my/config/__init__.py`.  The user must add a class named NAME there whose
`export_path` matches the directory `slurp` writes to, and, if they use
`core.disabled_modules` to silence other modules, allow `my.NAME`.  This
file is the user's, not part of any of the three repositories: show the
snippet and ask, or edit it only when allowed.

## Step 6: verify end to end, then report

1. `uv run pytest` in orgface, `-m 'not emacs and not embed'` if those
   services are absent.
2. HPI: `hpi doctor my.NAME` and the module's test.
3. A real fetch: `orgface slurp NAME ...`, then `orgface orger NAME --stdout`,
   and read the output as the user would.  Look for the things only real
   data shows: huge records, missing optional fields, odd characters.
4. `orgface slurp --list` and `orgface orger --list` show the source as
   installed.
5. `orgface run NAME -n` shows the graph with the two nodes.
6. Say plainly what was and was not done, and which repositories hold
   uncommitted changes.  Commit only when asked; one commit per repository,
   and keep HPI/orger changes free of orgface specifics so they could be
   upstreamed.

## Pitfalls seen so far

- Naming collisions in properties: a service's own "ID" and your record
  number (`INSPIRE_ID` vs `INSPIRE_RECID`).  Check the property names of one
  rendered node.
- Matching "the same thing" across sources by an id that one source omits
  (collaborations named in papers have no record number half the time):
  match by normalised name first, then id, and test with a name like `MINOS`
  versus `MINOS+` that a careless normaliser would merge.
- The docs elsewhere may already use the new name as a made-up example
  (`docs/org/sources.org` used `inspirehep` for a hypothetical plugin); search
  for the name before starting and rename the example.

- A package with the service's name on PyPI that is another product's
  client (Step 0).
- Believing a short page is the last one when the service filters after it
  pages; ending a listing on a run of empty pages instead, and testing with a
  stand-in that puts invisible items before each visible one.
- A page limit that differs by detail level, found only by asking for more.
- Guessing what a service's errors mean.  When the service is open source,
  fetch its release (a wheel on PyPI is a zip: read it, do not install it)
  and read the code that raises them: it settled that Indico's export API
  never refuses for lack of access, so a 403 was a gateway's, and that its
  event access keys live in the web session, so no setting could pass them.
  Quote what a refusal said and who said it (`Server` header, HTML title).
- Treating a filter as a selection.  A `--mine` that must look at everything
  to find a few costs what everything costs; find the cheapest listing that
  shows what the filter needs, and say in the docs what is looked through.
- `uv run` re-syncs the environment and removes the editable HPI and orger
  installs; after `uv pip install -e ...` use `uv run --no-sync` for tests,
  ruff and mypy.
- Forgetting that a first run of a broad view may take a long time: log one
  line per window of work, and give the run node a generous timeout.
- Read-only sibling repositories under a sandbox (see Step 0).
- Writing the temp file inside the dump directory: HPI reads it as a dump.
- Importing `orger`/`my`/`ghexport` at module top in orgface: breaks `--list`
  on machines without them.
- Testing HPI-using code twice in one process: config is global; use a
  subprocess.
- A query returning zero results is not proof the thing does not exist;
  verify the query on a known-positive record.
- `date` vs `datetime` into orger's `dt_heading`: only `datetime` works.
- Letting a service's field names leak into the model's public names; map
  them once, in the parser.
