"""The one path from a question to a decision, its evidence and its export.

The web build, the MCP server and the evidence download all call `assess`.
None of them re-implements any part of the rule set: the policy decides, this
module arranges what the policy returned into something a reader or a client
can act on, and the arrangement adds no judgements of its own.

The citation sentence is assembled from verified fields only. There is no step
anywhere in this module that writes a number, a unit or a country into prose
without reading it out of an observation row that carries a resolvable ref.
"""
from __future__ import annotations

import sqlite3
from typing import Any

from . import db, intent as intent_mod
from .policy import UNITS, decide
from .snapshot import MODE_FIXTURE, RULESET_VERSION, utc_now_iso
from .units import REQUESTABLE_UNITS, UNSUPPORTED_MEASURES

SUPPORTED_COUNTRIES = ["IND", "THA"]

# What each refusal means in the reader's terms, and what to do next. Keeping
# these beside the reason codes means the interface never has to invent an
# explanation for a status it did not expect.
REASON_TEXT: dict[str, dict[str, str]] = {
    "unknown_series": {
        "headline": "No reviewed series matches that request.",
        "detail": "This prototype holds two World Development Indicators series. Anything else is out of scope.",
        "next": "Pick one of the listed indicators, or use the manual controls.",
    },
    "unsupported_operation": {
        "headline": "This data cannot answer that kind of question.",
        "detail": "The snapshot supports a descriptive comparison of one series between two countries. It does not support attributing a change to a cause, or locating where something happens.",
        "next": "Ask which of the two countries had the higher value in a given year.",
    },
    "unsupported_geography": {
        "headline": "This is a national series, and a subnational place is not the same thing.",
        "detail": "The snapshot holds country-level observations. A national figure is an average across very different places inside the country and is not substituted for a state, city or road.",
        "next": "Compare the two countries, or look for a subnational source this tool does not hold.",
    },
    "choose_supported_pair": {
        "headline": "Choose the two economies to compare.",
        "detail": "This prototype loaded India and Thailand only. Aggregates such as World are not countries and are not offered.",
        "next": "Compare India with Thailand.",
    },
    "confirm_measure": {
        "headline": "The series measures something different from what the question asks.",
        "detail": "",  # filled per request, because the mismatch is specific
        "next": "",
    },
    "confirm_period": {
        "headline": "Choose a year.",
        "detail": "Give a four-digit year, or use the latest year both countries have.",
        "next": "Use the latest common year.",
    },
    "year_unavailable": {
        "headline": "That year has no usable observation for both countries.",
        "detail": "A year is only usable when both countries have a value and neither observation carries a status flag. Missing is not zero, and this tool does not fill a gap by carrying a neighbouring year forward.",
        "next": "",  # filled with the offered year
    },
    "no_common_year": {
        "headline": "The two countries share no usable year in this period.",
        "detail": "Each country may have observations, but not for the same years after flagged rows are excluded.",
        "next": "Widen the period in the refresh, or compare a different series.",
    },
    "inconsistent_metadata": {
        "headline": "The loaded rows disagree about their own source or unit.",
        "detail": "Comparing them would mix measurements. The snapshot needs rebuilding.",
        "next": "Re-run the refresh and check the quality log.",
    },
    "missing_provenance": {
        "headline": "An observation arrived without the provenance needed to cite it.",
        "detail": "Every value must carry a snapshot, an evidence ref and a definition ID. One did not.",
        "next": "Re-run the refresh and check the quality log.",
    },
    "mixed_releases_or_definitions": {
        "headline": "The rows come from more than one release or definition.",
        "detail": "Two releases are not one time series. Values from different definitions are not comparable even when they share a series code.",
        "next": "Rebuild from a single snapshot.",
    },
    "duplicate_observation": {
        "headline": "The same country-year appeared twice.",
        "detail": "Which of the duplicates is correct cannot be decided here.",
        "next": "Re-run the refresh and check the quality log.",
    },
    "invalid_year": {"headline": "An observation had an unreadable year.", "detail": "", "next": "Re-run the refresh."},
    "invalid_value": {"headline": "An observation had an unusable value.", "detail": "", "next": "Re-run the refresh."},
}

