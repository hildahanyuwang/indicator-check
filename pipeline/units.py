"""Where each series' unit comes from, and how we notice the definition moving.

The WDI API returns an empty ``unit`` field for both series this prototype uses,
which is the whole reason the product exists: a number with no unit attached is
exactly what lets a rate be read as a count. So the unit is supplied here, by
hand, from the indicator's own published name and definition, and the origin of
that decision is recorded alongside the value rather than blended into it.

The unit is not evidence. ``unit_origin`` says so on every row, and a reviewer
can check the mapping against ``basis`` without reading any code.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

RATE = "SH.STA.TRAF.P5"
POP = "SP.POP.TOTL"

# Canonical unit tokens. The policy compares these for equality, so they are
# identifiers rather than prose; the UI renders a human label separately.
DEATHS_PER_100K = "deaths_per_100k_population"
PERSONS = "persons"

# A unit a user can ask for that no series in this snapshot measures. Resolving
# a count question to this token is what makes the mismatch explicit instead of
# letting it pass as a near-enough match.
DEATHS_COUNT = "deaths"


@dataclass(frozen=True)
class UnitRule:
    unit: str
    label: str
    basis: str
    origin: str = "reviewed_definition_map"


UNIT_RULES: dict[str, UnitRule] = {
    RATE: UnitRule(
        unit=DEATHS_PER_100K,
        label="deaths per 100,000 people",
        basis=(
            "Indicator name 'Mortality caused by road traffic injury "
            "(per 100,000 population)' and its sourceNote, which defines the "
            "series as estimated road traffic fatal injury deaths per 100,000 "
            "population. The API's own unit field is empty."
        ),
    ),
    POP: UnitRule(
        unit=PERSONS,
        label="people",
        basis=(
            "Indicator name 'Population, total' and its sourceNote, which "
            "counts all residents. The API's own unit field is empty."
        ),
    ),
}

# A unit the user may request, mapped to prose the interface can show.
REQUESTABLE_UNITS: dict[str, str] = {
    DEATHS_PER_100K: "deaths per 100,000 people",
    DEATHS_COUNT: "a count of deaths",
    PERSONS: "people",
}

# Measures this prototype does not hold a series for, with the reason stated in
# the terms of the data rather than as a generic refusal.
UNSUPPORTED_MEASURES: dict[str, str] = {
    DEATHS_COUNT: (
        "No series in this snapshot reports road traffic deaths as a count. "
        "The loaded series is a rate per 100,000 people. Multiplying it by "
        "population would produce an estimate this tool did not retrieve and "
        "cannot attribute to a source, so it is not offered."
    ),
}


def resolve_unit(code: str) -> UnitRule:
    rule = UNIT_RULES.get(code)
    if rule is None:
        raise KeyError(f"no reviewed unit for {code!r}")
    return rule


def definition_id(code: str, name: str, source_note: str) -> str:
    """Stable ID over the published definition text.

    Two snapshots that disagree on an indicator's name or sourceNote produce
    different IDs, which the policy treats as a changed definition rather than
    comparable history. Digesting the text means drift is detected without
    anyone having to remember to bump a version by hand.
    """
    payload = "␟".join([code, (name or "").strip(), (source_note or "").strip()])
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]
    return f"{code}@{digest}"


def landing_url(code: str) -> str:
    return f"https://data.worldbank.org/indicator/{code}"
