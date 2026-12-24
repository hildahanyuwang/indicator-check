"""Resolve an English question into one normalized request, or admit it cannot.

This is deterministic keyword matching over a bounded catalogue. It is not a
language model and is not described as one anywhere in the interface. When it
cannot resolve a question it says so and the interface falls back to manual
country, indicator, year and unit controls, which is the honest failure mode:
a parser that guesses would reintroduce exactly the silent substitution the
product is built to catch.

Two substitutions are refused by construction rather than by scoring:

* A subnational place never resolves to its country. "Maharashtra" does not
  become "India".
* A question asking for a count never resolves to a rate series. It resolves to
  a count unit the snapshot has no series for, so the policy raises the
  mismatch and the user decides.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .units import DEATHS_COUNT, DEATHS_PER_100K, PERSONS, POP, RATE

COUNTRIES: dict[str, tuple[str, ...]] = {
    "IND": ("india", "indian", "ind", "republic of india"),
    "THA": ("thailand", "thai", "tha", "kingdom of thailand", "siam"),
}

# Subnational places we recognise purely so we can refuse them by name. The
# list is short and obviously incomplete; anything not on it simply fails to
# parse, which is also a refusal rather than a guess.
SUBNATIONAL: dict[str, str] = {
    "maharashtra": "IND", "mumbai": "IND", "delhi": "IND", "bengaluru": "IND",
    "bangalore": "IND", "tamil nadu": "IND", "kerala": "IND", "uttar pradesh": "IND",
    "pune": "IND", "chennai": "IND", "kolkata": "IND", "hyderabad": "IND",
    "bangkok": "THA", "phuket": "THA", "chiang mai": "THA", "pattaya": "THA",
    "isan": "THA", "khon kaen": "THA",
}

CAUSAL_PATTERNS = (
    r"\bdid\b.{0,60}\b(reduce|lower|cut|increase|raise|improve|worsen)\b",
    r"\b(effect|impact|influence|consequence)s?\s+of\b",
    r"\b(cause[sd]?|causing|causal|because of|due to|lead(s|ing)? to|result(s|ed|ing)? in)\b",
    r"\bwhy (did|do|does|is|are)\b",
    r"\bworks?\b.{0,20}\bbetter\b",
)

LOCATION_PATTERNS = (
    r"\bwhich (roads?|streets?|highways?|junctions?|corridors?|segments?|intersections?)\b",
    r"\bwhere (should|do|are|is)\b",
    r"\bwhich (part|area|district|zone)s?\b",
    r"\bblack ?spots?\b",
)

COMPARE_PATTERNS = (
    r"\bcompare[ds]?\b", r"\bversus\b", r"\bvs\.?\b", r"\bmore\b", r"\bfewer\b",
    r"\bless\b", r"\bhigher\b", r"\blower\b", r"\bgreater\b", r"\bworse\b",
    r"\bbetter\b", r"\bwhich (country|economy|one)\b", r"\bbetween\b", r"\bthan\b",
    r"\bhow many\b", r"\bwhat (is|was|were|are)\b",
)

RATE_PATTERNS = (
    r"\brates?\b", r"\bper\s*100[,.\s]?000\b", r"\bper\s*capita\b", r"\bper person\b",
    r"\bper head\b", r"\brelative to (its |their )?population\b",
    r"\badjusted for population\b", r"\bpopulation[- ]adjusted\b", r"\bproportion(al|ally)?\b",
)

COUNT_PATTERNS = (
    r"\bhow many\b", r"\bnumber of\b", r"\btotal\b", r"\bcounts?\b",
    r"\b(most|more|fewer|fewest|many)\s+(\w+\s+){0,3}deaths\b",
    r"\bdeaths\b(?!\s+per)", r"\bfatalities\b", r"\bpeople (died|die|killed)\b",
    r"\bwere killed\b", r"\bdeath toll\b",
)

LATEST_PATTERNS = (r"\blatest\b", r"\bmost recent\b", r"\bcurrent(ly)?\b", r"\bnow\b", r"\btoday\b")


@dataclass
class Intent:
    """What we understood, and everything we refused to assume."""

    question: str
    resolved: bool = False
    unresolved_reason: str | None = None
    operation: str | None = None
    code: str | None = None
    countries: list[str] = field(default_factory=list)
    level: str | None = None
    unit: str | None = None
    year: Any = "latest_common"
    subnational: list[str] = field(default_factory=list)
    measure_reading: str = "unspecified"
    matched_indicator: dict[str, Any] | None = None
    candidates: list[dict[str, Any]] = field(default_factory=list)
    limits: list[str] = field(default_factory=list)

    def to_request(self) -> dict[str, Any]:
        return {
            "operation": self.operation,
            "code": self.code,
            "countries": list(self.countries),
            "level": self.level,
            "unit": self.unit,
            "year": self.year,
        }

    def to_json(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "resolved": self.resolved,
            "unresolved_reason": self.unresolved_reason,
            "request": self.to_request(),
            "subnational": self.subnational,
            "measure_reading": self.measure_reading,
            "matched_indicator": self.matched_indicator,
            "candidates": self.candidates,
            "limits": self.limits,
        }


def _any(patterns: tuple[str, ...], text: str) -> bool:
    return any(re.search(p, text) for p in patterns)


def _stem(word: str) -> str:
    """Crudest possible plural handling, so 'roads' reaches 'road traffic'."""
    if len(word) > 3 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("es") and not word.endswith(("ses", "zes")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _stem_text(text: str) -> set[str]:
    return {_stem(t) for t in re.findall(r"[a-z0-9]+", text.lower())}


def search_indicators(query: str, catalogue: list[dict[str, Any]], limit: int = 5) -> list[dict[str, Any]]:
    """Rank the bounded catalogue by keyword overlap with the question.

    Scores name matches above definition matches so that "road deaths" reaches
    the road traffic series rather than any series whose note mentions roads.
    The score is a retrieval aid shown to the user, not a confidence in the
    answer.
    """
    terms = [t for t in re.findall(r"[a-z0-9]+", query.lower()) if len(t) > 2]
    stop = {"the", "was", "were", "had", "has", "have", "which", "what", "who", "did",
            "does", "and", "for", "with", "than", "more", "most", "many", "how", "country",
            "countries", "compare", "between", "from", "per", "its", "their", "are", "that"}
    terms = [_stem(t) for t in terms if t not in stop]
    results = []
    for entry in catalogue:
        name = _stem_text(entry.get("name") or "")
        note = _stem_text(entry.get("source_note") or "")
        topics = _stem_text(entry.get("topics") or "")
        score = 0
        hits = []
        for term in set(terms):
            if term in name:
                score += 3
                hits.append(term)
            elif term in topics:
                score += 2
                hits.append(term)
            elif term in note:
                score += 1
                hits.append(term)
        if score:
            results.append({
                "code": entry["code"],
                "name": entry.get("name"),
                "score": score,
                "matched_terms": sorted(hits),
                "unit_label": entry.get("unit_label"),
                "unit_resolved": entry.get("unit_resolved"),
            })
    results.sort(key=lambda r: (-r["score"], r["code"]))
    return results[:limit]


def parse(question: str, catalogue: list[dict[str, Any]]) -> Intent:
    text = " " + re.sub(r"\s+", " ", (question or "").strip().lower()) + " "
    intent = Intent(question=(question or "").strip())

    if not text.strip():
        intent.unresolved_reason = "empty_question"
        return intent

    # Geography first. A subnational mention decides the level on its own, and
    # the parent country is deliberately not substituted in.
    for place, parent in SUBNATIONAL.items():
        if re.search(rf"\b{re.escape(place)}\b", text):
            intent.subnational.append(place)
    found = [iso for iso, aliases in COUNTRIES.items()
             if any(re.search(rf"\b{re.escape(a)}\b", text) for a in aliases)]
    intent.countries = sorted(set(found))

    if intent.subnational:
        intent.level = "subnational"
        names = ", ".join(p.title() for p in intent.subnational)
        intent.limits.append(
            f"The question names {names}. This snapshot holds national series only, "
            "and a national figure is not substituted for a subnational one."
        )
    elif intent.countries:
        intent.level = "country"

    # Operation. Causal and location readings are checked before comparison so
    # that a causal question containing "more" is not read as a comparison.
    if _any(CAUSAL_PATTERNS, text):
        intent.operation = "attribute_effect"
        intent.limits.append(
            "The question asks what caused a change. These are observational "
            "annual estimates with no control for anything else that changed, "
            "so they cannot support a causal statement."
        )
    elif _any(LOCATION_PATTERNS, text):
        intent.operation = "identify_locations"
        intent.limits.append(
            "The question asks which specific places to act on. A national "
            "annual figure has no location detail inside it and cannot identify "
            "a road, junction or segment."
        )
    elif _any(COMPARE_PATTERNS, text):
        intent.operation = "compare"
    else:
        intent.unresolved_reason = "no_recognisable_operation"
        return intent

    # Measure. Rate wins when stated explicitly, because a rate phrase is a
    # deliberate qualification; otherwise a bare plural noun reads as a count.
    if _any(RATE_PATTERNS, text):
        intent.measure_reading = "rate"
        intent.unit = DEATHS_PER_100K
    elif _any(COUNT_PATTERNS, text):
        intent.measure_reading = "count"
        intent.unit = DEATHS_COUNT
    else:
        intent.measure_reading = "unspecified"
        intent.unit = None

    # Indicator.
    intent.candidates = search_indicators(question, catalogue)
    if re.search(r"\bpopulation\b", text) and not re.search(r"\bper\b", text):
        intent.code = POP
        intent.measure_reading = "population"
        intent.unit = PERSONS
    elif intent.candidates:
        intent.code = intent.candidates[0]["code"]
    if intent.code:
        intent.matched_indicator = next(
            (c for c in intent.candidates if c["code"] == intent.code), None
        )
    else:
        intent.unresolved_reason = "no_matching_indicator"
        return intent

    # Period. An explicit four-digit year is strict; nothing else backfills it.
    years = re.findall(r"\b(19\d{2}|20\d{2})\b", text)
    if years:
        intent.year = int(years[-1])
    elif _any(LATEST_PATTERNS, text):
        intent.year = "latest_common"
    else:
        intent.year = "latest_common"

    # A causal or location question is out of scope whichever place it names,
    # so it is handed on for refusal rather than failing as unparsable. The
    # policy checks the operation before the geography and reports the reason
    # that actually applies.
    if intent.operation in ("attribute_effect", "identify_locations"):
        if intent.level is None:
            intent.level = "unknown"
        intent.resolved = True
        return intent

    if intent.level is None:
        intent.unresolved_reason = "no_recognisable_place"
        return intent
    if intent.level == "country" and len(intent.countries) != 2:
        intent.unresolved_reason = "need_exactly_two_countries"
        return intent

    intent.resolved = True
    return intent
