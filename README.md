# Indicator Check

An analyst has ten minutes before a briefing. They ask which country had more
road traffic deaths, India or Thailand. A search returns a relevant-looking
series. It measures deaths per 100,000 people, and a chart of those rates
answers a different question from the one that was asked — convincingly enough
to be copied.

This prototype sits between finding a series and quoting it. It answers one
question: **does this series support the sentence you are about to write?**

It is deliberately not a chatbot, an admin console or a copy of a data portal.

> Independent prototype. Not affiliated with, endorsed by, or connected to the
> World Bank Group. It uses the public World Bank Indicators API (World
> Development Indicators, source 2) and makes no claim that any existing portal
> behaves as described above. Not deployed anywhere.

## What happens in two minutes

1. The default question asks for a count. The loaded series reports a rate, so
   the check stops at **CLARIFY** and shows no number and no ranking.
2. Two choices: *compare rates instead*, or *keep my question*. Keeping it
   produces no figure, only the evidence that would be needed. The rate is
   never multiplied by population and presented as a reported count.
3. On the corrected question the check reaches **READY** and shows both values,
   their unit, the year, the provider and a coverage grid of every year
   searched, with missing, zero and provider-flagged years kept distinct.
4. Any number traces back to its observation, series definition, unit basis,
   footnote state, source URL, retrieval time and the transformations applied.
5. Copy a citation sentence, or download an evidence record. Out-of-scope
   questions — a road inside Maharashtra, or whether speed limits reduced
   deaths — are refused with the reason stated.

On the real snapshot both economies happen to cover the same years, so the
misaligned-coverage, flagged-row and zero-is-not-missing cases are demonstrated
on a clearly labelled synthetic snapshot that cannot produce a quotable
sentence.

## Screenshots

The question asks for a count. The series reports a rate. Nothing is shown
until that is settled.

![The check stops at CLARIFY and explains that the series measures deaths per
100,000 people while the question asks for a count, offering to compare rates
instead or keep the original question.](docs/screenshots/01-measure-mismatch.png)

Keeping the original question produces no figure, only what answering it would
take.

![Keeping the question as asked lists the evidence that would be needed and
states that multiplying the rate by population is not
offered.](docs/screenshots/02-keep-my-question.png)

Corrected, the comparison resolves, with every year the snapshot searched shown
underneath it.

![Both values for 2019 with their unit and provider, above a coverage grid
marking reported, missing and provider-flagged
years.](docs/screenshots/03-ready-comparison.png)

Any number opens its own provenance.

![The trace panel showing the evidence ID, observation, definition, unit basis,
provider, footnote state, snapshot and the transformations applied to the
number.](docs/screenshots/04-evidence-trace.png)

A question this data cannot answer is refused, with the reason.

![A question about which roads in Maharashtra need a lower speed limit is
blocked, explaining that a national annual figure contains no location
detail.](docs/screenshots/05-refusal.png)

At 390px the decision and its correction control stay near the top.

![The same check on a phone viewport.](docs/screenshots/06-phone.png)

Regenerate these with `python tools/make_screenshots.py`.

## Run it from a clean directory

Python 3.11+ only. **The core has no third-party dependencies.** Built and
tested on Python 3.13.2, Windows 10, 8 GB RAM.

```bash
python -m pipeline.refresh        # fetch WDI into an immutable snapshot and load it
python -m pipeline.refresh --fixture   # optional: the labelled synthetic snapshot
python -m pipeline.build_site     # pre-render the series and method pages
python -m pipeline.serve          # http://127.0.0.1:8765
python -m unittest discover -s tests -t .
```

`refresh` makes four requests to `api.worldbank.org` and writes about 100 KB.
Everything after that works offline against the stored snapshot.

Optional extras, each with its own file and neither needed for the above:

```bash
python -m pip install -r requirements-mcp.txt   # stdio MCP server
python -m mcp_server.server                     # speaks JSON-RPC on stdin/stdout
python -m mcp_server.demo_client --compare-web  # drive it by hand and diff it against the UI

python -m pip install -r requirements-dev.txt   # browser acceptance pass
python -m playwright install chromium
python tools/make_screenshots.py                # regenerate the images above
```

