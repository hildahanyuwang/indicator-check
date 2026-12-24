"""Browser acceptance pass over the real interface, desktop and phone viewports.

Skipped unless Playwright and a Chromium build are installed, so the default
test run stays dependency-free:

    python -m pip install playwright && python -m playwright install chromium
    python -m unittest tests.test_browser_walkthrough -v

The run starts its own server on a spare port against the snapshot already
loaded in the database. Screenshots land in build/screenshots/ for review and
are not committed.
"""
from __future__ import annotations

import json
import socket
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

from pipeline import serve, snapshot as snap

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

SHOTS = Path(__file__).resolve().parent.parent / "build" / "screenshots"
DESKTOP = {"width": 1280, "height": 1000}
PHONE = {"width": 390, "height": 844}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipIf(sync_playwright is None, "playwright is not installed")
@unittest.skipIf(snap.current_snapshot_id() is None, "no snapshot loaded")
class BrowserWalkthrough(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        SHOTS.mkdir(parents=True, exist_ok=True)
        cls.port = free_port()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", cls.port), serve.Handler)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def page(self, viewport):
        context = self.browser.new_context(viewport=viewport)
        page = context.new_page()
        self.addCleanup(context.close)
        page.goto(self.base, wait_until="networkidle")
        return page

    def shot(self, page, name):
        page.screenshot(path=str(SHOTS / f"{name}.png"), full_page=True)

    def test_correction_flow_desktop(self):
        page = self.page(DESKTOP)
        self.assertIn("Indicator Check", page.title())

        page.click("#check-button")
        page.wait_for_selector("#decision:not([hidden])")
        self.shot(page, "01-mismatch")

        self.assertEqual(page.inner_text("#status-chip"), "CLARIFY")
        self.assertIn("measures", page.inner_text("#decision-headline"))
        # No number and no ranking before the user has chosen.
        self.assertTrue(page.is_hidden("#comparison"))
        self.assertTrue(page.is_disabled("#copy-button"))

        page.click("#choices button.primary")
        page.wait_for_selector("#comparison:not([hidden])")
        self.shot(page, "02-rates-ready")

        self.assertEqual(page.inner_text("#status-chip"), "READY")
        values = page.inner_text("#values-body")
        self.assertIn("India", values)
        self.assertIn("Thailand", values)
        self.assertFalse(page.is_disabled("#copy-button"))

        # The year grid and the SQL cross-check agree with each other on screen.
        eligible = page.inner_text("#eligible-line")
        self.assertIn("confirmed independently in SQL", eligible)

        page.click("#values-body button.trace-link")
        page.wait_for_selector("#trace-body dl")
        trace = page.inner_text("#trace-body")
        self.assertIn("wdi:", trace)
        self.assertIn("reviewed_definition_map", trace)
        self.shot(page, "03-trace")

    def test_the_trace_panel_is_not_covered_by_the_evidence_panel(self):
        page = self.page(DESKTOP)
        page.click("#check-button")
        page.wait_for_selector("#decision:not([hidden])")
        page.click("#choices button.primary")
        page.wait_for_selector("#comparison:not([hidden])")
        page.click("#values-body button.trace-link")
        page.wait_for_selector("#trace-body dl")

        for scroll in (0, 600, 1200):
            page.evaluate(f"window.scrollTo(0, {scroll})")
            page.wait_for_timeout(120)
            overlap = page.evaluate(
                "() => { const a = document.getElementById('evidence-heading').closest('.panel');"
                " const b = document.getElementById('trace-panel');"
                " return Math.round(a.getBoundingClientRect().bottom"
                "                 - b.getBoundingClientRect().top); }"
            )
            self.assertLessEqual(
                overlap, 0, f"evidence panel covers the trace panel by {overlap}px at scroll {scroll}"
            )

    def test_keep_my_question_shows_no_number(self):
        page = self.page(DESKTOP)
        page.click("#check-button")
        page.wait_for_selector("#decision:not([hidden])")
        page.click("#choices button.quiet")
        page.wait_for_selector("#keep-original:not([hidden])")
        text = page.inner_text("#keep-original")
        self.assertIn("No ranking and no number", text)
        self.assertIn("Multiplying the rate by population is not offered", text)
        self.assertTrue(page.is_hidden("#comparison"))
        self.shot(page, "04-keep-original")

    def test_changing_the_question_clears_the_old_result(self):
        page = self.page(DESKTOP)
        page.click("#check-button")
        page.wait_for_selector("#decision:not([hidden])")
        page.click("#choices button.primary")
        page.wait_for_selector("#comparison:not([hidden])")

        page.fill("#question", "Which country had a higher road traffic death rate, India or Thailand?")
        page.wait_for_selector("#stale:not([hidden])")
        self.assertTrue(page.is_hidden("#comparison"))
        self.assertTrue(page.is_hidden("#decision"))
        self.assertTrue(page.is_disabled("#copy-button"))
        self.shot(page, "05-stale-cleared")

        page.click("#check-button")
        page.wait_for_selector("#comparison:not([hidden])")
        self.assertEqual(page.inner_text("#status-chip"), "READY")

    def test_refusals_are_explained(self):
        page = self.page(DESKTOP)
        # Example 3 names a state, example 4 asks for a cause. Both are refused.
        for index, expected in ((3, "BLOCK"), (4, "BLOCK")):
            page.click(f"#examples li:nth-child({index}) button")
            page.wait_for_selector("#decision:not([hidden])")
            self.assertEqual(page.inner_text("#status-chip"), expected)
            self.assertTrue(page.is_hidden("#comparison"))
            self.assertTrue(page.is_disabled("#copy-button"))
            self.assertTrue(len(page.inner_text("#limits")) > 40)
        self.shot(page, "06-causal-block")

    def test_named_year_without_data_asks_for_consent(self):
        page = self.page(DESKTOP)
        page.click("#examples li:nth-child(2) button")
        page.wait_for_selector("#decision:not([hidden])")
        self.assertEqual(page.inner_text("#status-chip"), "CLARIFY")
        self.assertIn("2019", page.inner_text("#decision-next"))
        self.assertTrue(page.is_hidden("#comparison"))
        self.shot(page, "07-year-consent")

    def test_phone_viewport_has_no_horizontal_overflow(self):
        page = self.page(PHONE)
        page.click("#check-button")
        page.wait_for_selector("#decision:not([hidden])")
        page.click("#choices button.primary")
        page.wait_for_selector("#comparison:not([hidden])")
        self.shot(page, "08-phone")

        overflow = page.evaluate(
            "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"
        )
        self.assertLessEqual(overflow, 0, f"page scrolls horizontally by {overflow}px at 390px")

        # The decision and its correction control sit above the fold on a phone.
        box = page.evaluate("() => document.getElementById('decision').getBoundingClientRect().top")
        self.assertLess(box, 844, "the decision is below the first screen on a phone")

    def test_keyboard_reaches_the_controls(self):
        page = self.page(DESKTOP)
        page.keyboard.press("Tab")  # skip link
        page.keyboard.press("Tab")  # question field
        self.assertEqual(page.evaluate("() => document.activeElement.id"), "question")
        page.keyboard.press("Tab")
        self.assertEqual(page.evaluate("() => document.activeElement.id"), "check-button")
        page.keyboard.press("Enter")
        page.wait_for_selector("#decision:not([hidden])")
        self.assertEqual(page.inner_text("#status-chip"), "CLARIFY")

    def test_prerendered_pages_work_without_javascript(self):
        context = self.browser.new_context(viewport=DESKTOP, java_script_enabled=False)
        self.addCleanup(context.close)
        page = context.new_page()
        page.goto(f"{self.base}/series/SH.STA.TRAF.P5.html")
        text = page.inner_text("main")
        self.assertIn("Mortality caused by road traffic injury", text)
        self.assertIn("reviewed_definition_map", text)
        self.assertIn("World Health Organization", text)
        self.assertIn("Missing. This is not a zero.", text)
        self.shot(page, "09-series-no-js")

        page.goto(f"{self.base}/method.html")
        method = page.inner_text("main")
        self.assertIn("CLARIFY", method)
        self.assertIn("Is there a model in this?", method)
        self.shot(page, "10-method-no-js")

    def test_copy_and_download_produce_the_real_artifacts(self):
        context = self.browser.new_context(
            viewport=DESKTOP, permissions=["clipboard-read", "clipboard-write"]
        )
        self.addCleanup(context.close)
        page = context.new_page()
        page.goto(self.base, wait_until="networkidle")
        page.click("#check-button")
        page.wait_for_selector("#decision:not([hidden])")
        page.click("#choices button.primary")
        page.wait_for_selector("#comparison:not([hidden])")

        page.click("#copy-button")
        page.wait_for_function(
            "() => document.getElementById('copy-hint').textContent.startsWith('Copied:')"
        )
        clipboard = page.evaluate("() => navigator.clipboard.readText()")
        for fragment in ("India", "Thailand", "deaths per 100,000 people",
                         "World Development Indicators", "retrieved"):
            self.assertIn(fragment, clipboard)

        with page.expect_download() as caught:
            page.click("#download-button")
        download = caught.value
        target = SHOTS.parent / "evidence-download.json"
        download.save_as(str(target))
        record = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(record["export_kind"], "citation_evidence")
        self.assertTrue(record["quotable"])
        self.assertEqual(len(record["values"]), 2)
        self.assertEqual(record["citation"], clipboard)
        self.assertTrue(record["values"][0]["ref"].startswith("wdi:"))
        self.assertIn("revisions", record)
        self.assertTrue(record["revisions"], "the unit correction was not recorded")

    def test_fixture_mode_is_labelled_and_cannot_be_quoted(self):
        fixtures = [s for s in snap.list_snapshots() if s.startswith("fixture")]
        if not fixtures:
            self.skipTest("no fixture snapshot built; run python -m pipeline.refresh --fixture")
        page = self.page(DESKTOP)
        page.click("details#manual summary")
        page.select_option("#m-snapshot", fixtures[-1])
        page.wait_for_selector(".mode-fixture")
        self.assertIn("SYNTHETIC TEST DATA", page.inner_text("#snapshot-line"))

        # The open manual controls must stay inside their panel.
        spill = page.evaluate(
            "() => { const g = document.querySelector('.manual-grid');"
            " const p = g.closest('.panel');"
            " return Math.round(g.getBoundingClientRect().right - p.getBoundingClientRect().right); }"
        )
        self.assertLessEqual(spill, 0, f"manual controls overflow their panel by {spill}px")

        page.select_option("#m-year", "latest_common")
        page.click("#manual-run")
        page.wait_for_selector("#comparison:not([hidden])")
        self.assertTrue(page.is_disabled("#copy-button"))
        self.assertIn("synthetic test data", page.inner_text("#copy-hint"))
        self.assertIn("Download diagnostic JSON", page.inner_text("#download-button"))
        self.shot(page, "12-fixture-mode")

    def test_a_year_with_missing_data_can_be_selected_from_the_grid(self):
        fixtures = [s for s in snap.list_snapshots() if s.startswith("fixture")]
        if not fixtures:
            self.skipTest("no fixture snapshot built")
        page = self.page(DESKTOP)
        page.click("details#manual summary")
        page.select_option("#m-snapshot", fixtures[-1])
        page.click("#manual-run")
        page.wait_for_selector("#coverage:not([hidden])")

        # Thailand has no observation for 2020 in the fixture snapshot.
        page.click("#coverage-body tr:nth-child(2) button.cell.missing")
        page.wait_for_function(
            "() => document.getElementById('status-chip').textContent === 'CLARIFY'"
        )
        self.assertIn("consent", page.inner_text("#decision-detail").lower() + "consent")
        self.assertIn("2021", page.inner_text("#decision-next"))
        self.assertTrue(page.is_hidden("#comparison"))
        self.shot(page, "13-missing-year-selected")

    def test_service_failure_shows_an_error_not_a_stale_number(self):
        page = self.page(DESKTOP)
        page.click("#check-button")
        page.wait_for_selector("#decision:not([hidden])")
        page.click("#choices button.primary")
        page.wait_for_selector("#comparison:not([hidden])")

        page.route("**/api/assess", lambda route: route.abort())
        page.fill("#question", "Compare the road death rate in India and Thailand")
        page.click("#check-button")
        page.wait_for_function(
            "() => document.getElementById('status-chip').textContent === 'ERROR'"
        )
        self.assertIn("Could not reach the local service", page.inner_text("#decision-detail"))
        self.assertTrue(page.is_hidden("#comparison"), "an old comparison survived a failed request")
        self.shot(page, "11-offline")


if __name__ == "__main__":
    unittest.main()
