import asyncio
import logging
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

import httpx
import uvicorn
from mcp import Client
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
from support import fixture, save_config

from opsctl.bridge import allowed_hosts, bounded, check_bind_host, create_app, read_token
from opsctl.errors import FactoryError
from opsctl.mcp_server import create_server, ipc_invoker

TOKEN = "origin-token-" + "x" * 32
DOCTOR = {"schema_version": "1", "status": "DEVELOPMENT", "summary": "Engine is reachable"}


class FakeEngine:
    def __init__(self, result=None, delay: float = 0.0):
        self.result, self.delay, self.calls = result or DOCTOR, delay, []

    def __call__(self, method: str, arguments: dict) -> dict:
        self.calls.append((method, arguments))
        time.sleep(self.delay)
        return self.result


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class RunningBridge:
    """Serve the bridge app on a loopback port for the duration of a test."""

    def __init__(self, engine: FakeEngine):
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}/mcp"
        app = create_app(engine, TOKEN, host="127.0.0.1", port=self.port)
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="error"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self):
        self.thread.start()
        deadline = time.monotonic() + 10
        while not self.server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("Bridge did not start")
            time.sleep(0.05)
        return self

    def __exit__(self, *exc):
        self.server.should_exit = True
        self.thread.join(10)


def describe(tools) -> list[tuple]:
    return sorted((t.name, t.description, t.input_schema, t.annotations) for t in tools.tools)


class RecordingHandler(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


class BridgeHttpTests(unittest.TestCase):
    def setUp(self):
        self.engine = FakeEngine()

    def post(self, bridge: RunningBridge, headers: dict) -> httpx.Response:
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
        return httpx.post(bridge.url, json=body, timeout=10,
                          headers={"accept": "application/json, text/event-stream", **headers})

    def test_requests_without_the_origin_token_are_rejected_before_the_engine(self):
        records, root = RecordingHandler(), logging.getLogger()
        level = root.level
        root.addHandler(records)
        root.setLevel(logging.DEBUG)
        try:
            with RunningBridge(self.engine) as bridge:
                missing = self.post(bridge, {})
                wrong = self.post(bridge, {"authorization": "Bearer " + "y" * 45})
                not_bearer = self.post(bridge, {"authorization": TOKEN})
        finally:
            root.removeHandler(records)
            root.setLevel(level)

        for response in (missing, wrong, not_bearer):
            self.assertEqual(401, response.status_code)
            self.assertNotIn(TOKEN, response.text)
        self.assertEqual([], self.engine.calls)
        self.assertFalse([line for line in records.lines if TOKEN in line])

    def test_unexpected_host_headers_are_rejected(self):
        with RunningBridge(self.engine) as bridge:
            response = self.post(bridge, {"authorization": "Bearer " + TOKEN, "host": "evil.example"})

        self.assertNotEqual(200, response.status_code)
        self.assertEqual([], self.engine.calls)

    def test_http_tools_match_the_stdio_server_tools(self):
        async def compare(url: str):
            async with Client(create_server(self.engine)) as local:
                expected = describe(await local.list_tools())
            http = create_mcp_http_client(headers={"authorization": "Bearer " + TOKEN})
            async with Client(streamable_http_client(url, http_client=http)) as remote:
                actual = describe(await remote.list_tools())
            return expected, actual

        with RunningBridge(self.engine) as bridge:
            expected, actual = asyncio.run(compare(bridge.url))

        self.assertEqual(7, len(actual))
        self.assertEqual(expected, actual)

    def test_tool_calls_reach_the_engine_with_the_validated_arguments(self):
        async def call(url: str):
            http = create_mcp_http_client(headers={"authorization": "Bearer " + TOKEN})
            async with Client(streamable_http_client(url, http_client=http)) as remote:
                return await remote.call_tool("factory_doctor", {"project_id": "fixture"})

        with RunningBridge(self.engine) as bridge:
            result = asyncio.run(call(bridge.url))

        self.assertEqual(DOCTOR, result.structured_content)
        self.assertEqual([("factory_doctor", {"project_id": "fixture"})], self.engine.calls)


class BridgeRulesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def token_file(self, value: str | bytes, mode: int = 0o600) -> Path:
        path = self.root / "origin.token"
        if isinstance(value, bytes):
            path.write_bytes(value)
        else:
            path.write_text(value, encoding="utf-8")
        if os.name != "nt":
            path.chmod(mode)
        return path

    def test_slow_engine_calls_end_with_a_retryable_unavailable_result(self):
        started = time.monotonic()

        result = bounded(FakeEngine(delay=1.0), timeout=0.1)("factory_status", {"job_id": "JOB-1"})

        self.assertLess(time.monotonic() - started, 0.8)
        self.assertEqual("ENGINE_UNAVAILABLE", result["error"]["code"])
        self.assertTrue(result["error"]["retryable"])

    def test_engine_connection_failures_become_structured_results(self):
        settings = save_config(self.root, fixture(self.root))

        result = ipc_invoker(settings)("factory_doctor", {"project_id": None})

        self.assertEqual("ERROR", result["status"])
        self.assertEqual("ENGINE_UNAVAILABLE", result["error"]["code"])

    def test_token_file_is_trimmed_and_must_be_long_enough(self):
        self.assertEqual(TOKEN, read_token(self.token_file(TOKEN + "\n")))
        with self.assertRaises(FactoryError):
            read_token(self.token_file("short"))

    @unittest.skipIf(os.name == "nt", "POSIX permission bits")
    def test_token_file_readable_by_others_is_refused(self):
        with self.assertRaises(FactoryError):
            read_token(self.token_file(TOKEN, 0o640))

    def test_wildcard_bind_addresses_are_refused(self):
        for host in ("0.0.0.0", "::", "", "[::]", "::ffff:0.0.0.0"):
            with self.assertRaises(FactoryError, msg=host):
                check_bind_host(host)
        check_bind_host("127.0.0.1")
        check_bind_host("::1")
        check_bind_host("localhost")

    def test_ipv6_bind_hosts_are_bracketed_in_the_host_allow_list(self):
        self.assertEqual(["[::1]:8765"], allowed_hosts("::1", 8765))
        self.assertEqual(["127.0.0.1:8765", "host.lima.internal:8765"],
                         allowed_hosts("127.0.0.1", 8765, ["host.lima.internal:8765"]))

    def test_token_file_byte_order_mark_is_ignored(self):
        self.assertEqual(TOKEN, read_token(self.token_file(b"\xef\xbb\xbf" + TOKEN.encode())))

    def test_token_with_inner_whitespace_or_non_ascii_text_is_refused(self):
        for value in (TOKEN + "\n" + TOKEN, TOKEN + " x", TOKEN + "é"):
            with self.assertRaises(FactoryError):
                read_token(self.token_file(value))

    def test_token_file_in_another_encoding_is_refused(self):
        with self.assertRaises(FactoryError):
            read_token(self.token_file(TOKEN.encode("utf-16")))

    def test_queued_calls_that_time_out_are_not_run_later(self):
        engine = FakeEngine(delay=0.3)
        call = bounded(engine, timeout=0.05, workers=1)

        call("factory_status", {"job_id": "first"})
        queued = call("factory_status", {"job_id": "second"})
        time.sleep(0.6)

        self.assertEqual("ENGINE_UNAVAILABLE", queued["error"]["code"])
        self.assertEqual([("factory_status", {"job_id": "first"})], engine.calls)


if __name__ == "__main__":
    unittest.main()
