"""End-to-end checks over a temporary database and temporary snapshot root.

Nothing here touches the network or the repository's real snapshots. Each test
builds its own data through the same normalization path the refresh uses, so a
change that breaks the pipeline breaks these too.
"""
from __future__ import annotations

import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pipeline import db, normalize, refresh, service, snapshot as snap, wdi_api
from pipeline.units import DEATHS_COUNT, DEATHS_PER_100K, POP, RATE

META = {
    RATE: {
        "id": RATE,
        "name": "Mortality caused by road traffic injury (per 100,000 population)",
        "unit": "",
        "source": {"id": "2", "value": "World Development Indicators"},
        "sourceNote": "Estimated road traffic fatal injury deaths per 100,000 population.",
        "sourceOrganization": "World Health Organization",
        "topics": [{"id": "8", "value": "Health "}],
    },
    POP: {
        "id": POP, "name": "Population, total", "unit": "",
        "source": {"id": "2", "value": "World Development Indicators"},
        "sourceNote": "Total population counts all residents.",
        "sourceOrganization": "United Nations Population Division",
        "topics": [{"id": "8", "value": "Health "}],
    },
}


def obs(code, iso3, year, value, status="", footnote=""):
    return {
        "indicator": {"id": code, "value": META[code]["name"]},
        "country": {"id": iso3[:2], "value": "India" if iso3 == "IND" else "Thailand"},
        "countryiso3code": iso3, "date": str(year), "value": value,
        "unit": "", "obs_status": status, "decimal": 1, "footnote": footnote,
    }


# India reports every year. Thailand is missing 2021, flagged in 2020 and zero
# in 2019, so the eligible-year rule has something to actually decide.
SERIES = [
    obs(RATE, "IND", 2018, 15.5), obs(RATE, "THA", 2018, 32.3),
    obs(RATE, "IND", 2019, 15.6), obs(RATE, "THA", 2019, 0.0),
    obs(RATE, "IND", 2020, 14.8), obs(RATE, "THA", 2020, 31.4, status="E"),
    obs(RATE, "IND", 2021, 14.4), obs(RATE, "THA", 2021, None),
    obs(POP, "IND", 2019, 1.4e9), obs(POP, "THA", 2019, 7.0e7),
]


def build_db(path: Path, snapshot_id="S1", mode="real", series=None, period=(2018, 2021)) -> None:
    conn = db.connect(path)
    db.init(conn)
    db.clear_snapshot(conn, snapshot_id)
    db.insert_snapshot(conn, {
        "snapshot_id": snapshot_id, "mode": mode, "source_id": "2",
        "retrieved_utc": "2026-12-24T00:00:00Z", "upstream_lastupdated": "2026-12-16",
        "pipeline_version": "0.1.0", "metadata_version": "wdi-v2-source2",
        "ruleset_version": "policy-2026-12-23",
        "period_start": period[0], "period_end": period[1],
    })
    rows = SERIES if series is None else series
    issues = []
    for code in (RATE, POP):
        indicator, meta_issues = normalize.normalize_indicator(snapshot_id, code, [META[code]])
        observations, obs_issues = normalize.normalize_observations(
            snapshot_id, code, [r for r in rows if r["indicator"]["id"] == code],
            ("IND", "THA"), period,
        )
        db.insert_indicator(conn, indicator)
        db.insert_observations(conn, observations)
        issues.extend(meta_issues + obs_issues)
    db.insert_quality_issues(conn, issues)
    conn.commit()
    conn.close()


