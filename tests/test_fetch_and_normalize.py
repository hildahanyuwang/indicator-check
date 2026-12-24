"""Envelope parsing, the allowlist, and what normalization refuses to smooth over.

No network. Every payload here is a hand-written copy of a shape the real API
produced during development, including the ones that arrive with HTTP 200.
"""
from __future__ import annotations

import unittest

from pipeline import normalize, wdi_api
from pipeline.normalize import FOOTNOTE_ABSENT, FOOTNOTE_PRESENT, FOOTNOTE_UNKNOWN
from pipeline.units import DEATHS_PER_100K, RATE

COUNTRIES = ("IND", "THA")
PERIOD = (2000, 2026)

META_ROWS = [{
    "id": RATE,
    "name": "Mortality caused by road traffic injury (per 100,000 population)",
    "unit": "",
    "source": {"id": "2", "value": "World Development Indicators"},
    "sourceNote": "Estimated road traffic fatal injury deaths per 100,000 population.",
    "sourceOrganization": "World Health Organization",
    "topics": [{"id": "8", "value": "Health "}],
}]


def obs(iso3, year, value, **kw):
    row = {
        "indicator": {"id": RATE, "value": "Mortality caused by road traffic injury"},
        "country": {"id": iso3[:2], "value": "India" if iso3 == "IND" else "Thailand"},
        "countryiso3code": iso3, "date": str(year), "value": value,
        "unit": "", "obs_status": "", "decimal": 1, "footnote": "",
    }
    row.update(kw)
    return row


class Envelope(unittest.TestCase):
    def test_http_200_error_object_is_an_error(self):
        payload = [{"message": [{"id": "120", "key": "Invalid value",
                                 "value": "The provided parameter value is not valid"}]}]
        with self.assertRaises(wdi_api.UpstreamMessage):
            wdi_api.parse_envelope(payload, "<test>")

    def test_a_bare_error_dict_is_an_error(self):
        with self.assertRaises(wdi_api.UpstreamMessage):
            wdi_api.parse_envelope({"message": [{"id": "120"}]}, "<test>")

    def test_a_header_without_pagination_is_rejected(self):
        with self.assertRaises(wdi_api.FetchError):
            wdi_api.parse_envelope([{"sourceid": "2"}, []], "<test>")

    def test_a_one_part_payload_is_rejected(self):
        with self.assertRaises(wdi_api.FetchError):
            wdi_api.parse_envelope([{"page": 1, "total": 0}], "<test>")

    def test_null_rows_read_as_empty(self):
        header, rows = wdi_api.parse_envelope([{"page": 1, "total": 0}, None], "<test>")
        self.assertEqual(rows, [])

    def test_a_good_envelope_splits(self):
        header, rows = wdi_api.parse_envelope(
            [{"page": 1, "pages": 1, "total": 1, "lastupdated": "2026-12-16"}, [{"a": 1}]], "<test>"
        )
        self.assertEqual(header["lastupdated"], "2026-12-16")
        self.assertEqual(rows, [{"a": 1}])


class Allowlist(unittest.TestCase):
    def test_an_unlisted_indicator_is_refused(self):
        with self.assertRaises(wdi_api.FetchError):
            wdi_api.fetch_indicator_metadata("NY.GDP.MKTP.CD")

    def test_an_unlisted_country_is_refused(self):
        with self.assertRaises(wdi_api.FetchError):
            wdi_api.fetch_observations(RATE, countries=["IND", "USA"])

    def test_another_host_is_refused(self):
        with self.assertRaises(wdi_api.FetchError):
            wdi_api._read("https://example.com/v2/indicator/SH.STA.TRAF.P5")

    def test_plain_http_is_refused(self):
        with self.assertRaises(wdi_api.FetchError):
            wdi_api._read("http://api.worldbank.org/v2/indicator/SH.STA.TRAF.P5")


class IndicatorMetadata(unittest.TestCase):
    def test_the_unit_is_supplied_and_its_origin_recorded(self):
        indicator, issues = normalize.normalize_indicator("S1", RATE, META_ROWS)
        self.assertEqual(indicator["unit_resolved"], DEATHS_PER_100K)
        self.assertEqual(indicator["unit_reported"], "")
        self.assertEqual(indicator["unit_origin"], "reviewed_definition_map")
        self.assertIn("unit_supplied_by_review", [i["kind"] for i in issues])

    def test_a_unit_conflict_blocks_rather_than_overwrites(self):
        rows = [{**META_ROWS[0], "unit": "number"}]
        _, issues = normalize.normalize_indicator("S1", RATE, rows)
        conflict = [i for i in issues if i["kind"] == "unit_conflict"]
        self.assertEqual(len(conflict), 1)
        self.assertEqual(conflict[0]["severity"], "block")

    def test_a_changed_definition_changes_the_definition_id(self):
        first, _ = normalize.normalize_indicator("S1", RATE, META_ROWS)
        changed = [{**META_ROWS[0], "sourceNote": "A revised definition."}]
        second, _ = normalize.normalize_indicator("S2", RATE, changed)
        self.assertNotEqual(first["definition_id"], second["definition_id"])

    def test_a_different_source_is_refused(self):
        rows = [{**META_ROWS[0], "source": {"id": "87", "value": "Something else"}}]
        with self.assertRaises(normalize.NormalizationError):
            normalize.normalize_indicator("S1", RATE, rows)

    def test_a_missing_series_is_refused(self):
        with self.assertRaises(normalize.NormalizationError):
            normalize.normalize_indicator("S1", RATE, [])


