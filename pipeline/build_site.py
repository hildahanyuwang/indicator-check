"""Pre-render the series and method pages from the loaded snapshot.

    python -m pipeline.build_site

These pages carry their content in the HTML, so they are readable with
JavaScript disabled and describe only what the snapshot actually contains. The
definition, provider, unit basis and coverage are written out of the database
rather than typed by hand, which keeps them from drifting away from the data.

No canonical URL and no Dataset JSON-LD is emitted. Those describe published
content at a known address, and this prototype is not published anywhere.
"""
from __future__ import annotations

import html
import json
from pathlib import Path

from . import db, service, snapshot as snap

WEB = Path(__file__).resolve().parent.parent / "web"

SHELL = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<meta name="description" content="{description}">
<link rel="stylesheet" href="/styles.css">
</head>
<body>
<header class="masthead">
  <h1><a href="/">Indicator Check</a></h1>
  <p class="standfirst">{standfirst}</p>
  <p class="provenance">{provenance}</p>
</header>
<main class="prose">
{body}
</main>
<footer class="colophon">
  <p>Independent prototype. Not affiliated with, endorsed by, or connected to the
     World Bank Group. Data retrieved from the public World Bank Indicators API
     (World Development Indicators, source 2). Check each series' own terms before
     redistributing it.</p>
  <p><a href="/">Run a check</a> · <a href="/method.html">How this check works</a></p>
</footer>
</body>
</html>
"""


def e(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def build_series_page(conn, snapshot_id: str, indicator: dict) -> str:
    code = indicator["code"]
    rows = db.policy_rows(conn, snapshot_id, code, service.SUPPORTED_COUNTRIES)
    eligible = db.eligible_years(conn, snapshot_id, code, service.SUPPORTED_COUNTRIES)
    snap_info = service.snapshot_info(conn, snapshot_id)
    topics = ", ".join(json.loads(indicator["topics"] or "[]")) or "not reported"

    by_country: dict[str, list[dict]] = {}
    for row in rows:
        by_country.setdefault(row["country_name"], []).append(row)

    tables = []
    for country, series in sorted(by_country.items()):
        body_rows = []
        for row in sorted(series, key=lambda r: -r["year"]):
            if row["value"] is None:
                shown, note = "no observation", "Missing. This is not a zero."
            else:
                shown = f"{row['value']:,.10g}"
                note = ""
            if row["obs_status"]:
                note = f"Provider status flag {e(row['obs_status'])}; excluded from comparison."
            if row["footnote"]:
                note = (note + " " + e(row["footnote"])).strip()
            body_rows.append(
                f"<tr><th scope='row'>{row['year']}</th>"
                f"<td class='num'>{e(shown)}</td><td>{note}</td></tr>"
            )
        tables.append(
            f"<h3>{e(country)}</h3>\n<table><caption>Every year in the snapshot period.</caption>"
            f"<thead><tr><th scope='col'>Year</th><th scope='col'>Value</th>"
            f"<th scope='col'>Note</th></tr></thead><tbody>\n"
            + "\n".join(body_rows)
            + "\n</tbody></table>"
        )

    body = f"""
<h2>{e(indicator['name'])}</h2>
<p><code>{e(code)}</code> · World Development Indicators, source 2</p>

<h2>What it measures</h2>
<p>{e(indicator['source_note']) or 'The API reported no definition for this series.'}</p>

<h2>Unit</h2>
<dl>
  <dt>Unit used here</dt><dd>{e(indicator['unit_label'])} (<code>{e(indicator['unit_resolved'])}</code>)</dd>
  <dt>Where that came from</dt><dd>{e(indicator['unit_origin'])}</dd>
  <dt>On what basis</dt><dd>{e(indicator['unit_basis'])}</dd>
</dl>
<p>The API's own <code>unit</code> field is empty for this series. The unit above was
   attached by review and is recorded separately from the observations, so a reader
   can disagree with it without disturbing the data.</p>

<h2>Provenance</h2>
<dl>
  <dt>Original provider</dt><dd>{e(indicator['source_organization']) or 'not reported'}</dd>
  <dt>Topics</dt><dd>{e(topics)}</dd>
  <dt>Definition ID</dt><dd><code>{e(indicator['definition_id'])}</code></dd>
  <dt>Snapshot</dt><dd>{e(snapshot_id)} ({e(snap_info['mode'])}), retrieved {e(snap_info['retrieved_utc'])}</dd>
  <dt>Upstream last updated</dt><dd>{e(snap_info['upstream_lastupdated']) or 'not reported'}</dd>
  <dt>Series page at the source</dt>
  <dd><a href="{e(indicator['landing_url'])}" rel="noreferrer">{e(indicator['landing_url'])}</a></dd>
</dl>

<h2>Years usable for a comparison</h2>
<p>A year counts only when both economies reported a value and neither observation
   carries a provider status flag: {e(', '.join(str(y) for y in eligible)) or 'none'}.</p>

<h2>Observations in this snapshot</h2>
{"".join(tables)}

<h2>What this page does not establish</h2>
<p>Comparability between countries is not established by the absence of a footnote.
   Registration and estimation practice differ, and a series-level definition does not
   guarantee that two national figures were produced the same way. Nothing here supports
   a causal statement or identifies a location inside a country.</p>