class TempDb(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = self.dir / "test.sqlite"
        build_db(self.path)
        self.conn = db.connect(self.path)
        self.addCleanup(self.conn.close)

    def assess(self, **kw):
        request = {
            "operation": "compare", "code": RATE, "level": "country",
            "unit": DEATHS_PER_100K, "countries": ["IND", "THA"], "year": "latest_common",
        }
        request.update(kw)
        return service.assess(self.conn, "S1", request=request)


class SqlAgreesWithPolicy(TempDb):
    def test_latest_common_year_matches_the_decision(self):
        assessment = self.assess()
        self.assertEqual(assessment["status"], "READY")
        self.assertEqual(assessment["year"], 2019)
        self.assertEqual(assessment["sql_latest_common_year"], 2019)

    def test_sql_eligibility_excludes_flagged_and_missing(self):
        years = db.eligible_years(self.conn, "S1", RATE, ["IND", "THA"])
        self.assertEqual(years, [2018, 2019])  # 2020 flagged, 2021 missing

    def test_a_zero_counts_as_a_value(self):
        assessment = self.assess(year=2019)
        values = {e["country"]: e["value"] for e in assessment["evidence"]}
        self.assertEqual(values["THA"], 0.0)
        self.assertEqual(assessment["status"], "READY")

    def test_both_values_are_returned_for_a_tie(self):
        tied = [r for r in SERIES if not (r["indicator"]["id"] == RATE and r["date"] == "2018")]
        tied += [obs(RATE, "IND", 2018, 20.0), obs(RATE, "THA", 2018, 20.0)]
        build_db(self.path, series=tied)
        conn = db.connect(self.path)
        self.addCleanup(conn.close)
        assessment = service.assess(conn, "S1", request={
            "operation": "compare", "code": RATE, "level": "country",
            "unit": DEATHS_PER_100K, "countries": ["IND", "THA"], "year": 2018,
        })
        self.assertEqual(len(assessment["evidence"]), 2)
        self.assertFalse(assessment["comparison"]["ranked"])
        self.assertEqual(assessment["comparison"]["reason"], "within_reported_precision")

    def test_a_difference_below_reported_precision_is_not_ranked(self):
        close = [r for r in SERIES if not (r["indicator"]["id"] == RATE and r["date"] == "2018")]
        close += [obs(RATE, "IND", 2018, 20.1), obs(RATE, "THA", 2018, 20.14)]
        build_db(self.path, series=close)
        conn = db.connect(self.path)
        self.addCleanup(conn.close)
        assessment = service.assess(conn, "S1", request={
            "operation": "compare", "code": RATE, "level": "country",
            "unit": DEATHS_PER_100K, "countries": ["IND", "THA"], "year": 2018,
        })
        self.assertFalse(assessment["comparison"]["ranked"])


class YearConsent(TempDb):
    def test_a_named_year_without_both_values_is_not_backfilled(self):
        assessment = self.assess(year=2021)
        self.assertEqual(assessment["status"], "CLARIFY")
        self.assertEqual(assessment["reason"], "year_unavailable")
        self.assertEqual(assessment["offered_year"], 2019)
        self.assertNotIn("evidence", assessment)

    def test_a_flagged_year_is_also_unavailable(self):
        self.assertEqual(self.assess(year=2020)["reason"], "year_unavailable")

    def test_coverage_distinguishes_missing_flagged_and_present(self):
        grid = self.assess()["coverage"]["grid"]["THA"]
        self.assertEqual(grid["2021"]["state"], "missing")
        self.assertEqual(grid["2020"]["state"], "flagged")
        self.assertEqual(grid["2019"]["state"], "present")
        self.assertEqual(grid["2019"]["value"], 0.0)


class MeasureCorrection(TempDb):
    def test_a_count_request_clarifies_and_shows_no_number(self):
        assessment = self.assess(unit=DEATHS_COUNT)
        self.assertEqual(assessment["reason"], "confirm_measure")
        self.assertNotIn("evidence", assessment)
        self.assertEqual(assessment["offered_unit"], DEATHS_PER_100K)
        self.assertIn("Multiplying", assessment["keep_original"]["not_offered"])

    def test_the_offered_alternative_resolves(self):
        assessment = self.assess(unit=DEATHS_COUNT)
        corrected = service.assess(
            self.conn, "S1", request=assessment["alternatives"][0]["request"]
        )
        self.assertEqual(corrected["status"], "READY")

    def test_population_is_never_a_road_death_count(self):
        assessment = service.assess(self.conn, "S1", request={
            "operation": "compare", "code": POP, "level": "country",
            "unit": DEATHS_COUNT, "countries": ["IND", "THA"], "year": 2019,
        })
        self.assertEqual(assessment["reason"], "confirm_measure")
        self.assertEqual(assessment["offered_unit"], "persons")


class EvidenceExport(TempDb):
    QUESTION = "Which country had more road traffic deaths, India or Thailand?"

    def test_a_ready_export_carries_everything_needed_to_recheck_it(self):
        export = service.evidence_export(self.assess())
        self.assertEqual(export["export_kind"], "citation_evidence")
        self.assertTrue(export["quotable"])
        for key in ("original_request", "normalized_request", "status", "values", "caveats",
                    "indicator", "snapshot", "ruleset_version", "period_searched",
                    "citation", "data_credit", "references"):
            self.assertIn(key, export)
        self.assertEqual(len(export["values"]), 2)
        for value in export["values"]:
            self.assertTrue(value["ref"].startswith("wdi:"))
            self.assertIn("api.worldbank.org", value["source_url"])
        self.assertEqual(export["indicator"]["unit_origin"], "reviewed_definition_map")
        self.assertIn("World Development Indicators", export["data_credit"])
        json.dumps(export)  # must be serialisable as written

    def test_a_refused_check_exports_as_a_diagnostic_not_a_claim(self):
        export = service.evidence_export(self.assess(unit=DEATHS_COUNT))
        self.assertEqual(export["export_kind"], "diagnostic_record")
        self.assertFalse(export["quotable"])
        self.assertIsNone(export["citation"])
        self.assertIn("not a statement about the world", export["not_a_published_claim"])
        self.assertEqual(export["values"], [])

    def test_the_export_shows_the_original_reading_beside_the_corrected_one(self):
        first = service.assess(self.conn, "S1", question=self.QUESTION)
        self.assertEqual(first["reason"], "confirm_measure")
        corrected = service.assess(
            self.conn, "S1",
            request=first["alternatives"][0]["request"], question=self.QUESTION,
        )
        corrected["revisions"] = [
            {"field": "unit", "from": DEATHS_COUNT, "to": DEATHS_PER_100K, "chosen_by": "user"}
        ]
        export = service.evidence_export(corrected)
        self.assertEqual(export["original_request"]["question"], self.QUESTION)
        self.assertEqual(export["original_request"]["parsed"]["unit"], DEATHS_COUNT)
        self.assertEqual(export["normalized_request"]["unit"], DEATHS_PER_100K)
        self.assertEqual(export["revisions"][0]["from"], DEATHS_COUNT)
        self.assertTrue(export["quotable"])

    def test_revisions_are_recorded_in_the_export(self):
        assessment = self.assess()
        assessment["revisions"] = [{"field": "unit", "from": "deaths", "to": DEATHS_PER_100K}]
        self.assertEqual(service.evidence_export(assessment)["revisions"][0]["to"], DEATHS_PER_100K)

    def test_every_exported_ref_resolves_to_a_row(self):
        for value in service.evidence_export(self.assess())["values"]:
            self.assertIsNotNone(db.resolve_ref(self.conn, value["ref"]))


class FixtureGuard(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = self.dir / "fixture.sqlite"
        build_db(self.path, mode="fixture")
        self.conn = db.connect(self.path)
        self.addCleanup(self.conn.close)

    def test_synthetic_data_cannot_produce_a_quotable_sentence(self):
        assessment = service.assess(self.conn, "S1", request={
            "operation": "compare", "code": RATE, "level": "country",
            "unit": DEATHS_PER_100K, "countries": ["IND", "THA"], "year": "latest_common",
        })
        self.assertEqual(assessment["status"], "READY")
        self.assertIsNone(assessment["citation"])
        self.assertFalse(assessment["quotable"])
        export = service.evidence_export(assessment)
        self.assertEqual(export["export_kind"], "diagnostic_record")


class Idempotence(unittest.TestCase):
    def test_loading_the_same_snapshot_twice_changes_nothing(self):
        directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, directory, True)
        path = directory / "idem.sqlite"
        build_db(path)
        conn = db.connect(path)
        before = conn.execute("SELECT COUNT(*) FROM observation").fetchone()[0]
        conn.close()

        build_db(path)
        conn = db.connect(path)
        self.addCleanup(conn.close)
        after = conn.execute("SELECT COUNT(*) FROM observation").fetchone()[0]
        self.assertEqual(before, after)
        issues_after = conn.execute("SELECT COUNT(*) FROM quality_issue").fetchone()[0]
        self.assertGreater(issues_after, 0)
        self.assertEqual(
            issues_after,
            conn.execute("SELECT COUNT(*) FROM quality_issue WHERE snapshot_id='S1'").fetchone()[0],
        )


class RequestValidation(unittest.TestCase):
    """The whitelist both the HTTP API and the MCP server validate against."""

    def valid(self, **kw):
        request = {"operation": "compare", "code": RATE, "level": "country",
                   "unit": DEATHS_PER_100K, "countries": ["IND", "THA"], "year": 2019}
        request.update(kw)
        return request

    def test_a_valid_request_passes_unchanged(self):
        from pipeline.serve import clean_request
        self.assertEqual(clean_request(self.valid())["year"], 2019)

    def test_each_field_is_checked(self):
        from pipeline.serve import ApiError, clean_request
        for kw in (
            {"code": "NY.GDP.MKTP.CD"},
            {"countries": ["IND", "USA"]},
            {"countries": "IND"},
            {"unit": "furlongs"},
            {"operation": "drop_table"},
            {"level": "planet"},
            {"year": "2019; DROP TABLE observation"},
            {"year": 12},
            {"year": True},
        ):
            with self.subTest(**kw), self.assertRaises(ApiError):
                clean_request(self.valid(**kw))

    def test_a_non_object_request_is_refused(self):
        from pipeline.serve import ApiError, clean_request
        with self.assertRaises(ApiError):
            clean_request("give me everything")

    def test_snapshot_ids_are_constrained(self):
        from pipeline.serve import ApiError, clean_snapshot_id
        for bad in ("../../secrets", "a" * 100, 7, "snap;rm -rf"):
            with self.subTest(bad=bad), self.assertRaises(ApiError):
                clean_snapshot_id(bad)


class SnapshotSurvivesAFailedRefresh(unittest.TestCase):
    """A broken fetch must leave the last good snapshot in place and current."""

    def setUp(self):
        # refresh_real reports progress on stdout. Swallow it so a failing
        # assertion is the only thing a test run prints.
        quiet = contextlib.redirect_stdout(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        patches = {
            "SNAPSHOT_ROOT": self.root,
            "STAGING": self.root / "_staging",
            "CURRENT_POINTER": self.root / "CURRENT",
        }
        for name, value in patches.items():
            patcher = mock.patch.object(snap, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        good = self.root / "wdi-good"
        good.mkdir()
        (good / "manifest.json").write_text(json.dumps({
            "snapshot_id": "wdi-good", "mode": "real", "source_id": "2",
            "retrieved_utc": "2026-12-01T00:00:00Z", "upstream_lastupdated": "2026-11-20",
            "pipeline_version": "0.1.0", "metadata_version": "wdi-v2-source2",
            "ruleset_version": "policy-2026-12-23", "period": [2000, 2026], "files": [],
        }), encoding="utf-8")
        (self.root / "CURRENT").write_text("wdi-good\n", encoding="utf-8")

    def test_a_network_failure_does_not_replace_the_good_snapshot(self):
        with mock.patch.object(wdi_api, "_read", side_effect=wdi_api.FetchError("offline")):
            with self.assertRaises(wdi_api.FetchError):
                refresh.refresh_real()
        self.assertEqual(snap.current_snapshot_id(), "wdi-good")
        self.assertEqual(snap.list_snapshots(), ["wdi-good"])

    def test_an_api_error_object_does_not_replace_the_good_snapshot(self):
        payload = [{"message": [{"id": "120", "key": "Invalid value", "value": "bad"}]}]
        with mock.patch.object(wdi_api, "_read", return_value=payload):
            with self.assertRaises(wdi_api.UpstreamMessage):
                refresh.refresh_real()
        self.assertEqual(snap.current_snapshot_id(), "wdi-good")

    def test_a_truncated_page_does_not_replace_the_good_snapshot(self):
        payload = [{"page": 1, "pages": 1, "total": 52, "lastupdated": "2026-12-16"}, [{"a": 1}]]
        with mock.patch.object(wdi_api, "_read", return_value=payload):
            with self.assertRaises(wdi_api.FetchError):
                refresh.refresh_real()
        self.assertEqual(snap.current_snapshot_id(), "wdi-good")

    def test_mixed_upstream_releases_are_refused(self):
        def alternating(url):
            stamp = "2026-12-16" if "SH.STA" in url else "2026-10-01"
            rows = [META[RATE]] if "indicator/" in url and "country" not in url else []
            return [{"page": 1, "pages": 1, "total": len(rows), "lastupdated": stamp}, rows]

        with mock.patch.object(wdi_api, "_read", side_effect=alternating):
            with self.assertRaises(wdi_api.FetchError) as caught:
                refresh.refresh_real()
        self.assertIn("mix upstream releases", str(caught.exception))
        self.assertEqual(snap.current_snapshot_id(), "wdi-good")

    def test_revert_moves_current_without_deleting_anything(self):
        older = self.root / "wdi-older"
        older.mkdir()
        shutil.copy(self.root / "wdi-good" / "manifest.json", older / "manifest.json")
        snap.revert_to("wdi-older")
        self.assertEqual(snap.current_snapshot_id(), "wdi-older")
        self.assertIn("wdi-good", snap.list_snapshots())


if __name__ == "__main__":
    unittest.main()
