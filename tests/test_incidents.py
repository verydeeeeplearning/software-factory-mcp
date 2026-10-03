import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from support import fixture, save_config

from opsctl import config, worker
from opsctl.engine import Engine
from opsctl.incidents import fingerprint, scrub
from opsctl.models import Command, GitHubConfig, PlanResult
from opsctl.workspace import git

REGRESSION = "from example import add\nassert add(2, 3) == 5\n"


def incident_plan(criteria=("check", "regression")):
    return PlanResult(objective="Fix incident", risk="low", questions=[],
        acceptance_criteria=[{"id": "AC-1", "description": "Regression passes", "command_ids": list(criteria)}],
        tasks=[{"task_id": "fix", "objective": "Add regression test then fix", "allowed_paths": ["*.py"],
                "dependencies": [], "test_command_ids": ["check", "regression"]}])


class ScrubTests(unittest.TestCase):
    def test_fingerprint_ignores_volatile_values_and_scrub_removes_customer_data(self):
        a = "Traceback\n  File \"/srv/app/build-1234/orders.py\", line 88\nValueError: order 99812 failed at 0x7f3a9c"
        b = "Traceback\n  File \"C:\\\\work\\\\build-77\\\\orders.py\", line 91\nValueError: order 12 failed at 0x11ab22"
        self.assertEqual(fingerprint(a), fingerprint(b))
        self.assertNotEqual(fingerprint(a), fingerprint("KeyError: 'sku'"))
        text, count = scrub("user jane.doe@example.com called +1 (555) 010-9999 from 10.2.3.4 card 4111111111111111")
        self.assertEqual(4, count)
        for raw in ("jane.doe", "555", "10.2.3.4", "4111"):
            self.assertNotIn(raw, text)


class IncidentEngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="factory-incident-")
        self.root = Path(self.tmp.name)
        self.project = fixture(self.root)
        self.project.test_commands.append(Command(id="regression", argv=[sys.executable, "test_regression.py"]))
        self.project.incidents = {"regression_command_id": "regression", "test_paths": ["test_*.py"]}
        self.engine = Engine(config.settings(save_config(self.root, self.project)))

    def tearDown(self):
        self.tmp.cleanup()

    def ingest(self, excerpt="AssertionError: add(2, 3) returned -1", **extra):
        return self.engine.handle("incident_ingest", {"project_id": "fixture", "source": "log",
                                                      "title": "Checkout total wrong", "excerpt": excerpt, **extra})

    def triage(self, incident_id, plan=None):
        response = self.engine.handle("incident_triage", {"incident_id": incident_id, "request_id": "triage"})
        job = self.engine.store.claim("test", 30, {"fixture": 2})
        with patch("opsctl.worker.execute", new=AsyncMock(return_value=(plan or incident_plan(), {"exit_code": 0}))):
            asyncio.run(self.engine.execute(job))
        return response, self.engine.store.job(job["job_id"])["result"]["plan_result"]

    def implement(self, refs, files):
        started = self.engine.handle("factory_start", {"plan_id": refs["plan_id"], "plan_version": 1, "idempotency_key": "s"})

        async def coding(profile, worktree, *args, **kwargs):
            for name, content in files.items():
                (worktree / name).write_text(content, encoding="utf-8")
            return worker.ImplementationResult(completed=True, summary="done", known_limits=[]), {"exit_code": 0}
        with patch("opsctl.worker.execute", new=coding):
            for _ in range(2):
                job = self.engine.store.claim("test", 30, {"fixture": 2})
                if job:
                    asyncio.run(self.engine.execute(job))
        return self.engine.store.job(started["job_id"])

    def test_ingest_blocks_secrets_redacts_customer_data_and_deduplicates(self):
        denied = self.ingest("token ghp_" + "a" * 30)
        self.assertEqual("INVALID_INPUT", denied["error"]["code"])
        self.assertEqual([], self.engine.handle("incident_status", {"project_id": "fixture"})["incidents"])
        first = self.ingest("AssertionError at /srv/a/1/x.py: total 10 for bob@example.com")
        second = self.ingest("AssertionError at /srv/b/2/x.py: total 99 for amy@example.com")
        self.assertEqual(first["incident_id"], second["incident_id"])
        self.assertEqual(2, second["occurrences"])
        self.assertEqual(2, second["customer_data_redacted"])  # Cumulative across occurrences.
        self.assertNotIn("example.com", json.dumps(second))
        other = self.ingest("KeyError: 'sku'")
        self.assertNotEqual(first["incident_id"], other["incident_id"])
        self.assertEqual("INVALID_INPUT", self.ingest("x", reference="file:///etc/passwd")["error"]["code"])

    def test_regression_first_fix_is_reproduced_at_base_and_proposed_as_draft(self):
        incident = self.ingest()
        response, refs = self.triage(incident["incident_id"])
        self.assertEqual("TRIAGED", self.engine.handle("incident_triage", {"incident_id": incident["incident_id"],
                                                                         "request_id": "again"})["status"])
        objective = self.engine.store.job(response["job_id"])["payload"]["objective"]
        self.assertIn("fails on the current base", objective)
        final = self.implement(refs, {"test_regression.py": REGRESSION, "example.py": "def add(a, b):\n    return a + b\n"})
        self.assertEqual("SUCCEEDED", final["status"], final["result"])
        reproduction = final["result"]["final_verification"]["reproduction"]
        self.assertEqual((True, ["test_regression.py"]), (reproduction["reproduced"], reproduction["overlay_paths"]))
        self.assertNotEqual(0, reproduction["base_exit_code"])
        status = self.engine.handle("incident_status", {"project_id": "fixture", "incident_id": incident["incident_id"]})
        self.assertEqual(("FIX_PROPOSED", final["job_id"]), (status["status"], status["implementation_job_id"]))
        self.assertIn("return a - b", (self.project.repository / "example.py").read_text())  # Never merged.

    def test_unreproduced_or_missing_regression_test_blocks_for_more_evidence(self):
        incident = self.ingest()
        _, refs = self.triage(incident["incident_id"])
        passing = "assert True\n"
        final = self.implement(refs, {"test_regression.py": passing, "example.py": "def add(a, b):\n    return a + b\n"})
        self.assertEqual(("BLOCKED", "REPRODUCTION_NOT_CONFIRMED"), (final["status"], final["result"]["error_code"]))
        self.assertEqual("provide_incident_evidence", final["result"]["next_action"])
        status = self.engine.handle("incident_status", {"project_id": "fixture", "incident_id": incident["incident_id"]})
        self.assertEqual("NEEDS_EVIDENCE", status["status"])

    def test_incident_plan_must_gate_on_the_regression_command(self):
        incident = self.ingest()
        _, refs = self.triage(incident["incident_id"], incident_plan(criteria=("check",)))
        refused = self.engine.handle("factory_start", {"plan_id": refs["plan_id"], "plan_version": 1, "idempotency_key": "s"})
        self.assertEqual("INVALID_INPUT", refused["error"]["code"])

    def test_failed_required_ci_is_ingested_once_per_signature(self):
        self.project.allowed_remote = "https://github.com/fixture/example.git"
        git(self.project.repository, "remote", "add", "origin", self.project.allowed_remote)
        self.project.github = GitHubConfig(owner="fixture", repository="example", app_id=1, installation_id=2,
                                           private_key_file=self.root / "absent.pem", required_checks=["tests"])
        engine = Engine(config.settings(save_config(self.root, self.project)))
        for sha in ("a" * 40, "b" * 40):
            job = engine.store.enqueue("fixture", "local-operator", "plan", sha, {"objective": "x", "base_sha": sha,
                                       "config_digest": config.digest(self.project)})
            with engine.store.transaction() as db:
                db.execute("INSERT INTO publications VALUES(?,?,?)", (job["job_id"], json.dumps({"result_sha": sha,
                    "ci": {"status": "pending", "result_sha": sha}}), 0))
                db.execute("UPDATE jobs SET payload_json=? WHERE job_id=?", (json.dumps(
                    {"objective": "x", "base_sha": sha, "config_digest": config.digest(self.project)}), job["job_id"]))
        client = Mock()
        client.ci.side_effect = lambda sha: {"status": "failed", "result_sha": sha, "failed": ["tests"], "missing": [],
            "checks": [{"name": "tests", "url": "https://github.com/fixture/example/runs/1", "conclusion": "failure"}]}
        with patch("opsctl.engine.GitHub", return_value=client):
            engine.poll_ci()
            engine.poll_ci()
        incidents = engine.handle("incident_status", {"project_id": "fixture"})["incidents"]
        self.assertEqual(1, len(incidents))
        self.assertEqual(("ci", 2), (incidents[0]["source"], incidents[0]["occurrences"]))


if __name__ == "__main__":
    unittest.main()
