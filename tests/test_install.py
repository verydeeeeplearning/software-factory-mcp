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
            server = IPCServer(engine, lambda method, args, caller: {"status": "OK", "method": method})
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


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="factory-lifecycle-")
        self.root = Path(self.tmp.name)
        self.settings = self.root / "settings.yaml"
        self.settings.write_text(yaml.safe_dump({"schema_version": "1", "state_dir": "state",
            "principal": "local-operator", "development": True}), encoding="utf-8")
        self.profile = self.root / "hermes.yaml"
        self.original = "# operator\nmodel:\n  provider: openai-codex\nmcp_servers:\n  other:\n    command: other\n"
        self.profile.write_text(self.original, encoding="utf-8")
        self.executable = self.root / "factory-mcp"
        self.executable.write_text("placeholder", encoding="utf-8")
        self.client = self.root / "client.yaml"
        self.service = dict(destination=self.root / "service.plist", executable="/opt/factory/bin/factory-engine",
            config_file="/opt/factory/settings.yaml", state_dir="/var/db/software-factory", engine_user="agentops",
            engine_group="agentops", engine_home="/Users/agentops")
        self.state = config.settings(self.settings).state_dir

    def tearDown(self):
        self.tmp.cleanup()

    def install(self):
        from opsctl.install import install
        return install(self.settings, self.profile, self.executable, self.client, service=self.service)

    def test_install_is_idempotent_and_uninstall_preserves_evidence(self):
        from opsctl.install import installation_status, uninstall
        from opsctl.state import Store
        self.assertEqual("NOT_INSTALLED", installation_status(self.settings)["status"])
        first = self.install()
        self.assertEqual("INSTALLED", first["status"])
        self.assertEqual(("REGISTERED", "PREPARED"), (first["hermes"]["status"], first["service"]["status"]))
        again = self.install()
        self.assertEqual(("ALREADY_REGISTERED", "ALREADY_PREPARED"), (again["hermes"]["status"], again["service"]["status"]))
        Store(self.state / "state.db")
        (self.state / "artifacts").mkdir()
        (self.state / "artifacts" / "evidence.json").write_text("{}", encoding="utf-8")
        self.assertEqual("ENGINE_STOPPED", installation_status(self.settings)["status"])
        removed = uninstall(self.settings, self.profile, self.executable, self.client)
        self.assertEqual("REMOVED", removed["status"])
        self.assertFalse(self.service["destination"].exists())
        self.assertTrue((self.state / "state.db").exists())
        self.assertTrue((self.state / "artifacts" / "evidence.json").exists())
        self.assertEqual(yaml.safe_load(self.original), yaml.safe_load(self.profile.read_text(encoding="utf-8")))
        self.assertIn("# operator", self.profile.read_text(encoding="utf-8"))
        status = installation_status(self.settings)
        self.assertEqual("REMOVED", status["status"])
        self.assertTrue(status["state_preserved"])
        self.assertEqual("INSTALLED", self.install()["status"])

    def test_uninstall_refuses_while_engine_runs_and_keeps_changed_service_files(self):
        from opsctl.install import installation_status, uninstall
        from opsctl.ipc import EngineLock
        self.install()
        before = self.profile.read_bytes()
        with EngineLock(self.state / "engine.lock"):
            self.assertEqual("ENGINE_RUNNING_OR_UNRESPONSIVE", installation_status(self.settings)["status"])
            with self.assertRaises(FactoryError) as error:
                uninstall(self.settings, self.profile, self.executable, self.client)
            self.assertEqual("ENGINE_ALREADY_RUNNING", error.exception.code)
        self.assertEqual(before, self.profile.read_bytes())
        self.service["destination"].write_bytes(b"operator edited")
        result = uninstall(self.settings, self.profile, self.executable, self.client)
        self.assertEqual("PRESERVED_CHANGED", result["service"]["status"])
        self.assertEqual(b"operator edited", self.service["destination"].read_bytes())

    def test_upgrade_backs_up_migrates_and_rolls_back_on_failure(self):
        import sqlite3
        from contextlib import closing
        from unittest.mock import patch
        from opsctl import state
        from opsctl.install import upgrade
        from opsctl.state import SCHEMA_VERSION, Store
        with patch.object(state, "MIGRATIONS", state.MIGRATIONS[:-1]), \
                patch.object(state, "SCHEMA_VERSION", SCHEMA_VERSION - 1):
            store = Store(self.state / "state.db")  # The previous package's schema.
        with closing(sqlite3.connect(store.path)) as db:
            db.execute("CREATE TABLE marker(value TEXT)")
            db.execute("INSERT INTO marker VALUES('kept')")
            db.commit()
        key = self.root / "private" / "backup.key"
        with patch.object(state, "MIGRATIONS", state.MIGRATIONS + ("999_missing.sql",)), \
                patch.object(state, "SCHEMA_VERSION", SCHEMA_VERSION + 1):
            failed = upgrade(self.settings, backup_key_file=key, backup_dir=self.root / "backups")
        self.assertEqual(("FAILED", True), (failed["status"], failed["rolled_back"]))
        with closing(sqlite3.connect(store.path)) as db:
            self.assertEqual(SCHEMA_VERSION - 1, db.execute("PRAGMA user_version").fetchone()[0])
            self.assertEqual("kept", db.execute("SELECT value FROM marker").fetchone()[0])
        self.assertTrue(Path(failed["backup"]["path"]).is_file())
        result = upgrade(self.settings, backup_key_file=key, backup_dir=self.root / "backups")
        self.assertEqual(("UPGRADED", SCHEMA_VERSION - 1, SCHEMA_VERSION),
                         (result["status"], result["from_schema"], result["to_schema"]))
        self.assertEqual("ALREADY_CURRENT", upgrade(self.settings)["status"])
        from opsctl.recovery import restore_backup
        restored = restore_backup(Path(result["backup"]["path"]), self.root / "restored", key)
        with closing(sqlite3.connect(Path(restored["state_dir"]) / "state.db")) as db:
            self.assertEqual(SCHEMA_VERSION - 1, db.execute("PRAGMA user_version").fetchone()[0])

    def test_upgrade_refuses_newer_schema_and_running_engine(self):
        import sqlite3
        from contextlib import closing
        from opsctl.install import upgrade
        from opsctl.ipc import EngineLock
        from opsctl.state import Store
        store = Store(self.state / "state.db")
        with EngineLock(self.state / "engine.lock"):
            with self.assertRaises(FactoryError) as error:
                upgrade(self.settings)
            self.assertEqual("ENGINE_ALREADY_RUNNING", error.exception.code)
        with closing(sqlite3.connect(store.path)) as db:
            db.execute("PRAGMA user_version = 99")
            db.commit()
        with self.assertRaises(FactoryError) as error:
            upgrade(self.settings)
        self.assertEqual("SCHEMA_MISMATCH", error.exception.code)


