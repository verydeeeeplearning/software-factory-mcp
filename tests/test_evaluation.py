import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import yaml
from support import fixture, plan_result, save_config

from opsctl import config, worker
from opsctl.engine import Engine
from opsctl.models import PrincipalBinding
from opsctl.workspace import head

FIX = "def add(a, b):\n    return a + b\n"


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="factory-eval-")
        self.root = Path(self.tmp.name)
        self.project = fixture(self.root)
        self.project.read_principals = ["local-operator", "erin"]
        self.project.operate_principals = ["local-operator"]
        self.project.evaluation = {"holdout": [{"case_id": "add", "objective": "Fix add", "base_sha": head(self.project),
            "allowed_paths": ["*.py"], "test_command_ids": ["check"]}], "canary_fraction": 1.0, "canary_jobs": 2}
        self.engine = self.make_engine()

    def tearDown(self):
        self.tmp.cleanup()

    def make_engine(self):
        path = save_config(self.root, self.project)
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        data["principals"] = [PrincipalBinding(principal_id="erin", roles=["engineering"], peer_uids=[2001]).model_dump(mode="json")]
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        return Engine(config.settings(path))

    def call(self, method, caller=None, **arguments):
        return self.engine.handle(method, arguments, caller)

    def implement_job(self, key, status="SUCCEEDED", policy=None):
        payload = {"plan": plan_result().model_dump(mode="json"), "base_sha": "0" * 40, "config_digest": "x", "payload_digest": key}
        if policy:
            payload["worker_policy"] = policy
        job = self.engine.store.enqueue("fixture", "local-operator", "implement", key, payload, plan_id="PLAN-" + key, plan_version=1)
        with self.engine.store.transaction() as db:
            db.execute("UPDATE jobs SET status=?,updated_at=? WHERE job_id=?", (status, time.time(), job["job_id"]))
        return job["job_id"]

    def evaluated_candidate(self, candidate_fixes=True):
        proposed = self.call("evaluation_propose", project_id="fixture",
                             policy={"version": "v2", "prompt_preamble": "CANDIDATE: write minimal fixes."})
        self.assertEqual("PROPOSED", proposed["status"])
        replay = self.call("evaluation_replay", candidate_id=proposed["candidate_id"], request_id="r1")
        job = self.engine.store.claim("test", 30, {"fixture": 2})
        self.assertEqual(replay["job_id"], job["job_id"])
        seen = []

        async def fake(profile, worktree, prompt, model, *args, **kwargs):
            seen.append(kwargs.get("stage"))
            if ("CANDIDATE" in prompt) == candidate_fixes:
                (worktree / "example.py").write_text(FIX, encoding="utf-8")
            return worker.ImplementationResult(completed=True, summary="x", known_limits=[]), {"exit_code": 0, "wall_seconds": 2}
        with patch("opsctl.worker.execute", new=fake):
            asyncio.run(self.engine.execute(job))
        self.assertEqual({"replay-add-baseline", "replay-add-candidate"}, set(seen))
        return proposed["candidate_id"]

    def test_feedback_records_link_to_job_and_policy_without_raw_text(self):
        job_id = self.implement_job("a", policy={"version": "v1", "prompt_preamble": "", "model": None})
        record = self.call("evaluation_record", job_id=job_id, kind="human_fix", changed_paths=["example.py"],
                           lines_changed=3, note="Reviewer fixed rounding")
        self.assertEqual(("v1", "human_fix"), (record["policy_version"], record["kind"]))
        self.assertEqual("INVALID_INPUT", self.call("evaluation_record", job_id=job_id, kind="human_fix",
                                                    note="token ghp_" + "a" * 30)["error"]["code"])
        self.assertEqual("NOT_AUTHORIZED", self.call("evaluation_record", {"uid": 2001}, job_id=job_id,
                                                     kind="ui_acceptance", accepted=True)["error"]["code"])

    def test_holdout_replay_compares_candidate_with_active_policy(self):
        candidate = self.evaluated_candidate()
        status = self.call("evaluation_status", project_id="fixture", candidate_id=candidate)
        self.assertEqual("EVALUATED", status["status"])
        summary = status["result"]["replay"]
        self.assertEqual((1, 0, []), (summary["candidate"]["passed"], summary["baseline"]["passed"], summary["regressions"]))
        self.assertIn("return a - b", (self.project.repository / "example.py").read_text())

    def test_promotion_needs_operator_and_a_clean_replay(self):
        proposed = self.call("evaluation_propose", project_id="fixture", policy={"version": "v3"})
        self.assertEqual("INVALID_STATE", self.call("evaluation_promote", candidate_id=proposed["candidate_id"],
                                                    action="canary")["error"]["code"])
        regressed = self.evaluated_candidate(candidate_fixes=False)
        refused = self.call("evaluation_promote", candidate_id=regressed, action="canary")
        self.assertEqual("EVALUATION_REGRESSION", refused["error"]["code"])
        self.assertEqual("NOT_AUTHORIZED", self.call("evaluation_promote", {"uid": 2001}, candidate_id=regressed,
                                                     action="canary")["error"]["code"])

    def test_canary_rolls_back_on_worse_results_and_activation_needs_approval(self):
        candidate = self.evaluated_candidate()
        self.assertEqual("CANARY", self.call("evaluation_promote", candidate_id=candidate, action="canary")["status"])
        chosen = self.engine.evaluation.policy_for(self.engine.project("fixture"), "PLAN-new")
        self.assertEqual("v2", chosen["version"])
        policy = {"version": "v2", "prompt_preamble": "CANDIDATE: write minimal fixes.", "model": None}
        for key in ("b1", "b2"):
            self.implement_job(key)
        self.implement_job("c1", "FAILED", policy)
        self.implement_job("c2", "SUCCEEDED", policy)
        self.engine.poll_evaluation()
        status = self.call("evaluation_status", project_id="fixture", candidate_id=candidate)
        self.assertEqual(("ROLLED_BACK", 0.5, 1.0), (status["status"], status["result"]["canary"]["canary_rate"],
                                                      status["result"]["canary"]["baseline_rate"]))
        self.assertIsNone(self.engine.evaluation.policy_for(self.engine.project("fixture"), "PLAN-new"))

    def test_passed_canary_activates_only_by_explicit_operator_action(self):
        candidate = self.evaluated_candidate()
        self.call("evaluation_promote", candidate_id=candidate, action="canary")
        policy = {"version": "v2", "prompt_preamble": "CANDIDATE: write minimal fixes.", "model": None}
        self.implement_job("b1")
        for key in ("c1", "c2"):
            self.implement_job(key, "SUCCEEDED", policy)
        self.engine.poll_evaluation()
        self.assertEqual("CANARY_PASSED", self.call("evaluation_status", project_id="fixture", candidate_id=candidate)["status"])
        self.assertEqual("PROMOTED", self.call("evaluation_promote", candidate_id=candidate, action="activate")["status"])
        self.assertEqual("v2", self.engine.evaluation.policy_for(self.engine.project("fixture"), "PLAN-x")["version"])

    def test_implementation_prompt_uses_the_selected_policy(self):
        self.engine.handle("factory_plan", {"project_id": "fixture", "objective": "Fix add", "request_id": "p"})
        planning = self.engine.store.claim("test", 30, {"fixture": 2})
        with patch("opsctl.worker.execute", new=AsyncMock(return_value=(plan_result(), {"exit_code": 0}))):
            asyncio.run(self.engine.execute(planning))
        candidate = self.evaluated_candidate()
        self.call("evaluation_promote", candidate_id=candidate, action="canary")
        refs = self.engine.store.job(planning["job_id"])["result"]["plan_result"]
        started = self.engine.handle("factory_start", {"plan_id": refs["plan_id"], "plan_version": 1, "idempotency_key": "s"})
        self.assertEqual("v2", self.engine.store.job(started["job_id"])["payload"]["worker_policy"]["version"])
        prompts = []

        async def fake(profile, worktree, prompt, model, *args, **kwargs):
            prompts.append(prompt)
            (worktree / "example.py").write_text(FIX, encoding="utf-8")
            return worker.ImplementationResult(completed=True, summary="x", known_limits=[]), {"exit_code": 0}
        with patch("opsctl.worker.execute", new=fake):
            asyncio.run(self.engine.execute(self.engine.store.claim("test", 30, {"fixture": 2})))
        self.assertTrue(prompts[0].startswith("CANDIDATE: write minimal fixes."))

    def test_roi_report_combines_rework_review_time_escapes_and_usage(self):
        first = self.implement_job("a")
        self.implement_job("b", "FAILED")
        with self.engine.store.transaction() as db:
            db.execute("INSERT INTO publications VALUES(?,?,?)", (first, json.dumps({"result_sha": "f" * 40,
                       "ci": {"status": "green", "result_sha": "f" * 40}}), 0))
        self.call("evaluation_record", job_id=first, kind="ui_acceptance", accepted=True, review_minutes=12.5)
        self.call("evaluation_record", job_id=first, kind="human_fix", changed_paths=["example.py"], lines_changed=4)
        self.engine.incidents.record("fixture", "log", "Escaped", "ValueError: boom", "f" * 40)
        report = self.call("evaluation_report", project_id="fixture")
        baseline = report["policies"]["baseline"]
        self.assertEqual((2, 1, 0.5), (baseline["jobs"], baseline["succeeded"], baseline["success_rate"]))
        self.assertEqual((1.0, 12.5, 1), (baseline["rework_rate"], baseline["human_review_minutes"],
                                          baseline["regression_escapes"]))
        self.assertIn("worker_wall_seconds", baseline)


if __name__ == "__main__":
    unittest.main()
