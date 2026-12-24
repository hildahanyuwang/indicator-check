"""Refresh, load, list and revert snapshots.

    python -m pipeline.refresh                 fetch WDI into a new snapshot and load it
    python -m pipeline.refresh --fixture       build the labelled synthetic snapshot
    python -m pipeline.refresh --load ID       rebuild the database from a snapshot on disk
    python -m pipeline.refresh --list          show snapshots and which one is current
    python -m pipeline.refresh --revert ID     point CURRENT at an earlier snapshot

A refresh writes everything into staging and promotes only after normalization
has run clean. A network failure, a truncated page, an API error object or a
blocking quality issue all end the run before the promote, which leaves the
previous snapshot in place and still current.
"""
from __future__ import annotations

import argparse
import sys
from typing import Any

from . import db, normalize, snapshot as snap, wdi_api
from .units import RATE, POP

CODES = (RATE, POP)


def refresh_real(period: tuple[int, int] = wdi_api.DEFAULT_PERIOD) -> str:
    retrieved = snap.utc_now_iso()
    snapshot_id = snap.new_snapshot_id(snap.MODE_REAL, retrieved)
    staging = snap.reset_staging()

    fetched: list[wdi_api.Fetched] = []
    files: list[snap.FileRecord] = []
    print(f"[refresh] snapshot {snapshot_id}")
    for code in CODES:
        meta = wdi_api.fetch_indicator_metadata(code)
        obs = wdi_api.fetch_observations(code, period=period)
        for item, name in ((meta, f"indicator_{code}"), (obs, f"observations_{code}")):
            payload = item.raw_pages if len(item.raw_pages) > 1 else item.raw_pages[0]
            sha = snap.write_payload(staging, name, payload)
            files.append(
                snap.FileRecord(
                    name=f"{name}.json", urls=item.urls, kind=item.kind,
                    key=item.key, rows=len(item.rows), sha256=sha,
                )
            )
            print(f"  {name}: {len(item.rows)} rows, {len(item.urls)} page(s)")
        fetched.extend([meta, obs])

    stamps = {f.upstream_lastupdated for f in fetched if f.upstream_lastupdated}
    if len(stamps) > 1:
        raise wdi_api.FetchError(
            f"refusing to mix upstream releases in one snapshot: {sorted(stamps)}"
        )

    manifest = snap.Manifest(
        snapshot_id=snapshot_id,
        mode=snap.MODE_REAL,
        source_id=wdi_api.SOURCE_ID,
        retrieved_utc=retrieved,
        upstream_lastupdated=(sorted(stamps)[0] if stamps else None),
        pipeline_version=snap.PIPELINE_VERSION,
        metadata_version=snap.METADATA_VERSION,
        ruleset_version=snap.RULESET_VERSION,
        period=list(period),
        files=files,
        notes=[
            "snapshot_id identifies this fetch, not an atomic upstream release.",
            "Units are supplied by a reviewed map; see indicator.unit_origin.",
        ],
    )
    snap.write_payload(staging, "manifest", manifest.to_json())

    # Prove the fetch normalizes before anything is promoted.
    blocking = _dry_run(staging, manifest)
    if blocking:
        raise wdi_api.FetchError(
            "refusing to promote; blocking quality issues:\n  "
            + "\n  ".join(f"{i['kind']}: {i['detail']}" for i in blocking)
        )

    target = snap.promote(staging, snapshot_id)
    print(f"[refresh] promoted {target}")
    load_snapshot(snapshot_id)
    return snapshot_id


def _dry_run(directory, manifest: snap.Manifest) -> list[dict[str, Any]]:
    import json

    issues: list[dict[str, Any]] = []
    for code in CODES:
        meta_payload = json.loads((directory / f"indicator_{code}.json").read_text(encoding="utf-8"))
        obs_payload = json.loads((directory / f"observations_{code}.json").read_text(encoding="utf-8"))
        _, meta_rows = _flatten(meta_payload)
        _, obs_rows = _flatten(obs_payload)
        _, meta_issues = normalize.normalize_indicator(manifest.snapshot_id, code, meta_rows)
        _, obs_issues = normalize.normalize_observations(
            manifest.snapshot_id, code, obs_rows,
            wdi_api.ALLOWED_COUNTRIES, tuple(manifest.period),
        )
        issues.extend(meta_issues + obs_issues)
    return [i for i in issues if i["severity"] == "block"]


