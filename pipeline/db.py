"""SQLite schema and the queries the policy is checked against.

Small, explicit keys, parameterized SQL everywhere. Rebuilds are idempotent:
loading the same snapshot twice yields the same tables, so a refresh that is
retried does not accumulate rows.

The ``latest_common_year`` query exists so the eligibility rule can be stated
once in SQL and once in Python and compared. If the two ever disagree, the
tests fail rather than the briefing.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Iterable

REPO_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = REPO_ROOT / "build" / "indicator_check.sqlite"

SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshot (
    snapshot_id          TEXT PRIMARY KEY,
    mode                 TEXT NOT NULL,
    source_id            TEXT NOT NULL,
    retrieved_utc        TEXT NOT NULL,
    upstream_lastupdated TEXT,
    pipeline_version     TEXT NOT NULL,
    metadata_version     TEXT NOT NULL,
    ruleset_version      TEXT NOT NULL,
    period_start         INTEGER NOT NULL,
    period_end           INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS indicator (
    snapshot_id         TEXT NOT NULL,
    code                TEXT NOT NULL,
    name                TEXT NOT NULL,
    source_note         TEXT,
    source_organization TEXT,
    topics              TEXT,
    unit_reported       TEXT,
    unit_resolved       TEXT NOT NULL,
    unit_label          TEXT NOT NULL,
    unit_origin         TEXT NOT NULL,
    unit_basis          TEXT NOT NULL,
    definition_id       TEXT NOT NULL,
    landing_url         TEXT NOT NULL,
    PRIMARY KEY (snapshot_id, code)
);

CREATE TABLE IF NOT EXISTS observation (
    snapshot_id   TEXT NOT NULL,
    code          TEXT NOT NULL,
    country_iso3  TEXT NOT NULL,
    country_name  TEXT NOT NULL,
    year          INTEGER NOT NULL,
    value         REAL,
    unit_reported TEXT,
    obs_status    TEXT,
    footnote      TEXT,
    footnote_state TEXT NOT NULL,
    decimals      INTEGER,
    ref           TEXT NOT NULL,
    source_url    TEXT NOT NULL,
    PRIMARY KEY (snapshot_id, code, country_iso3, year)
);

CREATE TABLE IF NOT EXISTS quality_issue (
    snapshot_id  TEXT NOT NULL,
    code         TEXT,
    country_iso3 TEXT,
    year         INTEGER,
    kind         TEXT NOT NULL,
    severity     TEXT NOT NULL,
    detail       TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS observation_lookup
    ON observation (snapshot_id, code, country_iso3, year);
CREATE INDEX IF NOT EXISTS observation_ref
    ON observation (ref);
"""


def connect(path: Path | str = DB_PATH) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def clear_snapshot(conn: sqlite3.Connection, snapshot_id: str) -> None:
    """Make a reload of one snapshot idempotent without touching the others."""
    for table in ("observation", "indicator", "quality_issue", "snapshot"):
        conn.execute(f"DELETE FROM {table} WHERE snapshot_id = ?", (snapshot_id,))


