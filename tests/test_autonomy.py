import tempfile
import unittest
from pathlib import Path

from pydantic import ValidationError
from support import fixture, save_config

from opsctl import config
from opsctl.engine import Engine
from opsctl.models import Project


class AutonomyPolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.project = fixture(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def with_autonomy(self, autonomy: dict) -> Project:
        return Project.model_validate({**self.project.model_dump(mode="json"), "autonomy": autonomy})

    def test_default_autonomy_keeps_existing_config_digests(self):
        data = self.project.model_dump(mode="json")

        self.assertNotIn("autonomy", data)
        self.assertEqual(config.digest(self.project), config.digest(Project.model_validate(data)))
        self.assertEqual(0, self.project.autonomy.level)
        self.assertFalse(self.project.autonomy.human_merge_required)

    def assert_rejected_at(self, autonomy: dict, location: tuple) -> None:
        with self.assertRaises(ValidationError) as raised:
            self.with_autonomy(autonomy)
        self.assertIn(location, [error["loc"] for error in raised.exception.errors()])

    def test_levels_above_draft_pull_requests_are_not_accepted_yet(self):
        self.assert_rejected_at({"level": 1}, ("autonomy", "level"))

    def test_human_merge_requirement_is_recorded_at_level_zero(self):
        project = self.with_autonomy({"level": 0, "human_merge_required": True})

        self.assertTrue(project.autonomy.human_merge_required)
        # A non-default policy is part of the configuration digest.
        self.assertIn("autonomy", project.model_dump(mode="json"))
        self.assertNotEqual(config.digest(self.project), config.digest(project))

    def test_unknown_autonomy_fields_are_rejected(self):
        self.assert_rejected_at({"level": 0, "auto_merge": True}, ("autonomy", "auto_merge"))

    def test_doctor_reports_each_readable_project_autonomy(self):
        engine = Engine(config.settings(save_config(self.root, self.project)))

        report = engine.handle("factory_doctor", {"project_id": None})

        self.assertEqual({"fixture": {"level": 0, "human_merge_required": False}}, report["autonomy"])


if __name__ == "__main__":
    unittest.main()