`demo_client` spawns the server as a subprocess, calls all three tools through
the MCP client SDK, and with `--compare-web` posts the identical request to the
running interface and reports field by field whether the two agree. It is the
readable version of the round-trip test.

### Refresh, and reverting a bad one

```bash
python -m pipeline.refresh --list          # snapshots, with * on the current one
python -m pipeline.refresh --revert <ID>   # make an earlier snapshot current
python -m pipeline.refresh --load <ID>     # rebuild the database from a snapshot
```

A refresh writes into `snapshots/_staging` and promotes only after the fetch has
parsed, paginated completely, matched its own row count, and normalized without
a blocking quality issue. A network failure, an API error object delivered with
HTTP 200, a truncated page or a mixed upstream release all end the run before
the promote, so the previous snapshot stays in place and stays current. Four
tests in `tests/test_integration.py::SnapshotSurvivesAFailedRefresh` assert
exactly this. Nothing is ever deleted by a revert.

Retrieved data is not committed. Each series carries its own provider and reuse
conditions, so the repository ships the refresh command and generated fixtures
instead of the data.

## Architecture

```
  api.worldbank.org/v2  (WDI, source 2)
            │  bounded timeouts · retries on transient failures only
            │  domain + indicator + country allowlist · full pagination
            ▼
  pipeline/wdi_api.py ──── envelope and row-count validation
            ▼
  snapshots/<id>/*.json + manifest.json     immutable; sha256 per file,
            │                                retrieval UTC, upstream lastupdated,
            │                                row counts, pipeline + ruleset version
            ▼
  pipeline/normalize.py ── schema checks, reviewed unit map, quality log
            ▼
  SQLite: snapshot · indicator · observation · quality_issue
            ▼
  pipeline/policy.py  ←── THE decision function (one copy)
            ▼
  pipeline/service.py ←── arranges the decision, evidence and export
            │
     ┌──────┼───────────────────┐
     ▼      ▼                   ▼
  web/   mcp_server/        evidence JSON
 (browser) (stdio tools)     (download)
```

`policy.decide` is the only place a status is decided. The browser holds no copy
of the rules: it posts a question or a request to the local service and renders
the reply. `tests/test_mcp_roundtrip.py::test_same_request_gives_the_ui_the_same_decision_and_evidence_ids`
asserts the web path and the MCP path return the same status, year, values,
evidence IDs, citation and ruleset version for one request.

### Trust boundary

Everything above `normalize.py` is untrusted: indicator names, definitions,
`sourceOrganization`, footnotes and any text a user types. It is stored and
displayed as data and never interpreted as an instruction. There is no
instruction-following step anywhere in the process — every response is assembled
by Python from database rows, which is why
`test_metadata_text_is_returned_as_data_not_followed` can assert that an
injected number never reaches a result.

Both the HTTP API and the MCP server validate arguments against one whitelist
(`pipeline/serve.py::clean_request`) before anything reaches the database. Neither
exposes a shell, a filesystem path, an arbitrary URL or SQL. The database is
opened read-only for serving. The server binds `127.0.0.1`. Questions are not
logged or persisted.

**No model is used anywhere.** Resolving an English question into a request is
keyword matching over a catalogue of two series and two countries; when it fails
it says so and offers manual controls. Nothing here is generative AI, and the
keyword matcher is not described as one in the interface.

### Where units come from

The API returns an empty `unit` field for both series, which is the gap this
product exists to close. Units come from a reviewed map in `pipeline/units.py`,
tied to each indicator's published name and definition, with the origin recorded
on every row, in the interface and in every export. If upstream later reports a
unit that conflicts with the map, the build stops instead of overwriting it.
`definition_id` is a digest of the published name and definition, so a changed
definition is detected rather than silently compared across.

## Requirements and the tests that cover them