def insert_snapshot(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
    conn.execute(
        """INSERT OR REPLACE INTO snapshot
           (snapshot_id, mode, source_id, retrieved_utc, upstream_lastupdated,
            pipeline_version, metadata_version, ruleset_version, period_start, period_end)
           VALUES (:snapshot_id, :mode, :source_id, :retrieved_utc, :upstream_lastupdated,
                   :pipeline_version, :metadata_version, :ruleset_version, :period_start, :period_end)""",
        row,
    )


def insert_indicator(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
    conn.execute(
        """INSERT OR REPLACE INTO indicator
           (snapshot_id, code, name, source_note, source_organization, topics,
            unit_reported, unit_resolved, unit_label, unit_origin, unit_basis,
            definition_id, landing_url)
           VALUES (:snapshot_id, :code, :name, :source_note, :source_organization, :topics,
                   :unit_reported, :unit_resolved, :unit_label, :unit_origin, :unit_basis,
                   :definition_id, :landing_url)""",
        row,
    )


def insert_observations(conn: sqlite3.Connection, rows: Iterable[dict[str, Any]]) -> None:
    conn.executemany(
        """INSERT OR REPLACE INTO observation
           (snapshot_id, code, country_iso3, country_name, year, value, unit_reported,
            obs_status, footnote, footnote_state, decimals, ref, source_url)
           VALUES (:snapshot_id, :code, :country_iso3, :country_name, :year, :value, :unit_reported,
                   :obs_status, :footnote, :footnote_state, :decimals, :ref, :source_url)""",
        list(rows),
    )


def insert_quality_issues(conn: sqlite3.Connection, rows: Iterable[dict[str, Any]]) -> None:
    rows = list(rows)
    if not rows:
        return
    conn.executemany(
        """INSERT INTO quality_issue (snapshot_id, code, country_iso3, year, kind, severity, detail)
           VALUES (:snapshot_id, :code, :country_iso3, :year, :kind, :severity, :detail)""",
        rows,
    )


def policy_rows(
    conn: sqlite3.Connection, snapshot_id: str, code: str, countries: list[str]
) -> list[dict[str, Any]]:
    """Rows in the exact shape the decision function consumes."""
    placeholders = ",".join("?" for _ in countries)
    cursor = conn.execute(
        f"""SELECT o.country_iso3, o.country_name, o.year, o.value, o.obs_status,
                   o.footnote, o.footnote_state, o.ref, o.source_url, o.decimals,
                   i.unit_resolved, i.unit_label, i.definition_id, i.name AS indicator_name,
                   i.source_organization, i.source_note, i.landing_url,
                   s.source_id, s.snapshot_id, s.retrieved_utc, s.upstream_lastupdated, s.mode
              FROM observation o
              JOIN indicator i ON i.snapshot_id = o.snapshot_id AND i.code = o.code
              JOIN snapshot  s ON s.snapshot_id = o.snapshot_id
             WHERE o.snapshot_id = ? AND o.code = ? AND o.country_iso3 IN ({placeholders})
             ORDER BY o.country_iso3, o.year""",
        [snapshot_id, code, *countries],
    )
    out = []
    for r in cursor:
        out.append(
            {
                "country": r["country_iso3"],
                "country_name": r["country_name"],
                "year": r["year"],
                "value": r["value"],
                "unit": r["unit_resolved"],
                "unit_label": r["unit_label"],
                "code": code,
                "source": r["source_id"],
                "definition_id": r["definition_id"],
                "snapshot": r["snapshot_id"],
                "ref": r["ref"],
                "obs_status": r["obs_status"] or "",
                "footnote": r["footnote"] or "",
                "footnote_state": r["footnote_state"],
                "source_url": r["source_url"],
                "decimals": r["decimals"],
                "indicator_name": r["indicator_name"],
                "source_organization": r["source_organization"],
                "source_note": r["source_note"],
                "landing_url": r["landing_url"],
                "retrieved_utc": r["retrieved_utc"],
                "upstream_lastupdated": r["upstream_lastupdated"],
                "mode": r["mode"],
            }
        )
    return out


def latest_common_year(
    conn: sqlite3.Connection, snapshot_id: str, code: str, countries: list[str]
) -> int | None:
    """Independent SQL statement of the same eligibility rule the policy applies.

    Eligible means: a value is present (NULL is not zero) and the observation
    carries no status flag. A year counts only when every requested country has
    an eligible observation for it.
    """
    placeholders = ",".join("?" for _ in countries)
    cursor = conn.execute(
        f"""SELECT year
              FROM observation
             WHERE snapshot_id = ? AND code = ? AND country_iso3 IN ({placeholders})
               AND value IS NOT NULL
               AND COALESCE(TRIM(obs_status), '') = ''
             GROUP BY year
            HAVING COUNT(DISTINCT country_iso3) = ?
             ORDER BY year DESC
             LIMIT 1""",
        [snapshot_id, code, *countries, len(countries)],
    )
    row = cursor.fetchone()
    return int(row["year"]) if row else None


def eligible_years(
    conn: sqlite3.Connection, snapshot_id: str, code: str, countries: list[str]
) -> list[int]:
    placeholders = ",".join("?" for _ in countries)
    cursor = conn.execute(
        f"""SELECT year
              FROM observation
             WHERE snapshot_id = ? AND code = ? AND country_iso3 IN ({placeholders})
               AND value IS NOT NULL
               AND COALESCE(TRIM(obs_status), '') = ''
             GROUP BY year
            HAVING COUNT(DISTINCT country_iso3) = ?
             ORDER BY year""",
        [snapshot_id, code, *countries, len(countries)],
    )
    return [int(r["year"]) for r in cursor]


def resolve_ref(conn: sqlite3.Connection, ref: str) -> dict[str, Any] | None:
    cursor = conn.execute(
        """SELECT o.*, i.name AS indicator_name, i.source_organization, i.source_note,
                  i.unit_resolved, i.unit_label, i.unit_origin, i.unit_basis,
                  i.definition_id, i.landing_url,
                  s.retrieved_utc, s.upstream_lastupdated, s.mode, s.source_id
             FROM observation o
             JOIN indicator i ON i.snapshot_id = o.snapshot_id AND i.code = o.code
             JOIN snapshot  s ON s.snapshot_id = o.snapshot_id
            WHERE o.ref = ?""",
        (ref,),
    )
    row = cursor.fetchone()
    return dict(row) if row else None


def quality_issues(conn: sqlite3.Connection, snapshot_id: str) -> list[dict[str, Any]]:
    cursor = conn.execute(
        "SELECT * FROM quality_issue WHERE snapshot_id = ? ORDER BY severity, kind, year",
        (snapshot_id,),
    )
    return [dict(r) for r in cursor]