class BridgeInstallTests(unittest.TestCase):
    """The ACP gateway path installs the HTTP bridge as its own launchd service, without a Hermes profile."""

    def setUp(self):
        LifecycleTests.setUp(self)  # Reuse the fixture without re-running the lifecycle tests.
        self.bridge = dict(destination=self.root / "bridge.plist", executable="/opt/factory/bin/factory-bridge",
            config_file="/opt/factory/client.yaml", token_file="/Users/factorybridge/origin.token", host="127.0.0.1", port=8765, user="factorybridge",
            group="factorybridge", home="/Users/factorybridge", allowed_hosts=["host.lima.internal:8765"])

    def tearDown(self):
        self.tmp.cleanup()

    def install_bridge(self, profile=None):
        from opsctl.install import install
        return install(self.settings, profile, self.executable, self.client, service=self.service, bridge=self.bridge)

    def test_bridge_install_needs_no_hermes_profile_and_is_idempotent(self):
        from opsctl.install import installation_status
        first = self.install_bridge()

        self.assertEqual("INSTALLED", first["status"])
        self.assertIsNone(first["hermes"])
        self.assertEqual("PREPARED", first["bridge"]["status"])
        self.assertEqual(self.original, self.profile.read_text(encoding="utf-8"))
        self.assertTrue(self.client.exists())
        data = plistlib.loads(self.bridge["destination"].read_bytes())
        self.assertEqual("com.software-factory.bridge", data["Label"])
        self.assertEqual("factorybridge", data["UserName"])
        self.assertEqual(["/opt/factory/bin/factory-bridge", "--config", "/opt/factory/client.yaml",
                          "--token-file", "/Users/factorybridge/origin.token", "--host", "127.0.0.1",
                          "--port", "8765", "--allowed-host", "host.lima.internal:8765"], data["ProgramArguments"])
        self.assertEqual("ALREADY_PREPARED", self.install_bridge()["bridge"]["status"])
        record = installation_status(self.settings)["record"]
        self.assertEqual(str(self.bridge["destination"].resolve()), record["bridge_file"])
        self.assertIsNone(record["hermes_profile"])

    def test_uninstall_removes_the_bridge_and_keeps_a_changed_bridge_file(self):
        from opsctl.install import uninstall
        self.install_bridge()

        removed = uninstall(self.settings, None, self.executable, self.client)

        self.assertEqual("REMOVED", removed["bridge"]["status"])
        self.assertIsNone(removed["hermes"])
        self.assertFalse(self.bridge["destination"].exists())
        self.install_bridge()
        self.bridge["destination"].write_bytes(b"operator edited")
        self.assertEqual("PRESERVED_CHANGED", uninstall(self.settings, None, self.executable, self.client)["bridge"]["status"])

    def test_uninstall_without_profile_uses_the_recorded_hermes_profile(self):
        from opsctl.install import uninstall
        self.install_bridge(profile=self.profile)

        removed = uninstall(self.settings, None, self.executable, self.client)

        self.assertEqual("REMOVED", removed["hermes"]["status"])
        self.assertEqual(yaml.safe_load(self.original), yaml.safe_load(self.profile.read_text(encoding="utf-8")))

    def test_existing_conflicting_file_is_detected_before_anything_is_written(self):
        self.bridge["destination"].write_bytes(b"someone else's bridge")

        with self.assertRaises(FactoryError) as error:
            self.install_bridge(profile=self.profile)

        self.assertEqual("CONFIG_CONFLICT", error.exception.code)
        self.assertEqual(self.original, self.profile.read_text(encoding="utf-8"))
        self.assertFalse(self.client.exists())
        self.assertFalse(self.service["destination"].exists())

    def test_uninstall_tolerates_a_recorded_profile_that_was_deleted(self):
        from opsctl.install import uninstall
        self.install_bridge(profile=self.profile)
        self.profile.unlink()

        removed = uninstall(self.settings, None, self.executable, self.client)

        self.assertEqual("ALREADY_REMOVED", removed["hermes"]["status"])
        self.assertEqual("REMOVED", removed["bridge"]["status"])

    def test_reinstall_without_profile_keeps_tracking_the_recorded_profile(self):
        from opsctl.install import uninstall
        self.install_bridge(profile=self.profile)
        self.install_bridge()

        removed = uninstall(self.settings, None, self.executable, self.client)

        self.assertEqual("REMOVED", removed["hermes"]["status"])
        self.assertEqual(yaml.safe_load(self.original), yaml.safe_load(self.profile.read_text(encoding="utf-8")))

    def test_install_needs_a_profile_a_service_or_a_bridge(self):
        from opsctl.install import install
        with self.assertRaises(FactoryError):
            install(self.settings, None, self.executable, self.client)
        self.assertFalse(self.client.exists())

    def test_bridge_definition_is_refused_when_unsafe(self):
        unsafe = [{"user": "agentops"}, {"user": "root"}, {"host": "0.0.0.0"}, {"token_file": "origin.token"},
                  {"port": 0}, {"port": True}, {"port": "8765"}, {"port": 1.5},
                  {"executable": "/opt/../bin/factory-bridge"}, {"config_file": "client.yaml"}]
        original = self.bridge
        for change in unsafe:
            self.bridge = {**original, **change}
            with self.assertRaises(FactoryError, msg=str(change)):
                self.install_bridge()
        self.bridge = original
        self.assertFalse(self.bridge["destination"].exists())


