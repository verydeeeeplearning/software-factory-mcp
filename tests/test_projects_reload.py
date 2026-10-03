import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml
from support import fixture, save_config

from opsctl import config
from opsctl.cli import main, register
from opsctl.engine import Engine
from opsctl.models import PrincipalBinding


class ProjectReloadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.project = fixture(self.root)
        self.path = save_config(self.root, self.project)
        self.engine = Engine(config.settings(self.path), config_path=self.path)

    def tearDown(self):
        self.temp.cleanup()

    def write_project(self, name: str, project_id: str) -> Path:
        data = self.project.model_dump(mode="json")
        data["project_id"] = project_id
        target = self.root / name
        target.write_text(yaml.safe_dump(data), encoding="utf-8")
        return target

    def update_settings(self, **changes) -> None:
        data = yaml.safe_load(self.path.read_text(encoding="utf-8"))
        data.update(changes)
        self.path.write_text(yaml.safe_dump(data), encoding="utf-8")

    def set_project_files(self, files: list[Path]) -> None:
        self.update_settings(projects=[str(f) for f in files])

    def doctor_ids(self) -> list[str]:
        return self.engine.handle("factory_doctor", {"project_id": None})["project_ids"]

    def test_reload_adds_newly_registered_project_without_restart(self):
        register(self.path, self.write_project("second.yaml", "second"))

        result = self.engine.handle("operator_reload_projects", {})

        self.assertEqual("RELOADED", result["status"])
        self.assertEqual(["second"], result["added"])
        self.assertEqual([], result["removed"])
        self.assertEqual(["fixture", "second"], sorted(self.doctor_ids()))
        self.assertEqual("second", self.engine.project("second").project_id)

    def test_invalid_project_file_keeps_previous_project_set(self):
        broken = self.root / "broken.yaml"
        broken.write_text("project_id: [not, valid]\n", encoding="utf-8")
        self.set_project_files([self.root / "project.yaml", broken])
        before = list(self.engine.config.projects)

        result = self.engine.handle("operator_reload_projects", {})

        self.assertEqual("INVALID_INPUT", result["error"]["code"])
        self.assertEqual(before, self.engine.config.projects)
        self.assertEqual(["fixture"], self.doctor_ids())

    def test_missing_project_file_is_reported_and_keeps_previous_project_set(self):
        self.set_project_files([self.root / "project.yaml", self.root / "missing.yaml"])

        result = self.engine.handle("operator_reload_projects", {})

        self.assertEqual("INVALID_INPUT", result["error"]["code"])
        self.assertIn("not found", result["summary"])
        self.assertEqual(["fixture"], self.doctor_ids())

    def test_only_the_engine_owner_can_reload(self):
        self.engine.config.principals = [PrincipalBinding(principal_id="ops", roles=["operator"], peer_uids=[1002])]

        denied = self.engine.handle("operator_reload_projects", {}, {"uid": 1002})

        self.assertEqual("NOT_AUTHORIZED", denied["error"]["code"])

    def test_reload_takes_no_arguments(self):
        result = self.engine.handle("operator_reload_projects", {"project_id": "fixture"})

        self.assertEqual("INVALID_INPUT", result["error"]["code"])

    def test_removing_a_project_with_unfinished_jobs_is_refused(self):
        self.engine.handle("factory_plan", {"project_id": "fixture", "objective": "Fix add", "request_id": "plan-1"})
        self.set_project_files([self.write_project("second.yaml", "second")])

        result = self.engine.handle("operator_reload_projects", {})

        self.assertEqual("INVALID_STATE", result["error"]["code"])
        self.assertEqual(["fixture"], self.doctor_ids())

    def test_reload_reports_settings_that_still_need_a_restart(self):
        self.update_settings(worker_slots=2)

        result = self.engine.handle("operator_reload_projects", {})

        self.assertEqual("RELOADED", result["status"])
        self.assertTrue(result["restart_required"])
        self.assertEqual(1, self.engine.config.worker_slots)

    def test_reload_without_a_settings_file_is_refused(self):
        engine = Engine(config.settings(self.path))

        result = engine.handle("operator_reload_projects", {})

        self.assertEqual("INVALID_STATE", result["error"]["code"])


class ReloadCommandTests(unittest.TestCase):
    def test_reload_command_calls_the_engine_operator_method(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = save_config(root, fixture(root))
            output = io.StringIO()
            with patch("opsctl.cli.call", return_value={"schema_version": "1", "status": "RELOADED"}) as call, \
                    contextlib.redirect_stdout(output):
                main(["--config", str(path), "reload"])

        self.assertEqual("operator_reload_projects", call.call_args.args[1])
        self.assertEqual({}, call.call_args.args[2])
        self.assertEqual("RELOADED", json.loads(output.getvalue())["status"])


if __name__ == "__main__":
    unittest.main()