WARNING_TEXT: dict[str, str] = {
    "newer_observation_exists": "At least one country has a more recent observation than the year shown. It is not used because the other country has no usable observation for it.",
    "flagged_rows_excluded": "One or more observations carry a status flag from the provider and were excluded from the comparison. They remain visible in the coverage view.",
    "read_footnotes": "The provider attached a footnote to an observation used here. Read it before quoting the comparison.",
    "footnote_coverage_unknown": "Footnotes could not be retrieved for this series, so whether cautions exist is unknown. Absence of a footnote has not been established.",
    "synthetic_snapshot": "These numbers are invented for testing. They are not World Bank observations and cannot be quoted.",
}


def catalogue(conn: sqlite3.Connection, snapshot_id: str) -> list[dict[str, Any]]:
    cursor = conn.execute(
        """SELECT code, name, source_note, source_organization, topics, unit_resolved,
                  unit_label, unit_origin, unit_basis, definition_id, landing_url
             FROM indicator WHERE snapshot_id = ? ORDER BY code""",
        (snapshot_id,),
    )
    return [dict(r) for r in cursor]


def snapshot_info(conn: sqlite3.Connection, snapshot_id: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM snapshot WHERE snapshot_id = ?", (snapshot_id,)).fetchone()
    if row is None:
        raise LookupError(f"snapshot {snapshot_id} is not loaded")
    return dict(row)


def _precision(*values: float) -> float:
    """Smallest difference the reported numbers can actually distinguish.

    Governed by the coarsest of the two figures: a value given to one decimal
    place cannot resolve a gap of 0.04, however many digits the other value
    happens to carry.
    """
    counts = []
    for v in values:
        text = repr(float(v))
        if "." in text and "e" not in text:
            counts.append(len(text.split(".")[1].rstrip("0")))
        else:
            counts.append(0)
    places = min(counts) if counts else 0
    return 10.0 ** (-places) if places else 1.0


def _comparison(evidence: list[dict[str, Any]]) -> dict[str, Any]:
    """Rank only when the gap is larger than the precision of the numbers themselves."""
    a, b = evidence
    gap = abs(a["value"] - b["value"])
    tolerance = _precision(a["value"], b["value"])
    if gap < tolerance:
        return {
            "ranked": False,
            "reason": "within_reported_precision",
            "difference": gap,
            "note": (
                "The two values differ by less than the precision at which they are "
                "reported, so neither is stated as higher."
            ),
        }
    higher, lower = (a, b) if a["value"] > b["value"] else (b, a)
    return {
        "ranked": True,
        "higher": higher["country"],
        "lower": lower["country"],
        "difference": gap,
        "note": "",
    }


def coverage(rows: list[dict[str, Any]], countries: list[str]) -> dict[str, Any]:
    """Per-country, per-year state, keeping missing, zero and flagged distinct."""
    years = sorted({r["year"] for r in rows})
    grid: dict[str, dict[str, Any]] = {}
    names = {r["country"]: r["country_name"] for r in rows}
    for country in countries:
        cells = {}
        for r in rows:
            if r["country"] != country:
                continue
            if r["value"] is None:
                state = "missing"
            elif str(r.get("obs_status") or "").strip():
                state = "flagged"
            else:
                state = "present"
            cells[str(r["year"])] = {
                "state": state,
                "value": r["value"],
                "obs_status": r.get("obs_status") or "",
                "footnote": r.get("footnote") or "",
                "ref": r.get("ref"),
            }
        grid[country] = cells
    eligible = [
        y for y in years
        if all(grid[c].get(str(y), {}).get("state") == "present" for c in countries)
    ]
    return {"years": years, "grid": grid, "eligible_years": eligible, "names": names}


def _measure_text(decision: dict[str, Any], request: dict[str, Any], indicator: dict[str, Any]) -> dict[str, str]:
    requested = decision.get("requested_unit")
    offered_label = REQUESTABLE_UNITS.get(decision.get("offered_unit", ""), decision.get("offered_unit", ""))
    if requested is None:
        detail = (
            f"The question does not say which measure it means. The loaded series "
            f"reports {offered_label}."
        )
    elif requested in UNSUPPORTED_MEASURES:
        detail = (
            f"This series measures {offered_label}. The question asks for "
            f"{REQUESTABLE_UNITS.get(requested, requested)}. "
            + UNSUPPORTED_MEASURES[requested]
        )
    else:
        detail = (
            f"This series measures {offered_label}, not "
            f"{REQUESTABLE_UNITS.get(requested, requested)}."
        )
    return {
        "headline": "The series measures something different from what the question asks.",
        "detail": detail,
        "next": f"Compare {offered_label} instead, or keep the original question and see what it would need.",
    }


OUTCOME_TEXT: dict[str, dict[str, str]] = {
    "READY": {
        "headline": "The series measures what the question asks.",
        "detail": "Both economies reported this series in the same year, in the same unit, "
                  "from one release, and neither observation is flagged by the provider.",
        "next": "The sentence below can be copied with its data credit.",
    },
    "REVIEW": {
        "headline": "The comparison holds, but it carries a caveat you have to read first.",
        "detail": "The values are shown. The citation sentence is withheld until the notes "
                  "below have been dealt with, because quoting around a provider's own "
                  "caveat is how a technically correct figure becomes a wrong claim.",
        "next": "Read the notes, then decide whether the comparison belongs in your briefing.",
    },
}


def explain(decision: dict[str, Any], request: dict[str, Any], indicator: dict[str, Any] | None) -> dict[str, Any]:
    reason = decision.get("reason")
    if reason is None and decision.get("status") in OUTCOME_TEXT:
        return dict(OUTCOME_TEXT[decision["status"]])
    if reason == "confirm_measure":
        text = _measure_text(decision, request, indicator or {})
    else:
        text = dict(REASON_TEXT.get(reason, {"headline": "", "detail": "", "next": ""}))
    if reason == "year_unavailable" and decision.get("offered_year"):
        text["next"] = f"Use {decision['offered_year']}, the latest year both countries cover."
    return text


def keep_original_requirements(request: dict[str, Any], decision: dict[str, Any]) -> dict[str, Any]:
    """What it would take to answer the question as originally asked.

    Offered when the user declines the correction. It describes the evidence
    that is absent; it does not derive a substitute for it.
    """
    requested = decision.get("requested_unit")
    return {
        "question_measure": REQUESTABLE_UNITS.get(requested, "an unspecified measure"),
        "held_measure": REQUESTABLE_UNITS.get(decision.get("offered_unit", ""), ""),
        "needed": [
            "A series that reports road traffic deaths as a count, with its own "
            "definition, provider and footnotes.",
            "Confirmation that the counting method is comparable between the two "
            "countries, since registration and reporting practice differ.",
            "A year both countries report on that basis.",
        ],
        "not_offered": (
            "Multiplying the rate by population is not offered. It would produce a "
            "number no provider published, which this tool could not attribute or cite."
        ),
        "status": "NO_ANSWER",
    }


def citation(decision: dict[str, Any], indicator: dict[str, Any], snapshot: dict[str, Any]) -> str | None:
    """One sentence, assembled from verified fields, for a READY decision only."""
    if decision.get("status") != "READY":
        return None
    if snapshot.get("mode") == MODE_FIXTURE or "synthetic_snapshot" in decision.get("warnings", []):
        return None
    a, b = decision["evidence"]
    comparison = _comparison(decision["evidence"])
    unit_label = indicator["unit_label"]
    parts = [
        f"In {decision['year']}, {a['country_name']} recorded {_fmt(a['value'])} and "
        f"{b['country_name']} recorded {_fmt(b['value'])} {unit_label}"
    ]
    if comparison["ranked"]:
        higher_name = a["country_name"] if comparison["higher"] == a["country"] else b["country_name"]
        parts.append(f", the higher of the two being {higher_name}")
    else:
        parts.append(", a difference smaller than the precision at which the figures are reported")
    parts.append(
        f" ({indicator['name']}, {indicator['source_organization'].split(',')[0]}; "
        f"World Development Indicators, World Bank; retrieved {snapshot['retrieved_utc']})."
    )
    return "".join(parts)


def _fmt(value: float) -> str:
    text = f"{value:,.10f}".rstrip("0").rstrip(".")
    return text if text else "0"


def assess(
    conn: sqlite3.Connection,
    snapshot_id: str,
    request: dict[str, Any] | None = None,
    question: str | None = None,
) -> dict[str, Any]:
    """Resolve, decide and arrange. The single entry point for every caller."""
    snap = snapshot_info(conn, snapshot_id)
    cat = catalogue(conn, snapshot_id)

    parsed = None
    if request is None:
        if question is None:
            raise ValueError("assess needs either a request or a question")
        parsed = intent_mod.parse(question, cat)
        if not parsed.resolved:
            return {
                "status": "CLARIFY",
                "reason": parsed.unresolved_reason,
                "explanation": {
                    "headline": "The question could not be resolved into a request.",
                    "detail": _UNRESOLVED_TEXT.get(
                        parsed.unresolved_reason or "", "Use the manual controls below."
                    ),
                    "next": "Set the country, indicator, year and measure directly.",
                },
                "intent": parsed.to_json(),
                "request": parsed.to_request(),
                "manual_mode_required": True,
                "snapshot": _snapshot_public(snap),
                "ruleset_version": RULESET_VERSION,
            }
        request = parsed.to_request()

    # When the caller supplies a request and the question it came from — the
    # correction flow does exactly that — the question is still parsed, purely
    # so the export can show what the original wording resolved to. It takes no
    # part in the decision, and its limits are not borrowed for a request the
    # user has since revised.
    original_parse = parsed
    if parsed is None and question:
        original_parse = intent_mod.parse(question, cat)

    code = request.get("code")
    indicator = next((c for c in cat if c["code"] == code), None)
    countries = request.get("countries") or []
    rows = (
        db.policy_rows(conn, snapshot_id, code, countries)
        if code in UNITS and len(countries) == 2
        else []
    )

    decision = decide(request, rows)
    out: dict[str, Any] = {
        "status": decision["status"],
        "reason": decision.get("reason"),
        "request": request,
        "original_question": question,
        "intent": original_parse.to_json() if original_parse else None,
        "intent_decided_the_request": parsed is not None,
        "indicator": indicator,
        "snapshot": _snapshot_public(snap),
        "ruleset_version": RULESET_VERSION,
        "period_searched": [snap["period_start"], snap["period_end"]],
        "limits": list(parsed.limits) if parsed else [],
        "explanation": explain(decision, request, indicator),
        "warnings": [
            {"code": w, "text": WARNING_TEXT.get(w, w)} for w in decision.get("warnings", [])
        ],
    }
    for key in ("offered_unit", "requested_unit", "offered_year", "requested_unit_note"):
        if key in decision:
            out[key] = decision[key]

    if rows:
        out["coverage"] = coverage(rows, countries)
        sql_latest = db.latest_common_year(conn, snapshot_id, code, countries)
        out["sql_latest_common_year"] = sql_latest

    if decision.get("reason") == "confirm_measure":
        out["keep_original"] = keep_original_requirements(request, decision)
        out["alternatives"] = _alternatives(request, decision)

    if "evidence" in decision:
        out["year"] = decision["year"]
        out["unit"] = decision["unit"]
        out["unit_label"] = indicator["unit_label"] if indicator else None
        out["evidence"] = [_public_evidence(e) for e in decision["evidence"]]
        out["comparison"] = _comparison(decision["evidence"])
        out["citation"] = citation(decision, indicator, snap) if indicator else None
        out["quotable"] = out["citation"] is not None
    else:
        out["quotable"] = False
        out["citation"] = None
    return out


_UNRESOLVED_TEXT = {
    "empty_question": "No question was entered.",
    "no_recognisable_operation": "The question does not read as a comparison of two countries.",
    "no_matching_indicator": "No loaded series matches the words in the question.",
    "no_recognisable_place": "No supported country was named. This prototype loaded India and Thailand.",
    "need_exactly_two_countries": "A comparison needs exactly two of the loaded countries named.",
}


def _alternatives(request: dict[str, Any], decision: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "id": "use_offered_unit",
            "label": f"Compare {REQUESTABLE_UNITS.get(decision['offered_unit'], decision['offered_unit'])} instead",
            "request": {**request, "unit": decision["offered_unit"]},
        },
        {"id": "keep_original", "label": "Keep my question", "request": dict(request)},
    ]


