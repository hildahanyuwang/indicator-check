"""Bounded HTTP access to the World Bank Indicators API v2 (WDI, source 2).

This module only retrieves bytes and checks that the envelope is the shape the
API documents. It does not normalize, interpret or score anything: a caller that
wants typed records uses `normalize`. Keeping the two apart means the snapshot on
disk is the bytes the API actually returned, not a reconstruction of them.

Three properties matter here and are easy to lose:

* The API answers with HTTP 200 and a ``{"message": [...]}`` body when a code or
  country is wrong, so the status line proves nothing on its own.
* The payload is a two-element envelope, ``[header, rows]``. A caller that
  indexes ``[1]`` without checking the header silently reads a truncated page.
* ``per_page`` defaults low enough that a plain request drops observations.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Iterable

API_HOST = "api.worldbank.org"
API_ROOT = f"https://{API_HOST}/v2"

# WDI. Other sources use different series IDs and release cycles, so a snapshot
# must not mix them. Data360 IDs are not interchangeable with these.
SOURCE_ID = "2"

# Everything this prototype is allowed to ask for. The allowlist is a guard, not
# a convenience: an injected or mistyped code cannot turn into an outbound
# request for something the policy has never reviewed a unit for.
ALLOWED_INDICATORS = ("SH.STA.TRAF.P5", "SP.POP.TOTL")
ALLOWED_COUNTRIES = ("IND", "THA")

DEFAULT_PERIOD = (2000, 2026)
TIMEOUT_SECONDS = 30
MAX_ATTEMPTS = 3
BACKOFF_SECONDS = 1.5
PER_PAGE = 500
MAX_PAGES = 50
USER_AGENT = "indicator-check/0.1 (public WDI prototype; contact: repository owner)"


class FetchError(RuntimeError):
    """Upstream could not be read, or answered with something unusable."""


class UpstreamMessage(FetchError):
    """HTTP 200 carrying the API's own error object."""


@dataclass
class Fetched:
    """One logical query: its URL list, its header and its concatenated rows."""

    kind: str
    key: str
    urls: list[str]
    header: dict[str, Any]
    rows: list[dict[str, Any]]
    raw_pages: list[Any] = field(default_factory=list)

    @property
    def upstream_lastupdated(self) -> str | None:
        value = self.header.get("lastupdated")
        return str(value) if value else None


def _build_url(path: str, **params: Any) -> str:
    query = {"format": "json", "source": SOURCE_ID, **params}
    return f"{API_ROOT}/{path}?" + urllib.parse.urlencode(query)


def _assert_allowlisted(url: str) -> None:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.hostname != API_HOST:
        raise FetchError(f"blocked by domain allowlist: {url!r}")


def _read(url: str) -> Any:
    """GET one URL with retries for transient failures only."""
    _assert_allowlisted(url)
    last: Exception | None = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                body = response.read()
            return json.loads(body.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            last = exc
            # 4xx is a request we got wrong; repeating it will not help.
            if exc.code < 500:
                raise FetchError(f"HTTP {exc.code} for {url}") from exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            last = exc
        if attempt < MAX_ATTEMPTS:
            time.sleep(BACKOFF_SECONDS * attempt)
    raise FetchError(f"giving up after {MAX_ATTEMPTS} attempts: {url} ({last})")


def parse_envelope(payload: Any, url: str) -> tuple[dict[str, Any], list[Any]]:
    """Split ``[header, rows]`` after proving it is that, and not an error."""
    if isinstance(payload, dict) and "message" in payload:
        raise UpstreamMessage(f"API error object for {url}: {payload['message']}")
    if isinstance(payload, list) and payload and isinstance(payload[0], dict) and "message" in payload[0]:
        raise UpstreamMessage(f"API error object for {url}: {payload[0]['message']}")
    if not (isinstance(payload, list) and len(payload) == 2):
        raise FetchError(f"unexpected envelope for {url}: {type(payload).__name__}")
    header, rows = payload
    if not isinstance(header, dict) or "total" not in header:
        raise FetchError(f"missing pagination header for {url}")
    if rows is None:
        rows = []
    if not isinstance(rows, list):
        raise FetchError(f"rows are not a list for {url}")
    return header, rows


def _paged(path: str, kind: str, key: str, **params: Any) -> Fetched:
    """Walk every page the header advertises and verify the count on the way out."""
    urls: list[str] = []
    rows: list[dict[str, Any]] = []
    raw_pages: list[Any] = []
    header: dict[str, Any] = {}
    page = 1
    while page <= MAX_PAGES:
        url = _build_url(path, per_page=PER_PAGE, page=page, **params)
        payload = _read(url)
        page_header, page_rows = parse_envelope(payload, url)
        urls.append(url)
        raw_pages.append(payload)
        if page == 1:
            header = dict(page_header)
        elif str(page_header.get("lastupdated")) != str(header.get("lastupdated")):
            # Upstream republished between pages; the pages no longer describe
            # one release and must not be stitched into a single snapshot.
            raise FetchError(f"upstream release changed mid-pagination at {url}")
        rows.extend(page_rows)
        total_pages = int(page_header.get("pages") or 1)
        if page >= total_pages:
            break
        page += 1
    else:
        raise FetchError(f"pagination exceeded {MAX_PAGES} pages for {path}")

    expected = int(header.get("total") or 0)
    if expected != len(rows):
        raise FetchError(f"truncated result for {path}: header said {expected}, got {len(rows)}")
    header["pages_read"] = len(urls)
    return Fetched(kind=kind, key=key, urls=urls, header=header, rows=rows, raw_pages=raw_pages)


def fetch_indicator_metadata(code: str) -> Fetched:
    if code not in ALLOWED_INDICATORS:
        raise FetchError(f"indicator not allowlisted: {code!r}")
    return _paged(f"indicator/{code}", kind="indicator", key=code)


def fetch_observations(
    code: str,
    countries: Iterable[str] = ALLOWED_COUNTRIES,
    period: tuple[int, int] = DEFAULT_PERIOD,
) -> Fetched:
    if code not in ALLOWED_INDICATORS:
        raise FetchError(f"indicator not allowlisted: {code!r}")
    wanted = list(countries)
    unknown = [c for c in wanted if c not in ALLOWED_COUNTRIES]
    if unknown:
        raise FetchError(f"country not allowlisted: {unknown!r}")
    start, end = period
    return _paged(
        f"country/{';'.join(wanted)}/indicator/{code}",
        kind="observations",
        key=code,
        date=f"{start}:{end}",
        footnote="y",
    )


def fetch_country_metadata(iso3: str) -> Fetched:
    """Country concept metadata. Used for caveats, never to invent a caveat's absence."""
    if iso3 not in ALLOWED_COUNTRIES:
        raise FetchError(f"country not allowlisted: {iso3!r}")
    return _paged(f"country/{iso3}", kind="country", key=iso3)
