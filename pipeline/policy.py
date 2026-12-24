"""The decision function. One rule set, called by the web build, the MCP server and the export.

Input is ONE normalized release, not raw API data. The function returns a
decision about whether a comparison may be stated; it never writes the sentence
and never generates prose. Everything it can refuse, it refuses by name, so the
interface can explain the refusal instead of apologising for it.

Statuses
    READY    basic checks passed for a descriptive comparison inside one series
             and one release. Not a significance test, not a claim of full
             international comparability.
    REVIEW   the comparison holds but carries notes a reader must see first, so
             the sentence is withheld.
    CLARIFY  the request is underdetermined; the user has to choose.
    BLOCK    the request cannot be answered from this data, with a reason.

The core of this module is the reference policy carried over from the project
seed, unchanged in behaviour. Later additions are additive: they contribute
warnings or promote a status toward REVIEW, and never turn an existing refusal
into an answer.
"""
from __future__ import annotations

from math import isfinite
from typing import Mapping

from .units import DEATHS_PER_100K, PERSONS, POP, RATE, UNSUPPORTED_MEASURES

UNITS = {RATE: DEATHS_PER_100K, POP: PERSONS}

__all__ = ["decide", "fixture", "UNITS", "RATE", "POP"]


def decide(request: Mapping, rows: list[dict]) -> dict:
    """Return a decision, never a generated claim. Keep normalization upstream."""
    code = request.get("code")

    def stop(status, reason, **extra):
        return {"status": status, "reason": reason, "code": code, **extra}

    if code not in UNITS:
        return stop("BLOCK", "unknown_series")
    if request.get("operation") != "compare":
        return stop("BLOCK", "unsupported_operation")
    if request.get("level") != "country":
        return stop("BLOCK", "unsupported_geography")
    cc = request.get("countries")
    if not isinstance(cc, list) or len(cc) != 2 or set(cc) != {"THA", "IND"}:
        return stop("CLARIFY", "choose_supported_pair")
    if request.get("unit") != UNITS[code]:
        # The requested measure is not what this series measures. This is the
        # correction the product exists for, so it carries enough detail for
        # the interface to name both sides of the mismatch.
        requested = request.get("unit")
        extra = {"offered_unit": UNITS[code], "requested_unit": requested}
        if requested in UNSUPPORTED_MEASURES:
            extra["requested_unit_note"] = UNSUPPORTED_MEASURES[requested]
        return stop("CLARIFY", "confirm_measure", **extra)
    target = request.get("year")
    if target != "latest_common" and (type(target) is not int or not 1900 <= target <= 2100):
        return stop("CLARIFY", "confirm_period")

    grid = {country: {} for country in cc}
    seen, releases, warnings = set(), set(), set()
    for r in rows:
        if r.get("code") != code or r.get("country") not in grid:
            continue
        if str(r.get("source")) != "2" or r.get("unit") != UNITS[code]:
            return stop("BLOCK", "inconsistent_metadata")
        if not all(r.get(k) for k in ("snapshot", "ref", "definition_id")):
            return stop("BLOCK", "missing_provenance")
        releases.add((r["snapshot"], r["definition_id"]))
        if len(releases) > 1:
            return stop("BLOCK", "mixed_releases_or_definitions")
        y = r.get("year")
        if type(y) is not int or not 1900 <= y <= 2100:
            return stop("BLOCK", "invalid_year")
        key = (r["country"], y)
        if key in seen:
            return stop("BLOCK", "duplicate_observation")
        seen.add(key)
        if r.get("mode") == "fixture" or str(r.get("snapshot", "")).startswith(("SYNTHETIC", "fixture")):
            # Carried through so the export guard and the interface can refuse
            # to let invented numbers leave as if they were WDI observations.
            warnings.add("synthetic_snapshot")
        if r.get("footnote_state") == "unknown":
            warnings.add("footnote_coverage_unknown")
        if r.get("value") is None:
            continue
        v = r["value"]
        if type(v) not in (float, int) or not isfinite(v) or v < 0:
            return stop("BLOCK", "invalid_value")
        if str(r.get("obs_status") or "").strip():
            warnings.add("flagged_rows_excluded")
            continue
        grid[r["country"]][y] = r

    overlap = sorted(set(grid[cc[0]]) & set(grid[cc[1]]))
    if not overlap:
        return stop("BLOCK", "no_common_year")
    if target != "latest_common" and target not in overlap:
        return stop("CLARIFY", "year_unavailable", offered_year=overlap[-1])
    y = overlap[-1] if target == "latest_common" else target
    if any(max(d) > y for d in grid.values()):
        warnings.add("newer_observation_exists")
    evidence = [grid[c][y] for c in cc]
    if any(e.get("footnote") for e in evidence):
        warnings.add("read_footnotes")

    withhold = {"read_footnotes", "footnote_coverage_unknown"} & warnings
    return {
        "status": "REVIEW" if withhold else "READY",
        "code": code,
        "unit": UNITS[code],
        "year": y,
        "warnings": sorted(warnings),
        "evidence": evidence,
    }


def fixture():
    # Invented examples only. They are not World Bank observations.
    req = dict(operation="compare", code=RATE, unit=UNITS[RATE], level="country",
               countries=["IND", "THA"], year="latest_common")
    rows = [dict(country=c, year=y, value=v, unit=UNITS[RATE], code=RATE, source="2",
                 definition_id="synthetic_rate_v1", snapshot="SYNTHETIC",
                 ref=f"fixture:{c}:{y}", obs_status="", footnote="")
            for c, y, v in [("IND", 2020, 7.0), ("THA", 2020, 4.0), ("IND", 2021, 8.0), ("THA", 2021, None)]]
    return req, rows
