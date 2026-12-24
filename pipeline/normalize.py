"""Turn raw API envelopes into typed rows, and record what was wrong with them.

Normalization is where most of the quiet failures in this kind of pipeline
happen, so each one gets an explicit guard:

* ``countryiso3code`` is the three-letter code. The nested ``country.id`` is a
  two-letter code and is not interchangeable with it.
* ``date`` is the observation year and is parsed from the payload. It is never
  derived from when we happened to fetch.
* A missing value and a zero are different facts and stay different.
* A footnote we could not retrieve is unknown, which is not the same as a
  series having no caveats.

Anything that cannot be represented honestly becomes a ``quality_issue`` row
rather than a silently dropped record.
"""
from __future__ import annotations

import json
from typing import Any

from . import units
from .snapshot import MODE_FIXTURE

FOOTNOTE_PRESENT = "present"
FOOTNOTE_ABSENT = "absent"
FOOTNOTE_UNKNOWN = "unknown"


class NormalizationError(ValueError):
    pass


def make_ref(snapshot_id: str, code: str, iso3: str, year: int) -> str:
    """Evidence ID. Resolves to exactly one observation row plus its manifest."""
    return f"wdi:{snapshot_id}:{code}:{iso3}:{year}"


def parse_ref(ref: str) -> dict[str, Any]:
    parts = ref.split(":")
    if len(parts) != 5 or parts[0] != "wdi":
        raise NormalizationError(f"malformed ref: {ref!r}")
    _, snapshot_id, code, iso3, year = parts
    return {"snapshot_id": snapshot_id, "code": code, "country_iso3": iso3, "year": int(year)}


def observation_url(code: str, iso3: str, year: int) -> str:
    """A URL that returns this one observation, so a reader can re-run the claim."""
    return (
        f"https://api.worldbank.org/v2/country/{iso3}/indicator/{code}"
        f"?source=2&date={year}&format=json&footnote=y"
    )


