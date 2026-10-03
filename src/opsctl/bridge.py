"""Streamable HTTP MCP endpoint for the ACP gateway.

The bridge serves exactly the stdio server's tools, authenticates the gateway with its per-server origin token
(sent as ``Authorization: Bearer``) and forwards calls to the engine over the existing OS-verified local IPC.
The engine therefore sees one principal for every gateway call; ACP's tool-call records identify the person.
"""
import argparse
import hmac
import ipaddress
import logging
import os
import socket
import stat
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path

import uvicorn
from mcp.server.transport_security import TransportSecuritySettings

from opsctl.errors import FactoryError
from opsctl.mcp_server import Invoker, create_server, ipc_invoker

CALL_TIMEOUT_SECONDS = 50.0  # The ACP gateway ends a tool call at 60 seconds; answer before it does.
MIN_TOKEN_LENGTH = 32
MAX_TOKEN_FILE_BYTES = 4096
UNAUTHORIZED = b'{"error":"unauthorized"}'


def read_token(path: Path) -> str:
    info = path.stat()
    if os.name != "nt" and stat.S_IMODE(info.st_mode) & 0o077:
        raise FactoryError("INVALID_INPUT", "The origin token file must be readable by its owner only")
    if info.st_size > MAX_TOKEN_FILE_BYTES:
        raise FactoryError("INVALID_INPUT", "The origin token file is too large")
    try:
        # utf-8-sig drops the byte order mark some Windows editors write, which would never match the gateway.
        token = path.read_text(encoding="utf-8-sig").strip()
    except UnicodeDecodeError:
        raise FactoryError("INVALID_INPUT", "The origin token file must be UTF-8 text") from None
    if not token.isascii() or any(c.isspace() for c in token):
        raise FactoryError("INVALID_INPUT", "The origin token must be one line of ASCII without spaces")
    if len(token) < MIN_TOKEN_LENGTH:
        raise FactoryError("INVALID_INPUT", f"The origin token must have at least {MIN_TOKEN_LENGTH} characters")
    return token


def check_bind_host(host: str) -> None:
    """Refuse wildcard binds: the bridge must listen only where the ACP gateway can reach it."""
    name = host.strip("[]")
    if not name:
        raise FactoryError("INVALID_INPUT", "Bind the bridge to a specific address, not every interface")
    try:
        # Resolve like the server will, so spellings such as "0" or "[::]" cannot reach a wildcard bind.
        addresses = {info[4][0] for info in socket.getaddrinfo(name, None, proto=socket.IPPROTO_TCP)}
    except socket.gaierror:
        raise FactoryError("INVALID_INPUT", "The bridge bind address cannot be resolved") from None
    if any(ipaddress.ip_address(address.split("%")[0]).is_unspecified for address in addresses):
        raise FactoryError("INVALID_INPUT", "Bind the bridge to a specific address, not every interface")


def allowed_hosts(host: str, port: int, extra: list[str] | None = None) -> list[str]:
    """Host header values to accept; IPv6 literals appear in brackets as clients send them."""
    try:
        literal = f"[{host}]" if ipaddress.ip_address(host).version == 6 else host
    except ValueError:
        literal = host
    return [f"{literal}:{port}", *(extra or [])]


def bounded(invoke: Invoker, timeout: float = CALL_TIMEOUT_SECONDS, workers: int = 8) -> Invoker:
    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="factory-bridge")

    def call(method: str, arguments: dict) -> dict:
        future = pool.submit(invoke, method, arguments)
        try:
            return future.result(timeout=timeout)
        except FutureTimeout:
            future.cancel()  # Drop work that has not started; the caller was told to retry.
            return FactoryError("ENGINE_UNAVAILABLE", "Engine did not respond in time", retryable=True).result()

    return call


class OriginTokenGate:
    """ASGI guard that rejects HTTP requests without the gateway's origin token before any MCP handling."""

    def __init__(self, app, token: str):
        self.app, self.token = app, token.encode()

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "http" and not self.authorized(scope):
            await send({"type": "http.response.start", "status": 401,
                        "headers": [(b"content-type", b"application/json"), (b"www-authenticate", b"Bearer")]})
            await send({"type": "http.response.body", "body": UNAUTHORIZED})
            return
        await self.app(scope, receive, send)

    def authorized(self, scope) -> bool:
        for name, value in scope.get("headers", []):
            if name == b"authorization":
                scheme, _, presented = value.partition(b" ")
                return scheme.lower() == b"bearer" and hmac.compare_digest(presented, self.token)
        return False


def create_app(invoke: Invoker, token: str, *, host: str, port: int, extra_hosts: list[str] | None = None) -> OriginTokenGate:
    security = TransportSecuritySettings(enable_dns_rebinding_protection=True,
                                         allowed_hosts=allowed_hosts(host, port, extra_hosts), allowed_origins=[])
    # Stateless JSON responses let the gateway retry after a bridge restart without session affinity.
    app = create_server(invoke).streamable_http_app(stateless_http=True, json_response=True,
                                                    transport_security=security, host=host)
    return OriginTokenGate(app, token)


def main() -> None:
    parser = argparse.ArgumentParser(description="Software Factory HTTP MCP bridge for the ACP gateway")
    parser.add_argument("--config", type=Path, required=True, help="Client connection file for the engine")
    parser.add_argument("--token-file", type=Path, required=True, help="File holding the gateway origin token")
    parser.add_argument("--host", required=True, help="Address reachable by the ACP gateway only")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--allowed-host", action="append", default=[],
                        help="Extra Host header value the gateway uses, for example host.lima.internal:8765")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    try:
        check_bind_host(args.host)
        app = create_app(bounded(ipc_invoker(args.config)), read_token(args.token_file),
                         host=args.host, port=args.port, extra_hosts=args.allowed_host)
    except FactoryError as exc:
        raise SystemExit(str(exc)) from None
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