class Observations(unittest.TestCase):
    def normalize(self, rows, **kw):
        return normalize.normalize_observations("S1", RATE, rows, COUNTRIES, PERIOD, **kw)

    def test_the_three_letter_code_is_the_key(self):
        rows, _ = self.normalize([obs("IND", 2019, 15.6)])
        self.assertEqual(rows[0]["country_iso3"], "IND")
        self.assertEqual(rows[0]["ref"], "wdi:S1:SH.STA.TRAF.P5:IND:2019")

    def test_the_year_comes_from_the_payload(self):
        rows, _ = self.normalize([obs("IND", 2004, 15.6)])
        self.assertEqual(rows[0]["year"], 2004)

    def test_missing_and_zero_stay_different(self):
        rows, _ = self.normalize([obs("IND", 2019, None), obs("THA", 2019, 0.0)])
        values = {r["country_iso3"]: r["value"] for r in rows}
        self.assertIsNone(values["IND"])
        self.assertEqual(values["THA"], 0.0)

    def test_an_aggregate_row_is_dropped_not_counted(self):
        aggregate = obs("IND", 2019, 15.6)
        aggregate["countryiso3code"] = ""
        aggregate["country"] = {"id": "1W", "value": "World"}
        rows, issues = self.normalize([aggregate, obs("IND", 2019, 15.6), obs("THA", 2019, 32.2)])
        self.assertEqual(len(rows), 2)
        self.assertIn("non_country_row_dropped", [i["kind"] for i in issues])

    def test_a_flagged_observation_is_kept_and_recorded(self):
        rows, issues = self.normalize([obs("IND", 2019, 15.6, obs_status="E"), obs("THA", 2019, 32.2)])
        flagged = next(r for r in rows if r["country_iso3"] == "IND")
        self.assertEqual(flagged["obs_status"], "E")
        self.assertIn("flagged_observation", [i["kind"] for i in issues])

    def test_a_duplicate_country_year_is_reported(self):
        rows, issues = self.normalize([obs("IND", 2019, 15.6), obs("IND", 2019, 99.0), obs("THA", 2019, 32.2)])
        self.assertEqual(len([r for r in rows if r["country_iso3"] == "IND"]), 1)
        self.assertIn("duplicate_observation", [i["kind"] for i in issues])

    def test_a_row_from_the_wrong_series_blocks(self):
        wrong = obs("IND", 2019, 15.6)
        wrong["indicator"] = {"id": "SP.POP.TOTL", "value": "Population, total"}
        _, issues = self.normalize([wrong, obs("IND", 2019, 15.6), obs("THA", 2019, 32.2)])
        blocking = [i for i in issues if i["kind"] == "wrong_series_in_response"]
        self.assertEqual(blocking[0]["severity"], "block")

    def test_a_negative_rate_blocks(self):
        _, issues = self.normalize([obs("IND", 2019, -4.0), obs("THA", 2019, 32.2)])
        self.assertIn("negative_value", [i["kind"] for i in issues])

    def test_a_non_numeric_value_blocks(self):
        _, issues = self.normalize([obs("IND", 2019, "fifteen"), obs("THA", 2019, 32.2)])
        self.assertIn("non_numeric_value", [i["kind"] for i in issues])

    def test_an_unreadable_year_blocks(self):
        _, issues = self.normalize([obs("IND", "recent", 15.6), obs("THA", 2019, 32.2)])
        self.assertIn("unparsable_year", [i["kind"] for i in issues])

    def test_a_country_absent_from_the_response_blocks(self):
        _, issues = self.normalize([obs("IND", 2019, 15.6)])
        absent = [i for i in issues if i["kind"] == "country_absent_from_response"]
        self.assertEqual(absent[0]["severity"], "block")

    def test_footnote_state_distinguishes_absent_from_unknown(self):
        present, _ = self.normalize([obs("IND", 2019, 15.6, footnote="Definition differs."),
                                     obs("THA", 2019, 32.2)])
        states = {r["country_iso3"]: r["footnote_state"] for r in present}
        self.assertEqual(states["IND"], FOOTNOTE_PRESENT)
        self.assertEqual(states["THA"], FOOTNOTE_ABSENT)

        unknown, issues = self.normalize(
            [obs("IND", 2019, 15.6), obs("THA", 2019, 32.2)], footnotes_requested=False
        )
        self.assertTrue(all(r["footnote_state"] == FOOTNOTE_UNKNOWN for r in unknown))

    def test_a_year_outside_the_requested_period_is_recorded(self):
        _, issues = self.normalize([obs("IND", 1990, 15.6), obs("THA", 2019, 32.2)])
        self.assertIn("year_outside_requested_period", [i["kind"] for i in issues])


class Refs(unittest.TestCase):
    def test_a_ref_round_trips(self):
        ref = normalize.make_ref("S1", RATE, "IND", 2019)
        self.assertEqual(
            normalize.parse_ref(ref),
            {"snapshot_id": "S1", "code": RATE, "country_iso3": "IND", "year": 2019},
        )

    def test_a_malformed_ref_is_refused(self):
        with self.assertRaises(normalize.NormalizationError):
            normalize.parse_ref("not-a-ref")

    def test_the_observation_url_names_one_observation(self):
        url = normalize.observation_url(RATE, "IND", 2019)
        self.assertIn("country/IND/indicator/SH.STA.TRAF.P5", url)
        self.assertIn("date=2019", url)


if __name__ == "__main__":
    unittest.main()