def normalize_indicator(
    snapshot_id: str, code: str, raw_rows: list[dict[str, Any]], footnotes_requested: bool = True
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    issues: list[dict[str, Any]] = []
    matching = [r for r in raw_rows if r.get("id") == code]
    if not matching:
        raise NormalizationError(f"indicator metadata did not contain {code!r}")
    if len(matching) > 1:
        raise NormalizationError(f"indicator metadata contained {code!r} more than once")
    raw = matching[0]

    source = raw.get("source") or {}
    if str(source.get("id")) != "2":
        raise NormalizationError(f"{code} came from source {source.get('id')!r}, expected WDI source 2")

    name = (raw.get("name") or "").strip()
    source_note = (raw.get("sourceNote") or "").strip()
    if not name:
        raise NormalizationError(f"{code} has no name in metadata")

    rule = units.resolve_unit(code)
    unit_reported = (raw.get("unit") or "").strip()
    if unit_reported and unit_reported != rule.unit:
        # Upstream started reporting a unit that disagrees with the reviewed
        # map. That is a conflict a human has to settle, not one to auto-resolve.
        issues.append(
            _issue(
                snapshot_id, code, None, None, "unit_conflict", "block",
                f"API reported unit {unit_reported!r}; reviewed map says {rule.unit!r}.",
            )
        )
    elif not unit_reported:
        issues.append(
            _issue(
                snapshot_id, code, None, None, "unit_supplied_by_review", "info",
                f"API unit field is empty; unit {rule.unit!r} comes from {rule.origin}.",
            )
        )
    if not source_note:
        issues.append(
            _issue(snapshot_id, code, None, None, "missing_source_note", "review",
                   "Indicator has no sourceNote; definition cannot be shown in full.")
        )
    if not footnotes_requested:
        issues.append(
            _issue(snapshot_id, code, None, None, "footnote_coverage_unknown", "review",
                   "Observations were retrieved without footnote=y; caveats are unknown.")
        )

    indicator = {
        "snapshot_id": snapshot_id,
        "code": code,
        "name": name,
        "source_note": source_note,
        "source_organization": (raw.get("sourceOrganization") or "").strip(),
        "topics": json.dumps(
            [t.get("value", "").strip() for t in (raw.get("topics") or [])], ensure_ascii=False
        ),
        "unit_reported": unit_reported,
        "unit_resolved": rule.unit,
        "unit_label": rule.label,
        "unit_origin": rule.origin,
        "unit_basis": rule.basis,
        "definition_id": units.definition_id(code, name, source_note),
        "landing_url": units.landing_url(code),
    }
    return indicator, issues


def normalize_observations(
    snapshot_id: str,
    code: str,
    raw_rows: list[dict[str, Any]],
    allowed_countries: tuple[str, ...],
    period: tuple[int, int],
    footnotes_requested: bool = True,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rows: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()

    for raw in raw_rows:
        indicator_id = (raw.get("indicator") or {}).get("id")
        if indicator_id != code:
            issues.append(
                _issue(snapshot_id, code, None, None, "wrong_series_in_response", "block",
                       f"Response contained {indicator_id!r} while fetching {code!r}.")
            )
            continue

        iso3 = (raw.get("countryiso3code") or "").strip().upper()
        country_block = raw.get("country") or {}
        country_name = (country_block.get("value") or "").strip()
        if not iso3:
            # Aggregates answer with an empty iso3 code. Dropping them is the
            # point: an aggregate is not one of the countries being compared.
            issues.append(
                _issue(snapshot_id, code, None, None, "non_country_row_dropped", "info",
                       f"Row for {country_name or 'unnamed area'} has no ISO3 code.")
            )
            continue
        if iso3 not in allowed_countries:
            issues.append(
                _issue(snapshot_id, code, iso3, None, "country_not_allowlisted", "info",
                       f"Dropped row for {iso3}.")
            )
            continue
        if len(iso3) != 3:
            raise NormalizationError(f"expected a 3-letter code, got {iso3!r}")

        try:
            year = int(str(raw.get("date")).strip())
        except (TypeError, ValueError):
            issues.append(
                _issue(snapshot_id, code, iso3, None, "unparsable_year", "block",
                       f"Could not read a year from date={raw.get('date')!r}.")
            )
            continue
        if not period[0] <= year <= period[1]:
            issues.append(
                _issue(snapshot_id, code, iso3, year, "year_outside_requested_period", "review",
                       f"Year {year} is outside the requested {period[0]}:{period[1]}.")
            )

        key = (iso3, year)
        if key in seen:
            issues.append(
                _issue(snapshot_id, code, iso3, year, "duplicate_observation", "block",
                       "Upstream returned the same country-year twice.")
            )
            continue
        seen.add(key)

        value = raw.get("value")
        if value is not None:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                issues.append(
                    _issue(snapshot_id, code, iso3, year, "non_numeric_value", "block",
                           f"Value {value!r} is not a number.")
                )
                value = None
            elif value < 0:
                issues.append(
                    _issue(snapshot_id, code, iso3, year, "negative_value", "block",
                           f"Value {value!r} is negative for a non-negative measure.")
                )

        footnote = (raw.get("footnote") or "").strip()
        if not footnotes_requested:
            footnote_state = FOOTNOTE_UNKNOWN
        else:
            footnote_state = FOOTNOTE_PRESENT if footnote else FOOTNOTE_ABSENT

        obs_status = (raw.get("obs_status") or "").strip()
        if obs_status:
            issues.append(
                _issue(snapshot_id, code, iso3, year, "flagged_observation", "review",
                       f"Observation carries status flag {obs_status!r} and is excluded from comparison.")
            )

        rows.append(
            {
                "snapshot_id": snapshot_id,
                "code": code,
                "country_iso3": iso3,
                "country_name": country_name or iso3,
                "year": year,
                "value": float(value) if value is not None else None,
                "unit_reported": (raw.get("unit") or "").strip(),
                "obs_status": obs_status,
                "footnote": footnote,
                "footnote_state": footnote_state,
                "decimals": raw.get("decimal"),
                "ref": make_ref(snapshot_id, code, iso3, year),
                "source_url": observation_url(code, iso3, year),
            }
        )

    missing = [c for c in allowed_countries if not any(r["country_iso3"] == c for r in rows)]
    for iso3 in missing:
        issues.append(
            _issue(snapshot_id, code, iso3, None, "country_absent_from_response", "block",
                   f"No rows returned for {iso3}.")
        )
    return rows, issues


def check_release_consistency(
    snapshot_id: str, fetched: list[Any], mode: str
) -> list[dict[str, Any]]:
    """Refuse to mix upstream releases inside one snapshot when we can tell."""
    issues: list[dict[str, Any]] = []
    stamps = {f.upstream_lastupdated for f in fetched if f.upstream_lastupdated}
    if len(stamps) > 1 and mode != MODE_FIXTURE:
        issues.append(
            _issue(snapshot_id, None, None, None, "mixed_upstream_releases", "block",
                   f"Responses reported different lastupdated values: {sorted(stamps)}.")
        )
    return issues


def _issue(snapshot_id, code, iso3, year, kind, severity, detail) -> dict[str, Any]:
    return {
        "snapshot_id": snapshot_id,
        "code": code,
        "country_iso3": iso3,
        "year": year,
        "kind": kind,
        "severity": severity,
        "detail": detail,
    }
