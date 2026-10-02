import tempfile
import plistlib
import unittest
from pathlib import Path

import yaml

from opsctl.errors import FactoryError
from opsctl.install import merge_mcp_config, remove_mcp_config, macos_plist, write_client_config
from opsctl import config
from opsctl.ipc import call, IPCServer
from opsctl.models import Settings


class InstallTests(unittest.TestCase):
    def test_registration_preserves_comments_values_and_other_servers(self):
        with tempfile.TemporaryDirectory(prefix="factory-install-") as tmp:
            path = Path(tmp) / "config.yaml"
            original = "# user comment\nmodel:\n  provider: openai-codex\nmcp_servers:\n  existing:\n    command: other\ngateway:\n  port: 1234\n"
            path.write_text(original)
            entry = {"command": "factory-mcp", "args": ["--config", "settings.yaml"]}
            merge_mcp_config(path, entry)
            new = yaml.safe_load(path.read_text())
            self.assertIn("# user comment", path.read_text())
            self.assertEqual(entry, new["mcp_servers"].pop("software_factory"))
            self.assertEqual(yaml.safe_load(original), new)
            self.assertEqual("ALREADY_REGISTERED", merge_mcp_config(path, entry)["status"])
            with self.assertRaises(FactoryError):
                merge_mcp_config(path, {"command": "other"})

    def test_owned_registration_upgrade_and_removal_preserve_every_other_value(self):
        with tempfile.TemporaryDirectory(prefix="factory-install-") as tmp:
            path = Path(tmp) / "config.yaml"
            original = "# keep\nmodel: {provider: openai-codex}\nmcp_servers:\n  existing:\n    command: other\n  # existing comment\ngateway:\n  port: 1234\n"
            path.write_text(original)
            old = {"command": "factory-mcp", "args": ["--config", "engine.yaml"]}
            new = {"command": "factory-mcp", "args": ["--config", "client.yaml"]}
            merge_mcp_config(path, old)
            self.assertEqual("UPDATED", merge_mcp_config(path, new, expected_entry=old)["status"])
            self.assertNotIn(b"\r\r\n", path.read_bytes())
            self.assertEqual("ALREADY_REGISTERED", merge_mcp_config(path, new)["status"])
            before = path.read_bytes()
            with self.assertRaises(FactoryError):
                remove_mcp_config(path, old)
            self.assertEqual(before, path.read_bytes())
            remove_mcp_config(path, new)
            self.assertEqual(yaml.safe_load(original), yaml.safe_load(path.read_text()))
            self.assertIn("# existing comment", path.read_text())
            self.assertEqual("ALREADY_REMOVED", remove_mcp_config(path, new)["status"])
            empty = Path(tmp) / "empty.yaml"
            empty.write_text("model: unchanged\n")
            merge_mcp_config(empty, new)
            remove_mcp_config(empty, new)
            self.assertEqual({"model": "unchanged", "mcp_servers": {}}, yaml.safe_load(empty.read_text()))

    def test_client_connection_has_no_project_policy_and_calls_real_ipc(self):
        with tempfile.TemporaryDirectory(prefix="sf-client-") as tmp:
            root = Path(tmp)
            engine = Settings(state_dir=root / "private", principal="operator", development=True)
            engine.state_dir.mkdir()
            client_file = root / "client.yaml"
            write_client_config(engine, client_file)
            public = config.client(client_file)
            self.assertNotIn("projects", public.model_dump())
            self.assertNotIn("principal", public.model_dump())
            server = IPCServer(engine, lambda method, args: {"status": "OK", "method": method})
            server.start()
            try:
                self.assertEqual("OK", call(public, "factory_doctor", {})["status"])
                write_client_config(engine, client_file)
            finally:
                server.close()

    def test_launchd_definition_uses_separate_identity_and_argument_array(self):
        data = plistlib.loads(macos_plist("/opt/factory/bin/factory-engine", "/opt/factory/settings.yaml",
                                        "/var/db/software-factory", "agentops", "agentops", "/Users/agentops"))
        self.assertEqual("agentops", data["UserName"])
        self.assertEqual(["/opt/factory/bin/factory-engine", "--config", "/opt/factory/settings.yaml"], data["ProgramArguments"])
        self.assertEqual({"SuccessfulExit": False}, data["KeepAlive"])
        self.assertEqual("/Users/agentops", data["EnvironmentVariables"]["HOME"])
        with self.assertRaises(FactoryError):
            macos_plist("/opt/factory/bin/factory-engine", "/opt/factory/settings.yaml", "/var/db/software-factory", "root", "wheel", "/var/root")
