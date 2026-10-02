import json
import tempfile
import asyncio
import os
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from opsctl.ipc import IPCServer
from opsctl.models import ClientSettings, Settings
from opsctl import worker, config
from opsctl.errors import FactoryError
from opsctl.ipc import call


class IPCTests(unittest.TestCase):
    def test_unix_peer_identity_rejects_unknown_users_and_public_client_operator_controls(self):
        with tempfile.TemporaryDirectory(prefix="factory-peer-") as tmp:
            settings = Settings(state_dir=Path(tmp), principal="operator", development=True, allowed_peer_uids=[42])
            handler = Mock(return_value={"status": "OK"})
            server = IPCServer(settings, handler)
            server.family = "AF_UNIX"
            def request(uid, method):
                conn = Mock()
                conn.__enter__ = Mock(return_value=conn)
                conn.__exit__ = Mock(return_value=False)
                conn.poll.return_value = True
                conn.recv_bytes.return_value = json.dumps({"version": 1, "method": method, "arguments": {}}).encode()
                with patch("opsctl.ipc.peer_uid", return_value=uid), patch("opsctl.ipc.os.geteuid", return_value=10, create=True):
                    server._serve(conn)
                return json.loads(conn.send_bytes.call_args.args[0])
            self.assertEqual("NOT_AUTHORIZED", request(99, "factory_doctor")["error"]["code"])
            handler.assert_not_called()
            self.assertEqual("NOT_AUTHORIZED", request(42, "operator_stop")["error"]["code"])
            handler.assert_not_called()
            self.assertEqual("OK", request(42, "factory_doctor")["status"])
            self.assertEqual("OK", request(10, "operator_stop")["status"])

    def test_unix_client_contract_contains_only_socket_and_no_key(self):
        client = ClientSettings(transport="unix", endpoint="/var/run/factory/engine.sock")
        self.assertIsNone(client.key_file)
        with self.assertRaises(ValueError):
            ClientSettings(transport="unix", endpoint="/var/run/factory/engine.sock", key_file="/private/engine.key")
        with self.assertRaises(ValueError):
            ClientSettings(transport="pipe", endpoint=r"\\remote\pipe\malicious", key_file="key")

    def test_cancel_before_launch_does_not_spawn_a_process(self):
        async def check():
            with patch("opsctl.worker.asyncio.create_subprocess_exec", side_effect=AssertionError("Must not spawn")):
                with self.assertRaises(FactoryError) as error:
                    await worker.run_command([sys.executable, "-c", "pass"], Path.cwd(), 5, lambda: True)
                self.assertEqual("CANCELLED", error.exception.code)
        asyncio.run(check())

    @unittest.skipIf(os.name == "nt", "Unix shutdown acceptance runs on Linux/macOS")
    def test_real_unix_engine_handles_sigterm_without_crash_restart(self):
        with tempfile.TemporaryDirectory(prefix="sf-sig-") as tmp:
            root = Path(tmp)
            path = root / "settings.yaml"
            path.write_text("schema_version: '1'\nstate_dir: state\nprincipal: operator\ndevelopment: true\npoll_seconds: 0.05\n")
            cfg = config.settings(path)
            proc = subprocess.Popen([sys.executable, "-m", "opsctl.cli", "--config", str(path), "engine"],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            try:
                deadline = time.monotonic() + 5
                while True:
                    try:
                        call(cfg, "factory_doctor", {}, timeout=0.2)
                        break
                    except FactoryError:
                        if proc.poll() is not None or time.monotonic() >= deadline:
                            self.fail("Engine did not become reachable")
                        time.sleep(0.05)
                os.kill(proc.pid, signal.SIGTERM)
                proc.wait(timeout=5)
                self.assertEqual(0, proc.returncode)
                self.assertFalse((cfg.state_dir / "engine.sock").exists())
                self.assertFalse((cfg.state_dir / "ipc.key").exists())
            finally:
                if proc.poll() is None:
                    proc.kill();proc.wait()
                proc.stderr.close()
