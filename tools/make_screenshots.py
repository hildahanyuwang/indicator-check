"""Regenerate the screenshots the README embeds.

    python -m pip install -r requirements-dev.txt
    python -m playwright install chromium
    python tools/make_screenshots.py

Starts its own server on a spare port against the snapshot currently loaded,
drives the real interface, and writes cropped 2x images to docs/screenshots/.
Cropped rather than full-page: a 2,500px tall capture is unreadable in a
README, and the point of each image is one moment in the check.

Run this after any change that alters the interface, so the images in the
repository keep matching what the code does.
"""
from __future__ import annotations

import socket
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from pipeline import serve, snapshot as snap  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sys.exit("Playwright is not installed. Run: python -m pip install -r requirements-dev.txt")

OUT = REPO / "docs" / "screenshots"
DESKTOP = {"width": 1280, "height": 1000}
PHONE = {"width": 390, "height": 844}
QUESTION = "Which country had more road traffic deaths, India or Thailand?"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def clip_over(page, selectors, pad=12):
    """A bounding box covering several elements, so one image shows one step.

    bounding_box() is viewport-relative while a full-page clip is document-
    relative, so the page is scrolled home first and the two agree.
    """
    page.evaluate("() => window.scrollTo(0, 0)")
    page.wait_for_timeout(120)
    boxes = [page.locator(s).bounding_box() for s in selectors]
    boxes = [b for b in boxes if b]
    left = min(b["x"] for b in boxes) - pad
    top = min(b["y"] for b in boxes) - pad
    right = max(b["x"] + b["width"] for b in boxes) + pad
    bottom = max(b["y"] + b["height"] for b in boxes) + pad
    return {"x": max(left, 0), "y": max(top, 0), "width": right - left, "height": bottom - top}


def shot(page, name, selectors=None, full=False):
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{name}.png"
    if selectors:
        # full_page so a panel taller than the viewport is captured whole.
        page.screenshot(path=str(path), clip=clip_over(page, selectors), full_page=True)
    else:
        page.screenshot(path=str(path), full_page=full)
    print(f"  {path.relative_to(REPO)}")


def main() -> int:
    if snap.current_snapshot_id() is None:
        sys.exit("No snapshot loaded. Run: python -m pipeline.refresh")

    port = free_port()
    httpd = ThreadingHTTPServer(("127.0.0.1", port), serve.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    print(f"Writing screenshots from snapshot {snap.current_snapshot_id()}")

    with sync_playwright() as pw:
        browser = pw.chromium.launch()

        desktop = browser.new_context(viewport=DESKTOP, device_scale_factor=2)
        page = desktop.new_page()
        page.goto(base, wait_until="networkidle")

        # 1. The mismatch, before any number exists.
        page.click("#check-button")
        page.wait_for_selector("#decision:not([hidden])")
        shot(page, "01-measure-mismatch", ["#decision"])

        # 2. Declining the correction still yields no figure.
        page.click("#choices button.quiet")
        page.wait_for_selector("#keep-original:not([hidden])")
        shot(page, "02-keep-my-question", ["#keep-original"])

        # 3. The corrected comparison, with the coverage grid under it.
        page.click("#choices button.primary")
        page.wait_for_selector("#comparison:not([hidden])")
        shot(page, "03-ready-comparison", ["#comparison", "#coverage"])

        # 4. One number traced back to its observation.
        page.click("#values-body button.trace-link")
        page.wait_for_selector("#trace-body dl")
        shot(page, "04-evidence-trace", ["#trace-panel"])

        # 5. A question the data cannot answer.
        page.click("#examples li:nth-child(3) button")
        page.wait_for_selector("#decision:not([hidden])")
        shot(page, "05-refusal", ["#decision"])
        desktop.close()

        # 6. The phone, where the decision has to stay near the top.
        mobile = browser.new_context(viewport=PHONE, device_scale_factor=2)
        page = mobile.new_page()
        page.goto(base, wait_until="networkidle")
        page.click("#check-button")
        page.wait_for_selector("#decision:not([hidden])")
        page.click("#choices button.primary")
        page.wait_for_selector("#comparison:not([hidden])")
        page.evaluate("() => document.getElementById('decision').scrollIntoView({block:'start'})")
        page.wait_for_timeout(200)
        shot(page, "06-phone")
        mobile.close()

        browser.close()

    httpd.shutdown()
    httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