def _public_evidence(row: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "country", "country_name", "year", "value", "unit", "unit_label", "code", "ref",
        "source_url", "obs_status", "footnote", "footnote_state", "definition_id",
        "snapshot", "indicator_name", "source_organization", "landing_url", "retrieved_utc",
        "upstream_lastupdated",
    )
    return {k: row.get(k) for k in keys}


def _snapshot_public(snap: dict[str, Any]) -> dict[str, Any]:
    return {
        "snapshot_id": snap["snapshot_id"],
        "mode": snap["mode"],
        "source_id": snap["source_id"],
        "retrieved_utc": snap["retrieved_utc"],
        "upstream_lastupdated": snap["upstream_lastupdated"],
        "pipeline_version": snap["pipeline_version"],
        "metadata_version": snap["metadata_version"],
        "period": [snap["period_start"], snap["period_end"]],
    }


def evidence_export(assessment: dict[str, Any]) -> dict[str, Any]:
    """The downloadable record. Diagnostic for every status, quotable for READY only."""
    quotable = bool(assessment.get("quotable"))
    export = {
        "export_kind": "citation_evidence" if quotable else "diagnostic_record",
        "quotable": quotable,
        "not_a_published_claim": None if quotable else (
            "This file records a check that did not reach a quotable result. "
            "It is a diagnostic record, not a statement about the world."
        ),
        "generated_utc": utc_now_iso(),
        "original_request": {
            "question": assessment.get("original_question"),
            "parsed": (assessment.get("intent") or {}).get("request"),
        },
        "revisions": assessment.get("revisions", []),
        "normalized_request": assessment.get("request"),
        "status": assessment.get("status"),
        "reason": assessment.get("reason"),
        "explanation": assessment.get("explanation"),
        "year": assessment.get("year"),
        "unit": assessment.get("unit"),
        "unit_label": assessment.get("unit_label"),
        "values": [
            {
                "country_iso3": e["country"],
                "country_name": e["country_name"],
                "value": e["value"],
                "year": e["year"],
                "unit": e["unit"],
                "ref": e["ref"],
                "source_url": e["source_url"],
                "observation_status": e["obs_status"],
                "footnote": e["footnote"],
                "footnote_state": e["footnote_state"],
            }
            for e in assessment.get("evidence", [])
        ],
        "comparison": assessment.get("comparison"),
        "caveats": [w["text"] for w in assessment.get("warnings", [])],
        "limits": assessment.get("limits", []),
        "indicator": {
            k: (assessment.get("indicator") or {}).get(k)
            for k in ("code", "name", "source_note", "source_organization", "unit_resolved",
                      "unit_label", "unit_origin", "unit_basis", "definition_id", "landing_url")
        },
        "snapshot": assessment.get("snapshot"),
        "ruleset_version": assessment.get("ruleset_version"),
        "period_searched": assessment.get("period_searched"),
        "citation": assessment.get("citation"),
        "data_credit": (
            "World Development Indicators, World Bank. Original provider credited in "
            "indicator.source_organization. Users must check each series' own terms "
            "before redistribution."
        ),
        "references": [
            "https://datahelpdesk.worldbank.org/knowledgebase/articles/898581-api-basic-call-structures",
            "https://www.worldbank.org/en/about/legal/terms-of-use-for-datasets",
            (assessment.get("indicator") or {}).get("landing_url"),
        ],
    }
    return export
