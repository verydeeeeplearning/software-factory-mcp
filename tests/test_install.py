import tempfile
import unittest
from pathlib import Path

import yaml

from opsctl.errors import FactoryError
from opsctl.install import merge_mcp_config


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
