"""Regressions for defects found in the M3–M6 review."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import yaml
from support import fixture, plan_result, save_config

from opsctl import config
from opsctl.engine import Engine
from opsctl.workspace import head


class IdentityAndStartTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="factory-fixes-")
        self.root = Path(self.tmp.name)
        self.project = fixture(self.root)
        self.project.evaluation = {"holdout": [{"case_id": "add", "objective": "Fix add", "base_sha": head(self.project),
                                                "allowed_paths": ["*.py"], "test_command_ids": ["check"]}],
                                   "canary_fraction": 1.0}

    def tearDown(self):
        self.tmp.cleanup()

    def engine(self, **extra):
        path = save_config(self.root, self.project)
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        data.update(extra)
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        return Engine(config.settings(path))

    def test_legacy_allowed_peer_uid_keeps_tool_access_without_operator_rights(self):
        engine = self.engine(allowed_peer_uids=[42])
        self.assertEqual("OK", engine.handle("factory_status", {"project_id": "fixture"}, {"uid": 42})["status"])
        self.assertEqual("NOT_AUTHORIZED", engine.handle("operator_pause", {}, {"uid": 42})["error"]["code"])
        self.assertEqual("NOT_AUTHORIZED", engine.handle("factory_status", {"project_id": "fixture"}, {"uid": 7})["error"]["code"])

    def test_repeated_start_after_a_policy_change_returns_the_same_job(self):
        engine = self.engine()
        engine.handle("factory_plan", {"project_id": "fixture", "objective": "Fix add", "request_id": "p"})
        planning = engine.store.claim("test", 30, {"fixture": 2})
        with patch("opsctl.worker.execute", new=AsyncMock(return_value=(plan_result(), {"exit_code": 0}))):
            asyncio.run(engine.execute(planning))
        refs = engine.store.job(planning["job_id"])["result"]["plan_result"]
        request = {"plan_id": refs["plan_id"], "plan_version": 1, "idempotency_key": "s"}
        first = engine.handle("factory_start", request)
        engine.evaluation.set_control("fixture", {"active": {"version": "v9", "prompt_preamble": "", "model": None},
                                                  "canary": None})
        again = engine.handle("factory_start", request)
        self.assertEqual(first["job_id"], again["job_id"])
        self.assertNotIn("worker_policy", engine.store.job(first["job_id"])["payload"])

    def test_changed_recipient_registration_does_not_replay_history(self):
        engine = self.engine()
        engine.store.sync_recipient("ops", "digest-1")
        engine.handle("factory_plan", {"project_id": "fixture", "objective": "Fix add", "request_id": "p"})
        engine.store.sync_recipient("ops", "digest-1")
        self.assertEqual(0, self._start(engine))
        engine.store.sync_recipient("ops", "digest-2")
        self.assertGreater(self._start(engine), 0)

    @staticmethod
    def _start(engine):
        with engine.store.transaction() as db:
            return db.execute("SELECT start_event_id FROM notification_recipients WHERE recipient_id='ops'").fetchone()[0]

    def test_incident_reference_keeps_no_query_or_customer_data(self):
        engine = self.engine()
        recorded = engine.incidents.record("fixture", "log", "x", "ValueError: boom", None,
                                           "https://logs.example/view/run?user=jane@example.com#frag")
        self.assertEqual(["https://logs.example/view/run"], recorded["references"])


if __name__ == "__main__":
    unittest.main()
