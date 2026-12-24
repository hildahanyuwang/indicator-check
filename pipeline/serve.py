"""A localhost server for the interface, using the same Python rules as everything else.

    python -m pipeline.serve            then open http://127.0.0.1:8765

The browser holds no copy of the decision rules. It posts a question or a
request and renders what came back, so the page, the MCP server and the
evidence file cannot drift apart: there is only one implementation to drift
from.

Deliberate limits, because this runs on a laptop and serves public data only:

* binds 127.0.0.1, never 0.0.0.0
* no shell, no filesystem traversal, no caller-supplied SQL or URLs
* request fields are whitelisted and type-checked before reaching the policy
* questions are not logged or written anywhere; the access log is silenced
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from . import db, service, snapshot as snap
from .intent import search_indicators
from .units import DEATHS_COUNT, DEATHS_PER_100K, PERSONS, POP, RATE

WEB_ROOT = Path(__file__).resolve().parent.parent / "web"
MAX_BODY = 16 * 1024
ALLOWED_UNITS = {DEATHS_PER_100K, PERSONS, DEATHS_COUNT, None}
ALLOWED_CODES = {RATE, POP}
ALLOWED_COUNTRIES = {"IND", "THA"}
ALLOWED_OPERATIONS = {"compare", "attribute_effect", "identify_locations"}
ALLOWED_LEVELS = {"country", "subnational", "unknown"}

EXAMPLES = [
    {
        "id": "totals",
        "label": "Which country had more road traffic deaths, India or Thailand?",
        "note": "The phrasing asks for a count. The series reports a rate.",
    },
    {
        "id": "strict_year",
        "label": "Which country had a higher road traffic death rate in 2023, India or Thailand?",
        "note": "A named year the data does not cover.",
    },
    {
        "id": "subnational",
        "label": "Which roads in Maharashtra need a lower speed limit?",
        "note": "Asks for a place a national series cannot identify.",
    },
    {
        "id": "causal",
        "label": "Did speed limits reduce deaths?",
        "note": "Asks for a cause these estimates cannot establish.",
    },
]


class ApiError(ValueError):
    pass


def clean_request(raw: Any) -> dict[str, Any]:
    """Whitelist and type-check before anything reaches the policy."""
    if not isinstance(raw, dict):
        raise ApiError("request must be an object")
    operation = raw.get("operation")
    if operation not in ALLOWED_OPERATIONS:
        raise ApiError("unsupported operation")
    code = raw.get("code")
    if code not in ALLOWED_CODES:
        raise ApiError("unsupported indicator")
    level = raw.get("level")
    if level not in ALLOWED_LEVELS:
        raise ApiError("unsupported level")
    unit = raw.get("unit")
    if unit not in ALLOWED_UNITS:
        raise ApiError("unsupported unit")
    countries = raw.get("countries") or []
    if not isinstance(countries, list) or any(c not in ALLOWED_COUNTRIES for c in countries):
        raise ApiError("unsupported country")
    year = raw.get("year", "latest_common")
    if year != "latest_common":
        if not isinstance(year, int) or isinstance(year, bool) or not 1900 <= year <= 2100:
            raise ApiError("year must be latest_common or a four-digit year")
    return {
        "operation": operation, "code": code, "level": level, "unit": unit,
        "countries": [str(c) for c in countries], "year": year,
    }


def clean_snapshot_id(raw: Any) -> str:
    if raw in (None, ""):
        current = snap.current_snapshot_id()
        if not current:
            raise ApiError("no snapshot loaded")
        return current
    if not isinstance(raw, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", raw):
        raise ApiError("malformed snapshot id")
    if raw not in snap.list_snapshots():
        raise ApiError("unknown snapshot")
    return raw


def handle_assess(conn, payload: dict[str, Any]) -> dict[str, Any]:
    snapshot_id = clean_snapshot_id(payload.get("snapshot_id"))
    question = payload.get("question")
    if question is not None:
        if not isinstance(question, str) or len(question) > 500:
            raise ApiError("question must be text under 500 characters")
    raw_request = payload.get("request")
    request = clean_request(raw_request) if raw_request else None
    if request is None and question is None:
        raise ApiError("send a question or a request")
    result = service.assess(conn, snapshot_id, request=request, question=question)
    revisions = payload.get("revisions")
    if isinstance(revisions, list):
        result["revisions"] = [
            {"from": str(r.get("from"))[:120], "to": str(r.get("to"))[:120],
             "field": str(r.get("field"))[:40], "chosen_by": "user"}
            for r in revisions[:20] if isinstance(r, dict)
        ]
    return result


def handle_bootstrap(conn) -> dict[str, Any]:
    snapshots = []
    for name in snap.list_snapshots():
        manifest = snap.load_manifest(name) or {}
        snapshots.append({
            "snapshot_id": name,
            "mode": manifest.get("mode"),
            "retrieved_utc": manifest.get("retrieved_utc"),
            "upstream_lastupdated": manifest.get("upstream_lastupdated"),
            "period": manifest.get("period"),
            "age_days": round(snap.age_days(manifest), 2) if manifest.get("retrieved_utc") else None,
            "notes": manifest.get("notes", []),
        })
    current = snap.current_snapshot_id()
    cat = service.catalogue(conn, current) if current else []
    return {
        "current_snapshot": current,
        "snapshots": snapshots,
        "catalogue": cat,
        "examples": EXAMPLES,
        "countries": [{"iso3": "IND", "name": "India"}, {"iso3": "THA", "name": "Thailand"}],
        "units": [
            {"id": DEATHS_PER_100K, "label": "deaths per 100,000 people", "held": True},
            {"id": DEATHS_COUNT, "label": "a count of deaths", "held": False},
            {"id": PERSONS, "label": "people", "held": True},
            {"id": None, "label": "not stated", "held": False},
        ],
        "quality_issues": db.quality_issues(conn, current) if current else [],
    }


def handle_ref(conn, ref: str) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9.:_-]{1,160}", ref):
        raise ApiError("malformed evidence ref")
    row = db.resolve_ref(conn, ref)
    if row is None:
        raise ApiError("unknown evidence ref")
    manifest = snap.load_manifest(row["snapshot_id"]) or {}
    return {
        "ref": ref,
        "observation": {
            k: row[k] for k in (
                "code", "country_iso3", "country_name", "year", "value", "unit_resolved",
                "unit_label", "obs_status", "footnote", "footnote_state", "source_url",
            )
        },
        "indicator": {
            k: row[k] for k in (
                "indicator_name", "source_note", "source_organization", "unit_origin",
                "unit_basis", "definition_id", "landing_url",
            )
        },
        "snapshot": {
            "snapshot_id": row["snapshot_id"], "mode": row["mode"],
            "retrieved_utc": row["retrieved_utc"],
            "upstream_lastupdated": row["upstream_lastupdated"],
            "source_id": row["source_id"],
        },
        "manifest": manifest,
        "transformations": [
            "Parsed from the two-part WDI API envelope; pages concatenated and the row count checked against the header total.",
            "countryiso3code read as the country key; the nested two-letter code is not used.",
            "date parsed as the observation year; retrieval time is never used as a year.",
            "value kept as reported, with no rounding, scaling or unit conversion.",
            "Missing values kept as null and never read as zero.",
            f"Unit attached from the reviewed definition map, origin {row['unit_origin']}.",
            "Observations carrying a provider status flag are excluded from comparison and kept visible in coverage.",
        ],
    }


def handle_evidence(conn, payload: dict[str, Any]) -> dict[str, Any]:
    return service.evidence_export(handle_assess(conn, payload))


def read_only_connection():
    """One connection per request. SQLite connections do not cross threads."""
    conn = db.connect()
    conn.execute("PRAGMA query_only = ON")
    return conn


class Handler(BaseHTTPRequestHandler):
    server_version = "indicator-check"

    def log_message(self, fmt, *args):  # noqa: A003
        """Silenced. Questions are not persisted or logged anywhere."""

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; connect-src 'self'",
        )
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, payload: Any) -> None:
        self._send(status, json.dumps(payload, ensure_ascii=False, indent=1).encode("utf-8"),
                   "application/json; charset=utf-8")

    def do_GET(self):  # noqa: N802
        path = self.path.split("?", 1)[0]
        conn = None
        try:
            if path.startswith("/api/"):
                conn = read_only_connection()
            if path == "/api/bootstrap":
                return self._json(200, handle_bootstrap(conn))
            if path.startswith("/api/ref/"):
                return self._json(200, handle_ref(conn, unquote(path[len("/api/ref/"):])))
            if path.startswith("/api/"):
                return self._json(404, {"error": "unknown endpoint"})
            return self._static(path)
        except ApiError as exc:
            return self._json(400, {"error": str(exc)})
        except Exception as exc:  # pragma: no cover - surfaced to the browser
            return self._json(500, {"error": f"{type(exc).__name__}: {exc}"})
        finally:
            if conn is not None:
                conn.close()

    def do_HEAD(self):  # noqa: N802
        self.do_GET()

    def do_POST(self):  # noqa: N802
        path = self.path.split("?", 1)[0]
        conn = None
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                return self._json(413, {"error": "request too large"})
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            if not isinstance(payload, dict):
                raise ApiError("body must be a JSON object")
            conn = read_only_connection()
            if path == "/api/assess":
                return self._json(200, handle_assess(conn, payload))
            if path == "/api/evidence":
                return self._json(200, handle_evidence(conn, payload))
            return self._json(404, {"error": "unknown endpoint"})
        except ApiError as exc:
            return self._json(400, {"error": str(exc)})
        except json.JSONDecodeError:
            return self._json(400, {"error": "body is not valid JSON"})
        except Exception as exc:  # pragma: no cover
            return self._json(500, {"error": f"{type(exc).__name__}: {exc}"})
        finally:
            if conn is not None:
                conn.close()

    def _static(self, path: str) -> None:
        rel = path.lstrip("/") or "index.html"
        target = (WEB_ROOT / rel).resolve()
        if not str(target).startswith(str(WEB_ROOT.resolve())):
            return self._json(403, {"error": "forbidden"})
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file():
            return self._send(404, b"Not found", "text/plain; charset=utf-8")
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype == "application/javascript":
            ctype += "; charset=utf-8"
        return self._send(200, target.read_bytes(), ctype)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Serve the Indicator Check interface locally.")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args(argv)

    if snap.current_snapshot_id() is None:
        print("No snapshot loaded. Run: python -m pipeline.refresh")
        return 1

    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Indicator Check on http://{args.host}:{args.port}  (snapshot {snap.current_snapshot_id()})")
    print("Ctrl+C to stop. Questions are not logged.")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
