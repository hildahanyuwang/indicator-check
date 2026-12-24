"""Question resolution: what it understands, and what it refuses to assume."""
from __future__ import annotations

import unittest

from pipeline import intent
from pipeline.units import DEATHS_COUNT, DEATHS_PER_100K, POP, RATE

CATALOGUE = [
    {
        "code": RATE,
        "name": "Mortality caused by road traffic injury (per 100,000 population)",
        "source_note": "Mortality caused by road traffic injury is estimated road traffic "
                       "fatal injury deaths per 100,000 population.",
        "topics": '["Health ", "Urban Development "]',
        "unit_label": "deaths per 100,000 people",
        "unit_resolved": DEATHS_PER_100K,
    },
    {
        "code": POP,
        "name": "Population, total",
        "source_note": "Total population is based on the de facto definition of population, "
                       "which counts all residents regardless of legal status.",
        "topics": '["Health ", "Climate Change "]',
        "unit_label": "people",
        "unit_resolved": "persons",
    },
]


def parse(question):
    return intent.parse(question, CATALOGUE)


class Search(unittest.TestCase):
    def test_road_deaths_reaches_the_road_series(self):
        results = intent.search_indicators("road deaths", CATALOGUE)
        self.assertEqual(results[0]["code"], RATE)

    def test_plural_still_matches_the_singular_name(self):
        results = intent.search_indicators("roads", CATALOGUE)
        self.assertEqual(results[0]["code"], RATE)

    def test_unrelated_words_match_nothing(self):
        self.assertEqual(intent.search_indicators("rainfall in Jakarta", CATALOGUE), [])


class MeasureReading(unittest.TestCase):
    def test_bare_plural_reads_as_a_count(self):
        parsed = parse("Which country had more road traffic deaths, India or Thailand?")
        self.assertTrue(parsed.resolved)
        self.assertEqual(parsed.measure_reading, "count")
        self.assertEqual(parsed.unit, DEATHS_COUNT)
        self.assertEqual(parsed.code, RATE)

    def test_an_explicit_rate_is_taken_at_its_word(self):
        parsed = parse("Which country had a higher road traffic death rate, India or Thailand?")
        self.assertEqual(parsed.measure_reading, "rate")
        self.assertEqual(parsed.unit, DEATHS_PER_100K)

    def test_per_100000_is_also_a_rate(self):
        parsed = parse("Compare road deaths per 100,000 people in India and Thailand")
        self.assertEqual(parsed.unit, DEATHS_PER_100K)

    def test_an_unstated_measure_stays_unstated(self):
        parsed = parse("Compare India and Thailand on road traffic injury")
        self.assertEqual(parsed.measure_reading, "unspecified")
        self.assertIsNone(parsed.unit)


class Geography(unittest.TestCase):
    def test_a_state_never_becomes_its_country(self):
        parsed = parse("How did road deaths in Maharashtra compare to Thailand?")
        self.assertEqual(parsed.level, "subnational")
        self.assertIn("maharashtra", parsed.subnational)
        self.assertNotIn("IND", parsed.to_request()["countries"] or ["IND"])
        self.assertTrue(any("Maharashtra" in limit for limit in parsed.limits))

    def test_a_city_is_also_subnational(self):
        self.assertEqual(parse("Compare road deaths in Bangkok and India").level, "subnational")

    def test_two_countries_resolve(self):
        parsed = parse("Compare the road death rate in India and Thailand")
        self.assertEqual(parsed.level, "country")
        self.assertEqual(parsed.countries, ["IND", "THA"])

    def test_one_country_is_not_a_comparison(self):
        parsed = parse("What was the road death rate in India?")
        self.assertFalse(parsed.resolved)
        self.assertEqual(parsed.unresolved_reason, "need_exactly_two_countries")

    def test_indiana_does_not_match_india(self):
        parsed = parse("Compare the road death rate in Indiana and Thailand")
        self.assertEqual(parsed.countries, ["THA"])


class Operation(unittest.TestCase):
    def test_causal_phrasing_is_recognised_as_causal(self):
        parsed = parse("Did speed limits reduce deaths?")
        self.assertEqual(parsed.operation, "attribute_effect")
        self.assertTrue(parsed.resolved, "a causal question must reach the policy to be refused")
        self.assertTrue(any("causal" in limit for limit in parsed.limits))

    def test_effect_of_is_causal(self):
        self.assertEqual(parse("What is the effect of helmet laws in Thailand and India?").operation,
                         "attribute_effect")

    def test_asking_which_roads_is_a_location_question(self):
        parsed = parse("Which roads in Maharashtra need a lower speed limit?")
        self.assertEqual(parsed.operation, "identify_locations")
        self.assertTrue(parsed.resolved)

    def test_nonsense_is_not_forced_into_a_request(self):
        parsed = parse("hello there")
        self.assertFalse(parsed.resolved)
        self.assertIsNone(parsed.to_request()["code"])


class Period(unittest.TestCase):
    def test_a_named_year_is_strict(self):
        self.assertEqual(parse("Compare road death rates in India and Thailand in 2015").year, 2015)

    def test_no_year_means_latest_common(self):
        self.assertEqual(parse("Compare road death rates in India and Thailand").year, "latest_common")

    def test_latest_is_latest_common(self):
        self.assertEqual(parse("What is the latest road death rate in India and Thailand?").year,
                         "latest_common")


if __name__ == "__main__":
    unittest.main()
