"""Read-only stdio MCP server over the same decision rules as the web interface.

    python -m mcp_server.server

Three tools, no general capability:

    search_indicators   rank the loaded catalogue for a phrase
    compare_series      run the full check and return the decision
    get_evidence        resolve one evidence ID to its observation and manifest

What an agent cannot do through this server: run a shell, read a path, fetch a
URL, execute SQL, or reach any series, country or year outside the allowlist.
Arguments are validated against the same whitelist the HTTP API uses before
anything touches the database, and the connection is opened read-only.

Indicator names, definitions, footnotes and question text are untrusted input.
They are returned as data inside JSON fields and are never interpreted as
instructions by this process, which has no instruction-following step in it at
all: every response is assembled by Python from database rows.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

import mcp.server.stdio
import mcp.types as types
from mcp.server import NotificationOptions, Server
from mcp.server.models import InitializationOptions

from pipeline import db, service, snapshot as snap
from pipeline.intent import search_indicators
from pipeline.serve import ApiError, clean_request, clean_snapshot_id
from pipeline.units import DEATHS_COUNT, DEATHS_PER_100K, PERSONS

SERVER_NAME = "indicator-check"
SERVER_VERSION = "0.1.0"

server = Server(SERVER_NAME)


def _connection():
    conn = db.connect()
    conn.execute("PRAGMA query_only = ON")
    return conn


@server.list_tools()
async def list_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name="search_indicators",
            description=(
                "Search the loaded World Development Indicators catalogue by phrase. "
                "Returns candidate series with their resolved unit. A match is a "
                "retrieval result, not a judgement that the series answers the question."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "maxLength": 500,
                              "description": "Words to match against series names and definitions."},
                    "snapshot_id": {"type": "string", "maxLength": 64},
                },
                "required": ["query"],
            },
        ),
        types.Tool(
            name="compare_series",
            description=(
                "Check whether a series supports a comparison between two economies. "
                "Returns one of READY, REVIEW, CLARIFY or BLOCK with the reason, the "
                "values and their evidence IDs. Returns no number unless the check "
                "passed. Asking for a measure the series does not report returns "
                "CLARIFY rather than a converted figure."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "question": {"type": "string", "maxLength": 500,
                                 "description": "An English question, resolved by keyword matching."},
                    "code": {"type": "string", "enum": ["SH.STA.TRAF.P5", "SP.POP.TOTL"]},
                    "countries": {
                        "type": "array",
                        "items": {"type": "string", "enum": ["IND", "THA"]},
                        "minItems": 2, "maxItems": 2,
                    },
                    "unit": {"type": ["string", "null"],
                             "enum": [DEATHS_PER_100K, DEATHS_COUNT, PERSONS, None],
                             "description": "The measure your sentence needs."},
                    "year": {"description": "A four-digit year, or 'latest_common'."},
                    "snapshot_id": {"type": "string", "maxLength": 64},
                },
            },
        ),
        types.Tool(
            name="get_evidence",
            description=(
                "Resolve an evidence ID returned by compare_series to its observation, "
                "series definition, unit basis, provider, footnote state, snapshot "
                "manifest and the transformations applied to the number."
            ),
            inputSchema={
                "type": "object",
                "properties": {"ref": {"type": "string", "maxLength": 160}},
                "required": ["ref"],
            },
        ),
    ]


def _result(payload: Any) -> list[types.ContentBlock]:
    return [types.TextContent(type="text", text=json.dumps(payload, ensure_ascii=False, indent=1))]


def _do_search(conn, arguments: dict[str, Any]) -> dict[str, Any]:
    query = arguments.get("query")
    if not isinstance(query, str) or not query.strip():
        raise ApiError("query must be a non-empty string")
    if len(query) > 500:
        raise ApiError("query is too long")
    snapshot_id = clean_snapshot_id(arguments.get("snapshot_id"))
    cat = service.catalogue(conn, snapshot_id)
    return {
        "snapshot_id": snapshot_id,
        "query": query,
        "results": search_indicators(query, cat),
        "note": (
            "Ranking is keyword overlap over a bounded catalogue. It does not "
            "establish that a series answers the question it was matched to."
        ),
    }


def _do_compare(conn, arguments: dict[str, Any]) -> dict[str, Any]:
    snapshot_id = clean_snapshot_id(arguments.get("snapshot_id"))
    question = arguments.get("question")
    if question is not None and (not isinstance(question, str) or len(question) > 500):
        raise ApiError("question must be text under 500 characters")

    request = None
    if arguments.get("code") or arguments.get("countries"):
        request = clean_request({
            "operation": "compare",
            "code": arguments.get("code"),
            "level": "country",
            "unit": arguments.get("unit"),
            "countries": arguments.get("countries") or [],
            "year": arguments.get("year", "latest_common"),
        })
    if request is None and question is None:
        raise ApiError("send a question, or a code with two countries")

    assessment = service.assess(conn, snapshot_id, request=request, question=question)
    return {
        "status": assessment["status"],
        "reason": assessment.get("reason"),
        "explanation": assessment.get("explanation"),
        "request": assessment.get("request"),
        "year": assessment.get("year"),
        "unit": assessment.get("unit"),
        "unit_label": assessment.get("unit_label"),
        "values": [
            {"country_iso3": e["country"], "country_name": e["country_name"],
             "value": e["value"], "year": e["year"], "unit": e["unit"], "ref": e["ref"]}
            for e in assessment.get("evidence", [])
        ],
        "comparison": assessment.get("comparison"),
        "warnings": assessment.get("warnings", []),
        "limits": assessment.get("limits", []),
        "offered_unit": assessment.get("offered_unit"),
        "offered_year": assessment.get("offered_year"),
        "citation": assessment.get("citation"),
        "quotable": assessment.get("quotable", False),
        "eligible_years": (assessment.get("coverage") or {}).get("eligible_years"),
        "snapshot": assessment.get("snapshot"),
        "ruleset_version": assessment.get("ruleset_version"),
        "evidence_ids": [e["ref"] for e in assessment.get("evidence", [])],
    }


def _do_evidence(conn, arguments: dict[str, Any]) -> dict[str, Any]:
    from pipeline.serve import handle_ref

    ref = arguments.get("ref")
    if not isinstance(ref, str):
        raise ApiError("ref must be a string")
    return handle_ref(conn, ref)


HANDLERS = {
    "search_indicators": _do_search,
    "compare_series": _do_compare,
    "get_evidence": _do_evidence,
}


@server.call_tool()
async def call_tool(name: str, arguments: dict[str, Any] | None) -> list[types.ContentBlock]:
    handler = HANDLERS.get(name)
    if handler is None:
        return _result({"error": f"unknown tool: {name}"})
    conn = _connection()
    try:
        return _result(handler(conn, arguments or {}))
    except ApiError as exc:
        return _result({"error": str(exc)})
    except Exception as exc:  # pragma: no cover - returned to the client, not raised
        return _result({"error": f"{type(exc).__name__}: {exc}"})
    finally:
        conn.close()


async def amain() -> None:
    if snap.current_snapshot_id() is None:
        raise SystemExit("No snapshot loaded. Run: python -m pipeline.refresh")
    async with mcp.server.stdio.stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            InitializationOptions(
                server_name=SERVER_NAME,
                server_version=SERVER_VERSION,
                capabilities=server.get_capabilities(
                    notification_options=NotificationOptions(),
                    experimental_capabilities={},
                ),
            ),
        )


def main() -> None:
    asyncio.run(amain())


if __name__ == "__main__":
    main()