class InstallCommandTests(unittest.TestCase):
    def test_install_command_passes_bridge_options_without_a_profile(self):
        import contextlib
        import io
        from unittest.mock import patch

        from opsctl.cli import main
        args = ["--config", "settings.yaml", "install", "--bridge-file", "/Library/LaunchDaemons/bridge.plist",
                "--bridge-executable", "/opt/factory/bin/factory-bridge", "--bridge-token-file", "/Users/b/origin.token",
                "--bridge-host", "127.0.0.1", "--bridge-port", "8765", "--bridge-user", "factorybridge",
                "--bridge-group", "factorybridge", "--bridge-home", "/Users/b", "--bridge-allowed-host", "host.lima.internal:8765"]
        with patch("opsctl.install.install", return_value={"status": "INSTALLED"}) as install, \
                contextlib.redirect_stdout(io.StringIO()):
            main(args)

        self.assertIsNone(install.call_args.args[1])
        bridge = install.call_args.kwargs["bridge"]
        self.assertEqual(Path("/Library/LaunchDaemons/bridge.plist"), bridge["destination"])
        self.assertEqual(8765, bridge["port"])
        self.assertEqual(["host.lima.internal:8765"], bridge["allowed_hosts"])
        self.assertEqual(str(Path("client.yaml").resolve()), bridge["config_file"])
        self.assertIsNone(install.call_args.kwargs["service"])

    def test_bridge_options_without_a_bridge_file_are_refused(self):
        import contextlib
        import io
        from unittest.mock import patch

        from opsctl.cli import main
        with patch("opsctl.install.install") as install, contextlib.redirect_stderr(io.StringIO()), \
                self.assertRaises(SystemExit) as exit_code:
            main(["--config", "settings.yaml", "install", "--profile", "hermes.yaml", "--bridge-host", "0.0.0.0"])

        self.assertEqual(1, exit_code.exception.code)
        install.assert_not_called()
