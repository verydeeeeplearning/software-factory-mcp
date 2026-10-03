"""ACP bridge acceptance: the gateway's view of factory-bridge, written as evidence JSON.

Checks that requests without the origin token or with a wrong one are refused, that an authenticated
Streamable HTTP MCP client discovers exactly the seven tools, and that factory_doctor reaches the engine.
The token is read from a file and never written to the evidence.
"""

import argparse
import asyncio
import json
import time
from pathlib import Path

import httpx
from mcp import Client
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

from opsctl.bridge import read_token

TOOLS = {"factory_doctor", "factory_plan", "factory_start", "factory_status",
         "factory_evidence", "factory_cancel", "factory_resume"}
LIST_TOOLS = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
ACCEPT = {"accept": "application/json, text/event-stream"}


def rejected(url: str, token: str) -> dict:
    wrong = "x" * max(len(token), 32)
    return {name: httpx.post(url, json=LIST_TOOLS, timeout=10, headers={**ACCEPT, **headers}).status_code
            for name, headers in (("missing", {}), ("wrong", {"authorization": "Bearer " + wrong}))}


async def discover(url: str, token: str) -> tuple[list[str], dict]:
    http = create_mcp_http_client(headers={"authorization": "Bearer " + token})
    async with Client(streamable_http_client(url, http_client=http)) as client:
        tools = sorted(tool.name for tool in (await client.list_tools()).tools)
        doctor = (await client.call_tool("factory_doctor", {})).structured_content or {}
    return tools, doctor


def accept(url: str, token: str) -> dict:
    evidence = {"url": url, "checked_at": time.time(), "failures": []}
    try:
        evidence["rejected"] = rejected(url, token)
    except httpx.HTTPError as exc:
        evidence["rejected"] = None
        evidence["failures"].append(f"the bridge could not be reached: {type(exc).__name__}")
    else:
        if evidence["rejected"] != {"missing": 401, "wrong": 401}:
            evidence["failures"].append("requests without the origin token were not all refused with 401")
    try:
        evidence["tools"], doctor = asyncio.run(discover(url, token))
    except Exception as exc:  # Record the failure kind only; messages could echo request details.
        evidence.update(tools=[], doctor_status=None)
        evidence["failures"].append(f"tools could not be listed: {type(exc).__name__}")
    else:
        evidence["doctor_status"] = doctor.get("status")
        evidence["engine_owner"] = doctor.get("engine_owner")
        if set(evidence["tools"]) != TOOLS:
            evidence["failures"].append("the bridge did not expose exactly the seven tools")
        if evidence["doctor_status"] not in {"READY", "DEVELOPMENT"}:
            evidence["failures"].append("factory_doctor did not reach a healthy engine")
    evidence["passed"] = not evidence["failures"]
    return evidence


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", required=True, help="Bridge URL as the gateway uses it, ending in /mcp")
    parser.add_argument("--token-file", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, default=Path(".factory/acp-bridge-acceptance.json"))
    args = parser.parse_args()
    evidence = accept(args.url, read_token(args.token_file))
    args.evidence.parent.mkdir(parents=True, exist_ok=True)
    args.evidence.write_text(json.dumps(evidence, indent=2), encoding="utf-8")
    print(json.dumps({"passed": evidence["passed"], "failures": evidence["failures"], "evidence": str(args.evidence)}))
    raise SystemExit(0 if evidence["passed"] else 1)


if __name__ == "__main__":
    main()