"""
    return SHELL.format(
        title=f"{indicator['name']} — Indicator Check",
        description=f"Definition, unit basis, provenance and coverage for {code} in this snapshot.",
        standfirst=e(indicator["name"]),
        provenance=f"Snapshot {e(snapshot_id)} · retrieved {e(snap_info['retrieved_utc'])}",
        body=body,
    )


def build_method_page(conn, snapshot_id: str) -> str:
    snap_info = service.snapshot_info(conn, snapshot_id)
    issues = db.quality_issues(conn, snapshot_id)
    issue_rows = "\n".join(
        f"<tr><td>{e(i['kind'])}</td><td>{e(i['severity'])}</td><td>{e(i['code'] or '—')}</td>"
        f"<td>{e(i['detail'])}</td></tr>"
        for i in issues
    ) or "<tr><td colspan='4'>No issues recorded for this snapshot.</td></tr>"

    body = f"""
<h2>What this checks</h2>
<p>An analyst has found a series and is about to put a number in a briefing. This tool
   sits between those two moments. It does not search the world's data, rank countries
   or write the briefing. It answers one question: does the series that was found
   support the sentence that is about to be written?</p>

<h2>The four answers</h2>
<dl>
  <dt>READY</dt>
  <dd>Basic checks passed for a descriptive comparison inside one series and one
      release. This is not a test of statistical significance and not a finding of
      full international comparability.</dd>
  <dt>REVIEW</dt>
  <dd>The comparison holds, but the provider attached a caveat, or footnote coverage
      could not be established. The sentence is withheld until it has been read.</dd>
  <dt>CLARIFY</dt>
  <dd>The request is underdetermined. Most often the question asks for a count and the
      series reports a rate. No number is shown before the user chooses.</dd>
  <dt>BLOCK</dt>
  <dd>The data cannot answer the question. The reason is named, with a next step.</dd>
</dl>

<h2>Rules that decide the year</h2>
<p>A year is usable only when both economies reported a value and neither observation
   carries a provider status flag. A missing observation is never read as a zero, and a
   zero is never read as missing. Asking for a specific year that is not usable returns
   a request for consent to a different year; it never silently moves to a neighbouring
   one. "Latest" means the latest year usable in this snapshot, not the latest year in
   the world.</p>

<h2>Where units come from</h2>
<p>The API returns an empty unit field for both series loaded here. Units are therefore
   supplied by a reviewed map tied to each indicator's published name and definition,
   and the origin of that decision is recorded on every row and in every export. A unit
   that upstream later reports in conflict with the map stops the build rather than
   overwriting it.</p>

<h2>What is refused</h2>
<ul>
  <li>A national figure is never substituted for a state, city or road. Naming
      Maharashtra does not resolve to India.</li>
  <li>A rate is never multiplied by population and presented as a reported count. The
      result would be a number no provider published.</li>
  <li>Annual observational estimates are never used to attribute a change to a cause.</li>
  <li>Synthetic test data can be explored but cannot produce a quotable sentence.</li>
</ul>

<h2>Is there a model in this?</h2>
<p>No. Resolving a typed question into a request is keyword matching over a bounded
   catalogue of two series and two countries. When it cannot resolve a question it says
   so and offers manual controls. Nothing on this site is generated text: every number,
   unit and caveat is read from a stored observation that carries a resolvable evidence
   ID.</p>

<h2>This snapshot</h2>
<dl>
  <dt>Snapshot</dt><dd>{e(snapshot_id)} ({e(snap_info['mode'])})</dd>
  <dt>Retrieved</dt><dd>{e(snap_info['retrieved_utc'])}</dd>
  <dt>Upstream last updated</dt><dd>{e(snap_info['upstream_lastupdated']) or 'not reported'}</dd>
  <dt>Period</dt><dd>{snap_info['period_start']}–{snap_info['period_end']}</dd>
  <dt>Pipeline</dt><dd>{e(snap_info['pipeline_version'])}</dd>
  <dt>Rule set</dt><dd>{e(snap_info['ruleset_version'])}</dd>
</dl>
<p>The snapshot ID identifies this fetch. It is not a claim that the upstream release
   was atomic.</p>

<h2>Quality log for this snapshot</h2>
<table>
  <caption>Everything normalization recorded, including items that changed nothing.</caption>
  <thead><tr><th scope="col">Kind</th><th scope="col">Severity</th>
             <th scope="col">Series</th><th scope="col">Detail</th></tr></thead>
  <tbody>{issue_rows}</tbody>
</table>
"""
    return SHELL.format(
        title="How this check works — Indicator Check",
        description="The statuses, the year rule, where units come from, and what this prototype refuses to answer.",
        standfirst="How this check works, and what it will not do.",
        provenance=f"Snapshot {e(snapshot_id)} · retrieved {e(snap_info['retrieved_utc'])}",
        body=body,
    )


def main() -> int:
    snapshot_id = snap.current_snapshot_id()
    if not snapshot_id:
        print("No snapshot loaded. Run: python -m pipeline.refresh")
        return 1
    conn = db.connect()
    try:
        (WEB / "series").mkdir(parents=True, exist_ok=True)
        for indicator in service.catalogue(conn, snapshot_id):
            path = WEB / "series" / f"{indicator['code']}.html"
            path.write_text(build_series_page(conn, snapshot_id, indicator), encoding="utf-8")
            print(f"[site] {path.relative_to(WEB.parent)}")
        method = WEB / "method.html"
        method.write_text(build_method_page(conn, snapshot_id), encoding="utf-8")
        print(f"[site] {method.relative_to(WEB.parent)}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
