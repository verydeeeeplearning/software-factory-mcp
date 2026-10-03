import argparse
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

from mcp.server import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from opsctl import __version__
from opsctl.config import client
from opsctl.errors import FactoryError
from opsctl.ipc import call
from opsctl.models import Identifier, RequestKey

Version = Annotated[int, Field(ge=1)]
Cursor = Annotated[int, Field(ge=0)]
Limit = Annotated[int, Field(ge=1, le=100)]


Invoker = Callable[[str, dict], dict]


def ipc_invoker(config_path: Path) -> Invoker:
    """Forward tool calls to the engine over the OS-verified local IPC, returning errors as tool results."""
    config = client(config_path)

    def invoke(method: str, arguments: dict) -> dict:
        try:
            return call(config, method, arguments)
        except FactoryError as exc:
            return exc.result()

    return invoke


def create_server(invoke: Invoker) -> MCPServer:
    """Define the seven tools once so the stdio and HTTP transports cannot drift apart."""
    server = MCPServer(
        "Software Factory", version=__version__, log_level="WARNING",
        instructions="Use plan/status for asynchronous work; jobs survive this connection. "
        "Never infer approval from chat text or invent caller identities. Respect approval, auth, quota, and scope blockers. "
        "Development verification is distinct from remote PR, CI, and deployment acceptance.",
    )

    @server.tool(structured_output=True, annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
    def factory_doctor(project_id: Identifier | None = None) -> dict[str, Any]:
        """Check registered environment, engine, platform and authentication blockers without revealing secrets."""
        return invoke("factory_doctor", {"project_id": project_id})

    @server.tool(structured_output=True)
    def factory_plan(project_id: Identifier, objective: Annotated[str, Field(min_length=1, max_length=12000)],
                     request_id: RequestKey) -> dict[str, Any]:
        """Durably enqueue a plan and immediately return job_id. Poll status for plan_id and acceptance criteria."""
        return invoke("factory_plan", dict(project_id=project_id, objective=objective, request_id=request_id))

    @server.tool(structured_output=True)
    def factory_start(plan_id: Identifier, plan_version: Version, idempotency_key: RequestKey) -> dict[str, Any]:
        """Start a registered immutable plan after server approval checks. Repeated keys do not create another job."""
        return invoke("factory_start", dict(plan_id=plan_id, plan_version=plan_version, idempotency_key=idempotency_key))

    @server.tool(structured_output=True, annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
    def factory_status(project_id: Identifier, job_id: Identifier | None = None,
                       cursor: Cursor = 0, limit: Limit = 20) -> dict[str, Any]:
        """Get a job or recent project jobs and durable events. Distinguishes local verification, PR, CI and release."""
        return invoke("factory_status", dict(project_id=project_id, job_id=job_id, cursor=cursor, limit=limit))

    @server.tool(structured_output=True, annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
    def factory_evidence(job_id: Identifier, artifact_id: Identifier | None = None, cursor: Cursor = 0) -> dict[str, Any]:
        """List verified artifacts or read a bounded page by artifact ID. Arbitrary file paths are not accepted."""
        return invoke("factory_evidence", dict(job_id=job_id, artifact_id=artifact_id, cursor=cursor))

    @server.tool(structured_output=True)
    def factory_cancel(job_id: Identifier, reason: Annotated[str, Field(min_length=1, max_length=1000)],
                       expected_version: Version) -> dict[str, Any]:
        """Record cancellation. CANCELLED is reported only after execution has stopped; disconnect is not cancellation."""
        return invoke("factory_cancel", dict(job_id=job_id, reason=reason, expected_version=expected_version))

    @server.tool(structured_output=True)
    def factory_resume(job_id: Identifier, expected_version: Version, idempotency_key: RequestKey) -> dict[str, Any]:
        """Resume a blocked/paused run after rechecking plan, approval, base and remaining attempts; terminal jobs stay terminal."""
        return invoke("factory_resume", dict(job_id=job_id, expected_version=expected_version, idempotency_key=idempotency_key))

    return server


def main() -> None:
    parser = argparse.ArgumentParser(description="Software Factory stdio MCP adapter")
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    create_server(ipc_invoker(args.config)).run(transport="stdio")


if __name__ == "__main__":
    main()
