"""Call the MCP server by hand, and check it agrees with the web interface.

    python -m mcp_server.demo_client
    python -m mcp_server.demo_client "Which country had more road traffic deaths, India or Thailand?"
    python -m mcp_server.demo_client --compare-web

This spawns the stdio server as a subprocess and drives it with the MCP client
SDK, which is the same path any agent would take. It exists so the round trip
can be watched rather than only asserted in a test.

With --compare-web it also posts the identical request to the local HTTP API
and reports whether the two callers returned the same decision, values and
evidence IDs. Start the interface first for that:

    python -m pipeline.serve
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

try:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
except ImportError:  # pragma: no cover
    sys.exit("The MCP SDK is not installed. Run: python -m pip install -r requirements-mcp.txt")

REPO = Path(__file__).resolve().parent.parent
DEFAULT_QUESTION = "Which country had more road traffic deaths, India or Thailand?"
CORRECTED = {
    "code": "SH.STA.TRAF.P5",
    "countries": ["IND", "THA"],
    "unit": "deaths_per_100k_population",
    "year": "latest_common",
}


def rule(title: str) -> None:
    print(f"\n\033[1m{title}\033[0m" if sys.stdout.isatty() else f"\n{title}")
    print("-" * max(len(title), 60))


def show(result: dict) -> None:
    reason = f" / {result['reason']}" if result.get("reason") else ""
    print(f"  status      {result['status']}{reason}")
    headline = (result.get("explanation") or {}).get("headline")
    if headline:
        print(f"  headline    {headline}")
    if result.get("offered_unit"):
        print(f"  offers      {result['offered_unit']}")
    if result.get("offered_year"):
        print(f"  offers year {result['offered_year']}")
    for value in result.get("values", []):
        print(f"  value       {value['country_name']:9} {value['value']:>12}  "
              f"{result.get('unit_label')}  ({value['year']})")
    for ref in result.get("evidence_ids", []):
        print(f"  evidence    {ref}")
    for limit in result.get("limits", []):
        print(f"  limit       {limit}")
    for warning in result.get("warnings", []):
        print(f"  note        {warning['text']}")
    print(f"  quotable    {result.get('quotable')}")
    if result.get("citation"):
        print(f"  sentence    {result['citation']}")


def post_web(path: str, body: dict, port: int) -> dict | None:
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, OSError):
        return None


async def run(question: str, compare_web: bool, port: int) -> int:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "mcp_server.server"],
        cwd=str(REPO),
        env={**os.environ, "PYTHONUTF8": "1"},
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            rule("1. list_tools")
            listed = await session.list_tools()
            for tool in listed.tools:
                required = tool.inputSchema.get("required", [])
                print(f"  {tool.name:20} required={required or 'none'}")

            async def call(name: str, args: dict) -> dict:
                response = await session.call_tool(name, args)
                return json.loads(response.content[0].text)

            rule("2. search_indicators('road deaths')")
            for hit in (await call("search_indicators", {"query": "road deaths"}))["results"]:
                print(f"  {hit['score']:>3}  {hit['code']:16} {hit['name']}")
                print(f"       unit: {hit['unit_label']}  matched: {', '.join(hit['matched_terms'])}")

            rule(f"3. compare_series, as asked: {question!r}")
            asked = await call("compare_series", {"question": question})
            show(asked)

            rule("4. compare_series, after choosing the measure the series reports")
            corrected = await call("compare_series", dict(CORRECTED))
            show(corrected)

            if corrected.get("evidence_ids"):
                rule("5. get_evidence, resolving the first evidence ID")
                evidence = await call("get_evidence", {"ref": corrected["evidence_ids"][0]})
                observation = evidence["observation"]
                indicator = evidence["indicator"]
                print(f"  observation {observation['country_name']} {observation['year']}: "
                      f"{observation['value']} {observation['unit_label']}")
                print(f"  definition  {indicator['source_note']}")
                print(f"  unit origin {indicator['unit_origin']}")
                print(f"  provider    {indicator['source_organization'].split(',')[0]}")
                print(f"  footnote    {observation['footnote'] or observation['footnote_state']}")
                print(f"  source url  {observation['source_url']}")
                print(f"  snapshot    {evidence['snapshot']['snapshot_id']} "
                      f"(retrieved {evidence['snapshot']['retrieved_utc']})")

            if not compare_web:
                print("\nRun again with --compare-web to check this against the interface.")
                return 0

            rule("6. the same request through the web API")
            web = post_web("/api/assess", {"request": {
                "operation": "compare", "level": "country", **CORRECTED,
            }}, port)
            if web is None:
                print(f"  The interface is not answering on port {port}.")
                print("  Start it with: python -m pipeline.serve")
                return 1

            checks = [
                ("status", corrected["status"], web["status"]),
                ("year", corrected["year"], web["year"]),
                ("unit", corrected["unit"], web["unit"]),
                ("values", [v["value"] for v in corrected["values"]],
                 [e["value"] for e in web["evidence"]]),
                ("evidence ids", corrected["evidence_ids"], [e["ref"] for e in web["evidence"]]),
                ("citation", corrected["citation"], web["citation"]),
                ("rule set", corrected["ruleset_version"], web["ruleset_version"]),
            ]
            ok = True
            for label, from_mcp, from_web in checks:
                same = from_mcp == from_web
                ok = ok and same
                print(f"  {'same' if same else 'DIFFERENT':<10} {label}")
                if not same:
                    print(f"             mcp: {from_mcp!r}\n             web: {from_web!r}")
            print("\n  Both callers share one decision function, so this is the check that "
                  "they really do.\n" if ok else "\n  The two callers disagree.\n")
            return 0 if ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Drive the Indicator Check MCP server by hand.")
    parser.add_argument("question", nargs="?", default=DEFAULT_QUESTION)
    parser.add_argument("--compare-web", action="store_true",
                        help="also post the same request to the local interface and diff the result")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    return asyncio.run(run(args.question, args.compare_web, args.port))


if __name__ == "__main__":
    raise SystemExit(main())