| Requirement | Observable result | Test |
|---|---|---|
| Find the right series | "road deaths" retrieves the road mortality series; the original request is kept | `test_intent.Search`, `test_mcp_roundtrip.test_search_finds_the_road_series` |
| Prevent the measure swap | Count, rate and unstated are handled differently; no number appears before the user chooses | `test_intent.MeasureReading`, `test_integration.MeasureCorrection`, `test_browser_walkthrough.test_correction_flow_desktop`, `test_keep_my_question_shows_no_number` |
| No year substitution | Latest common year is the intersection of eligible years; a named year without data needs consent; zero is a value | `test_integration.SqlAgreesWithPolicy`, `test_integration.YearConsent`, `test_browser_walkthrough.test_named_year_without_data_asks_for_consent`, `test_a_year_with_missing_data_can_be_selected_from_the_grid` |
| Policy agrees with SQL | The eligible-year rule stated twice, independently, and compared | `test_integration.SqlAgreesWithPolicy.test_latest_common_year_matches_the_decision` |
| Metadata is inspectable | Source, definition, unit basis, footnote, year and retrieval time survive into the export | `test_integration.EvidenceExport`, `test_browser_walkthrough.test_copy_and_download_produce_the_real_artifacts` |
| Block over-reach | Maharashtra is not India; a rate locates no road and proves no cause | `test_intent.Geography`, `test_intent.Operation`, `test_mcp_roundtrip.test_out_of_scope_requests_are_refused_not_answered`, `test_browser_walkthrough.test_refusals_are_explained` |
| Recoverable | A failed refresh does not damage the last good data; stale and synthetic modes are labelled | `test_integration.SnapshotSurvivesAFailedRefresh`, `test_integration.FixtureGuard`, `test_browser_walkthrough.test_fixture_mode_is_labelled_and_cannot_be_quoted`, `test_service_failure_shows_an_error_not_a_stale_number` |
| One rule set, many callers | The interface, the export and MCP return the same evidence IDs; re-asking clears the old approval | `test_mcp_roundtrip.test_same_request_gives_the_ui_the_same_decision_and_evidence_ids`, `test_browser_walkthrough.test_changing_the_question_clears_the_old_result` |
| Handover | A clean directory starts from these commands; the method page matches the code | `test_browser_walkthrough.test_prerendered_pages_work_without_javascript` |

### Test counts

| Suite | Tests | Needs |
|---|---|---|
| `test_policy_baseline.py` | 18 | nothing — **carried over from the project seed, bodies unchanged** |
| `test_intent.py` | 19 | nothing |
| `test_fetch_and_normalize.py` | 31 | nothing |
| `test_integration.py` | 27 | nothing |
| `test_mcp_roundtrip.py` | 8 | `requirements-mcp.txt` |
| `test_browser_walkthrough.py` | 13 | `requirements-dev.txt` + Chromium + a loaded snapshot |
| **Total** | **116** | |

The 18 baseline cases are the contract that had to keep working; 98 were written
for this repository. The suites skip rather than fail when an optional
dependency is absent.

## What is not here

- **No LangGraph.** The flow is deterministic and already a single function.
  A graph of deterministic nodes would be a workflow, not retrieval-augmented
  generation, and naming it otherwise would misdescribe it. The one place a
  model could legitimately sit is intent extraction; it would need an approved
  local provider, numeric claims bound to verified fields, and the untrusted
  metadata boundary above. Not enabled, no interface pretending otherwise.
- **No PySpark parity job.** No JRE is installed on this machine and the dataset
  is 104 observations. A distributed engine is not justified at this size and a
  cluster was not installed to produce a benchmark. The SQL path is cross-checked
  against the Python policy instead, which is the check that actually protects
  the result.
- **Not deployed.** No hosting, no domain, no secrets, no observability, no
  availability design. Everything described above runs locally.
- **Two countries, two series, one release.** The scope is bounded on purpose;
  the allowlist enforces it.
- **No canonical URL or Dataset JSON-LD**, because nothing is published at a
  known address. No claim is made about search placement.

## Scope of a READY result

READY means basic checks passed for a descriptive comparison inside one series
and one release: both economies reported the same year, in the same unit, from
one definition, with no provider status flag. It does not establish statistical
significance, and it does not establish full international comparability —
registration and estimation practice differ between countries, and the absence
of a footnote is never treated as proof that two methodologies match.

## Licence and credit

Code in this repository is available under the MIT licence (`LICENSE`).
Retrieved data is not covered by it. Data comes from the World Bank Indicators
API; the original provider of each series is credited in
`indicator.source_organization` and in every evidence export. Check each series'
own terms before redistributing it. See the
[dataset terms of use](https://www.worldbank.org/en/about/legal/terms-of-use-for-datasets).