def _flatten(payload: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Accept either one envelope or a list of page envelopes."""
    if payload and isinstance(payload, list) and isinstance(payload[0], list):
        header: dict[str, Any] = {}
        rows: list[dict[str, Any]] = []
        for page in payload:
            h, r = wdi_api.parse_envelope(page, "<snapshot>")
            header = header or h
            rows.extend(r)
        return header, rows
    return wdi_api.parse_envelope(payload, "<snapshot>")


def load_snapshot(snapshot_id: str | None = None, db_path=None) -> str:
    """Rebuild the database tables for one snapshot. Safe to run repeatedly."""
    manifest = snap.load_manifest(snapshot_id)
    if manifest is None:
        raise FileNotFoundError("no snapshot to load; run a refresh first")
    snapshot_id = manifest["snapshot_id"]
    period = tuple(manifest["period"])

    conn = db.connect(db_path or db.DB_PATH)
    try:
        db.init(conn)
        db.clear_snapshot(conn, snapshot_id)
        db.insert_snapshot(conn, {
            "snapshot_id": snapshot_id,
            "mode": manifest["mode"],
            "source_id": manifest["source_id"],
            "retrieved_utc": manifest["retrieved_utc"],
            "upstream_lastupdated": manifest["upstream_lastupdated"],
            "pipeline_version": manifest["pipeline_version"],
            "metadata_version": manifest["metadata_version"],
            "ruleset_version": manifest["ruleset_version"],
            "period_start": period[0],
            "period_end": period[1],
        })
        all_issues: list[dict[str, Any]] = []
        for code in CODES:
            _, meta_rows = _flatten(snap.load_payload(snapshot_id, f"indicator_{code}"))
            _, obs_rows = _flatten(snap.load_payload(snapshot_id, f"observations_{code}"))
            indicator, meta_issues = normalize.normalize_indicator(snapshot_id, code, meta_rows)
            observations, obs_issues = normalize.normalize_observations(
                snapshot_id, code, obs_rows, wdi_api.ALLOWED_COUNTRIES, period
            )
            db.insert_indicator(conn, indicator)
            db.insert_observations(conn, observations)
            all_issues.extend(meta_issues + obs_issues)
        db.insert_quality_issues(conn, all_issues)
        conn.commit()
    finally:
        conn.close()

    counts = {i["severity"]: 0 for i in all_issues}
    for i in all_issues:
        counts[i["severity"]] += 1
    print(f"[load] {snapshot_id} loaded; quality issues {counts or 'none'}")
    return snapshot_id


def build_fixture(period: tuple[int, int] = (2016, 2021)) -> str:
    """A clearly labelled synthetic snapshot with deliberately misaligned coverage.

    The real series happen to cover the same years for both countries, so the
    misalignment cases, the flagged row and the zero-is-not-missing case cannot
    be demonstrated from real data. They are demonstrated here instead, in a
    snapshot the export guard refuses to quote.
    """
    retrieved = snap.utc_now_iso()
    snapshot_id = snap.new_snapshot_id(snap.MODE_FIXTURE, retrieved)
    staging = snap.reset_staging()

    specs = {
        RATE: {
            "name": "Mortality caused by road traffic injury (per 100,000 population)",
            "note": "SYNTHETIC TEST DATA. Not a World Bank observation.",
            "values": {
                "IND": [(2016, 15.3, "", ""), (2017, 15.2, "", ""), (2018, 15.5, "", ""),
                        (2019, 15.6, "", ""), (2020, 14.8, "", ""), (2021, 14.4, "", "")],
                "THA": [(2016, 32.5, "", ""), (2017, 35.1, "", ""), (2018, 0.0, "", ""),
                        (2019, 32.2, "E", "Estimated by the provider."),
                        (2020, None, "", ""),
                        (2021, 31.0, "", "SYNTHETIC footnote: definition differs in this year.")],
            },
        },
        POP: {
            "name": "Population, total",
            "note": "SYNTHETIC TEST DATA. Not a World Bank observation.",
            "values": {
                "IND": [(y, 1.4e9, "", "") for y in range(2016, 2022)],
                "THA": [(y, 7.0e7, "", "") for y in range(2016, 2022)],
            },
        },
    }

    files: list[snap.FileRecord] = []
    for code, spec in specs.items():
        meta_payload = [
            {"page": 1, "pages": 1, "per_page": "50", "total": 1},
            [{"id": code, "name": spec["name"], "unit": "", "source": {"id": "2", "value": "World Development Indicators"},
              "sourceNote": spec["note"], "sourceOrganization": "SYNTHETIC FIXTURE, not a real provider.",
              "topics": [{"id": "8", "value": "Health "}]}],
        ]
        rows = []
        for iso3, series in spec["values"].items():
            for year, value, status, footnote in series:
                rows.append({
                    "indicator": {"id": code, "value": spec["name"]},
                    "country": {"id": iso3[:2], "value": "India" if iso3 == "IND" else "Thailand"},
                    "countryiso3code": iso3, "date": str(year), "value": value,
                    "unit": "", "obs_status": status, "decimal": 1, "footnote": footnote,
                })
        obs_payload = [
            {"page": 1, "pages": 1, "per_page": 500, "total": len(rows),
             "sourceid": "2", "lastupdated": "SYNTHETIC"},
            rows,
        ]
        for payload, name, kind, count in (
            (meta_payload, f"indicator_{code}", "indicator", 1),
            (obs_payload, f"observations_{code}", "observations", len(rows)),
        ):
            sha = snap.write_payload(staging, name, payload)
            files.append(snap.FileRecord(name=f"{name}.json", urls=[], kind=kind, key=code,
                                         rows=count, sha256=sha))

    manifest = snap.Manifest(
        snapshot_id=snapshot_id, mode=snap.MODE_FIXTURE, source_id="2",
        retrieved_utc=retrieved, upstream_lastupdated="SYNTHETIC",
        pipeline_version=snap.PIPELINE_VERSION, metadata_version="synthetic",
        ruleset_version=snap.RULESET_VERSION, period=list(period), files=files,
        notes=["SYNTHETIC TEST DATA. Invented values. Not World Bank observations.",
               "Exists to exercise misaligned coverage, flagged rows and zero-versus-missing."],
    )
    snap.write_payload(staging, "manifest", manifest.to_json())
    snap.promote(staging, snapshot_id)
    load_snapshot(snapshot_id)
    print(f"[fixture] built {snapshot_id}")
    return snapshot_id


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Refresh or manage WDI snapshots.")
    parser.add_argument("--fixture", action="store_true", help="build the synthetic snapshot")
    parser.add_argument("--load", metavar="ID", help="rebuild the database from a snapshot")
    parser.add_argument("--list", action="store_true", help="list snapshots")
    parser.add_argument("--revert", metavar="ID", help="make an earlier snapshot current")
    parser.add_argument("--from-year", type=int, default=wdi_api.DEFAULT_PERIOD[0])
    parser.add_argument("--to-year", type=int, default=wdi_api.DEFAULT_PERIOD[1])
    args = parser.parse_args(argv)

    if args.list:
        current = snap.current_snapshot_id()
        for name in snap.list_snapshots():
            manifest = snap.load_manifest(name) or {}
            marker = "*" if name == current else " "
            print(f"{marker} {name}  mode={manifest.get('mode')} "
                  f"retrieved={manifest.get('retrieved_utc')} "
                  f"upstream={manifest.get('upstream_lastupdated')}")
        if not snap.list_snapshots():
            print("no snapshots yet; run: python -m pipeline.refresh")
        return 0
    if args.revert:
        print(f"[revert] CURRENT -> {snap.revert_to(args.revert)}")
        load_snapshot(args.revert)
        return 0
    if args.load:
        load_snapshot(args.load)
        return 0
    if args.fixture:
        build_fixture()
        return 0

    try:
        refresh_real((args.from_year, args.to_year))
    except wdi_api.FetchError as exc:
        current = snap.current_snapshot_id()
        print(f"[refresh] FAILED: {exc}", file=sys.stderr)
        print(f"[refresh] previous snapshot left in place: {current or 'none'}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
