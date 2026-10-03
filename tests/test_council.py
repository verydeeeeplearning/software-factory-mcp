import asyncio
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import yaml
from pydantic import ValidationError
from support import fixture, plan_result, save_config

from opsctl import config, worker
from opsctl.council import evaluate
from opsctl.engine import Engine
from opsctl.models import (
    ApprovalPolicy,
    Command,
    GitHubConfig,
    PlannedTask,
    PrincipalBinding,
    Project,
    WorkerProfile,
)
from opsctl.policy import conflicts, scope
from opsctl.workspace import git

LATER = datetime.now(timezone.utc) + timedelta(days=1)


def binding(name, roles, github_ids=(), uids=(), stop=False):
    return PrincipalBinding(principal_id=name, roles=roles, github_ids=list(github_ids), peer_uids=list(uids),
                            emergency_stop=stop)


def decision(actor, kind="approve", at=None, ttl=600):
    at = time.time() if at is None else at
    return {"actor_id": actor, "decision": kind, "decided_at": at, "expires_at": at + ttl,
            "source_ref": f"https://github.com/fixture/example/issues/1#issuecomment-{actor}"}


def enqueue_scoped(engine, name, paths):
    """Queue an implementation Job whose single task is limited to ``paths``."""
    result = plan_result()
    result.tasks = [PlannedTask(task_id="fix", objective="x", allowed_paths=paths, test_command_ids=["check"])]
    payload = {"plan": result.model_dump(mode="json"), "base_sha": "0" * 40, "config_digest": "x", "payload_digest": name}
    return engine.store.enqueue("fixture", "local-operator", "implement", name, payload,
                                plan_id="PLAN-" + name, plan_version=1)["job_id"]


class QuorumTests(unittest.TestCase):
    def setUp(self):
        self.policy = ApprovalPolicy(version=1, rules=[{"role": "engineering"}, {"role": "product"}], expires_at=LATER)
        self.bindings = [binding("eng", ["engineering", "product"], [1, 11]), binding("pm", ["product"], [2]),
                         binding("sec", ["infra-security"], [3])]

    def test_distinct_people_must_fill_each_role(self):
        now = time.time()
        self.assertFalse(evaluate(self.policy, [decision(1)], self.bindings, now)["approved"])
        # One person with two roles and two GitHub accounts still fills one slot.
        alone = evaluate(self.policy, [decision(1), decision(11)], self.bindings, now)
        self.assertEqual(["product"], alone["missing_roles"])
        both = evaluate(self.policy, [decision(1), decision(2)], self.bindings, now)
        self.assertTrue(both["approved"])
        self.assertEqual({"eng": "engineering", "pm": "product"}, {a["principal_id"]: a["role"] for a in both["approvers"]})
        self.assertFalse(evaluate(self.policy, [decision(2), decision(3)], self.bindings, now)["approved"])
        self.assertFalse(evaluate(self.policy, [decision(1), decision(99)], self.bindings, now)["approved"])

    def test_rejection_expiry_and_policy_expiry(self):
        now = time.time()
        vetoed = evaluate(self.policy, [decision(1), decision(2), decision(3, "reject")], self.bindings, now)
        self.assertEqual(("REJECTED", ["sec"]), (vetoed["reason"], vetoed["rejected_by"]))
        changed = [decision(2, "reject", now - 10), decision(2, "approve", now - 5), decision(1)]
        self.assertTrue(evaluate(self.policy, changed, self.bindings, now)["approved"])
        stale = [decision(1, at=now - 700), decision(2)]
        self.assertFalse(evaluate(self.policy, stale, self.bindings, now)["approved"])
        expired = self.policy.model_copy(update={"expires_at": datetime.now(timezone.utc) - timedelta(seconds=1)})
        self.assertEqual("POLICY_EXPIRED", evaluate(expired, [decision(1), decision(2)], self.bindings, now)["reason"])


class ScopeTests(unittest.TestCase):
    def test_unrelated_paths_run_together_and_shared_resources_serialize(self):
        with tempfile.TemporaryDirectory(prefix="factory-scope-") as tmp:
            project = fixture(Path(tmp))
            project.contract_paths = ["api/**"]
            project.test_commands = [Command(id="check", argv=["x"]), Command(id="e2e", argv=["y"], exclusive=True)]
            a = scope(project, {"allowed_paths": ["src/a/**"]}, {"check"})
            b = scope(project, {"allowed_paths": ["src/b/**"]}, {"check"})
            self.assertFalse(conflicts(a, b))
            self.assertTrue(conflicts(a, scope(project, {"allowed_paths": ["src/a/x.py"]}, set())))
            self.assertTrue(conflicts(a, scope(project, {"allowed_paths": ["*.py"]}, set())))
            self.assertTrue(conflicts(scope(project, {"allowed_paths": ["api/v1/**"]}, set()),
                                      scope(project, {"allowed_paths": ["api/v2/**"]}, set())))
            self.assertTrue(conflicts(scope(project, None, {"e2e"}), scope(project, {"allowed_paths": ["src/b/**"]}, {"e2e"})))
            other = project.model_copy(update={"project_id": "other"})
            self.assertFalse(conflicts(a, scope(other, {"allowed_paths": ["src/a/**"]}, set())))

    def test_reviewer_must_differ_from_implementer(self):
        with tempfile.TemporaryDirectory(prefix="factory-scope-") as tmp:
            data = fixture(Path(tmp)).model_dump(mode="json")
            with self.assertRaises(ValidationError):
                Project.model_validate({**data, "reviewer": {"provider": "codex"}})
            Project.model_validate({**data, "reviewer": {"provider": "claude", "executable": "claude"}})


class EngineCouncilTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="factory-council-")
        self.root = Path(self.tmp.name)
        self.project = fixture(self.root)
        self.project.read_principals = ["local-operator", "alice", "bob"]
        self.project.operate_principals = ["local-operator", "alice"]

    def tearDown(self):
        self.tmp.cleanup()

    def engine(self, **settings):
        path = save_config(self.root, self.project)
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        data["principals"] = [binding("alice", ["engineering"], [101], [1001]).model_dump(mode="json"),
                              binding("bob", ["product"], [102], [1002], stop=True).model_dump(mode="json"),
                              binding("carol", ["product"], [103], [1003]).model_dump(mode="json")]
        data.update(settings)
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        return Engine(config.settings(path))

    def plan(self, engine, caller=None):
        response = engine.handle("factory_plan", {"project_id": "fixture", "objective": "Fix add", "request_id": "plan"}, caller)
        job = engine.store.claim("test", 30, {"fixture": 2})
        client = Mock()
        client.plan_issue.return_value = {"number": 1, "html_url": "https://github.com/fixture/example/issues/1"}
        with patch("opsctl.engine.GitHub", return_value=client), \
                patch("opsctl.worker.execute", new=AsyncMock(return_value=(plan_result(), {"exit_code": 0}))):
            asyncio.run(engine.execute(job))
        return response, engine.store.job(job["job_id"])["result"]["plan_result"], client

    def test_os_identities_map_to_principals_with_separate_permissions(self):
        engine = self.engine()
        alice, bob, stranger = {"uid": 1001}, {"uid": 1002}, {"uid": 4242}
        response, _, _ = self.plan(engine, alice)
        self.assertEqual("alice", engine.store.job(response["job_id"])["principal"])
        self.assertEqual("OK", engine.handle("factory_status", {"project_id": "fixture"}, bob)["status"])
        denied = engine.handle("factory_plan", {"project_id": "fixture", "objective": "x", "request_id": "b"}, bob)
        self.assertEqual("NOT_AUTHORIZED", denied["error"]["code"])
        cancel = engine.handle("factory_cancel", {"job_id": response["job_id"], "reason": "x", "expected_version": 1}, bob)
        self.assertEqual("NOT_AUTHORIZED", cancel["error"]["code"])
        self.assertEqual("NOT_AUTHORIZED", engine.handle("factory_status", {"project_id": "fixture"}, stranger)["error"]["code"])
        self.assertEqual("NOT_AUTHORIZED", engine.handle("operator_stop", {}, alice)["error"]["code"])
        self.assertEqual("NOT_AUTHORIZED", engine.handle("operator_pause", {}, {"uid": 1003})["error"]["code"])
        self.assertEqual("PAUSED", engine.handle("operator_pause", {}, bob)["status"])
        self.assertEqual("NOT_AUTHORIZED", engine.handle("operator_unpause", {}, bob)["error"]["code"])
        self.assertTrue(engine.store.dispatch_paused())
        self.assertEqual("UNPAUSED", engine.handle("operator_unpause", {})["status"])

    def test_council_quorum_controls_start_and_rejects_one_person_or_expired_policy(self):
        self.project.allowed_remote = "https://github.com/fixture/example.git"
        git(self.project.repository, "remote", "add", "origin", self.project.allowed_remote)
        self.project.github = GitHubConfig(owner="fixture", repository="example", app_id=1, installation_id=2,
                                           private_key_file=self.root / "absent.pem")
        self.project.approval_policy = ApprovalPolicy(version=1, rules=[{"role": "engineering"}, {"role": "product"}],
                                                      expires_at=LATER)
        engine = self.engine()
        _, refs, client = self.plan(engine)
        request = {"plan_id": refs["plan_id"], "plan_version": 1, "idempotency_key": "start"}
        client.plan_decisions.return_value = [decision(101)]
        with patch("opsctl.engine.GitHub", return_value=client):
            engine.poll_approvals()
        missing = engine.handle("factory_start", request)
        self.assertEqual("APPROVAL_REQUIRED", missing["error"]["code"])
        self.assertIn("product", missing["summary"])
        self.assertEqual({101, 102, 103}, client.plan_decisions.call_args.args[3])
        client.plan_decisions.return_value = [decision(101), decision(102)]
        engine.last_approval_poll = 0
        with patch("opsctl.engine.GitHub", return_value=client):
            engine.poll_approvals()
        self.assertEqual("QUEUED", engine.handle("factory_start", request)["status"])
        job = engine.store.claim("test", 30, {"fixture": 2})
        client.plan_decisions.return_value = [decision(101), decision(102), decision(103, "reject")]
        coding = AsyncMock()
        with patch("opsctl.engine.GitHub", return_value=client), patch("opsctl.worker.execute", new=coding):
            asyncio.run(engine.execute(job))
        coding.assert_not_called()
        self.assertEqual("BLOCKED", engine.store.job(job["job_id"])["status"])

    def test_two_slots_run_unrelated_tasks_and_serialize_overlapping_scope(self):
        self.project.allowed_paths = ["src/a/**", "src/b/**", "*.py"]
        engine = self.engine(worker_slots=2)
        jobs = [enqueue_scoped(engine, name, paths)
                for name, paths in (("a", ["src/a/**"]), ("b", ["src/b/**"]), ("c", ["src/a/x.py"]))]

        async def scenario():
            gate = asyncio.Event()

            async def hold(job):
                await gate.wait()
                engine.store.finish_run(job["run_id"], {"exit_code": 0})
            with patch.object(engine, "execute", side_effect=hold):
                started = engine.dispatch([])
                self.assertEqual(jobs[:2], [j["job_id"] for j in started])
                self.assertEqual([], engine.dispatch([]))  # Slots full.
                gate.set()
                await asyncio.gather(*(task for task, _ in engine.active.values()))
                engine.reap()
                engine.store.change(jobs[0], "SUCCEEDED")
                engine.store.change(jobs[1], "SUCCEEDED")
                gate.clear()
                self.assertEqual([jobs[2]], [j["job_id"] for j in engine.dispatch([])])
                gate.set()
                await asyncio.gather(*(task for task, _ in engine.active.values()))
        asyncio.run(scenario())
        runs = {job_id: engine.store.job(job_id)["runs"][0]["scope"] for job_id in jobs}
        self.assertEqual("src/a/**", runs[jobs[0]][0]["pattern"])

    def test_overlapping_scope_waits_while_unrelated_work_proceeds(self):
        self.project.allowed_paths = ["src/a/**", "src/b/**"]
        engine = self.engine(worker_slots=2)
        for name, paths in (("a", ["src/a/**"]), ("a2", ["src/a/**"]), ("b", ["src/b/**"])):
            enqueue_scoped(engine, name, paths)
        first = engine.store.claim("test", 30, {"fixture": 2}, engine.scope_for)
        second = engine.store.claim("test", 30, {"fixture": 2}, engine.scope_for)
        self.assertEqual(["src/a/**"], first["task"]["payload"]["allowed_paths"])
        self.assertEqual(["src/b/**"], second["task"]["payload"]["allowed_paths"])
        self.assertIsNone(engine.store.claim("test", 30, {"fixture": 2}, engine.scope_for))

    def test_stopped_stale_run_does_not_lock_its_own_resumed_job_or_others(self):
        self.project.allowed_paths = ["src/a/**"]
        engine = self.engine(worker_slots=2)
        job_id = enqueue_scoped(engine, "a", ["src/a/**"])
        first = engine.store.claim("test", 30, {"fixture": 3}, engine.scope_for)
        # Engine restart without a reattachable supervisor: the Run stays open while the Job is BLOCKED.
        engine.store.change(job_id, "BLOCKED", {"summary": "restart"})
        with engine.store.transaction() as db:
            db.execute("UPDATE jobs SET status='QUEUED' WHERE job_id=?", (job_id,))
        again = engine.store.claim("test", 30, {"fixture": 3}, engine.scope_for)
        self.assertEqual(job_id, again["job_id"])
        runs = {r["run_id"]: r for r in engine.store.job(job_id)["runs"]}
        self.assertIsNotNone(runs[first["run_id"]]["ended_at"])  # The superseded Run is closed.

    def test_cross_provider_reviewer_is_read_only_and_recorded(self):
        self.project.reviewer = WorkerProfile(provider="claude", executable="claude")
        engine = self.engine()
        _, refs, _ = self.plan(engine)
        started = engine.handle("factory_start", {"plan_id": refs["plan_id"], "plan_version": 1, "idempotency_key": "s"})
        calls = []

        async def fake(profile, worktree, prompt, model, *args, **kwargs):
            calls.append((profile.provider, model.__name__, kwargs.get("planning", False), prompt))
            if model is worker.ImplementationResult:
                (worktree / "example.py").write_text("def add(a,b):\n    return a+b\n")
                return model(completed=True, summary="Fixed", known_limits=[]), {"exit_code": 0}
            return model(verdict="changes_requested", summary="Add a negative-number test",
                         findings=[{"path": "example.py", "severity": "minor", "message": "Edge case"}]), {"exit_code": 0}
        with patch("opsctl.worker.execute", new=fake):
            for _ in range(2):
                asyncio.run(engine.execute(engine.store.claim("test", 30, {"fixture": 2})))
        final = engine.store.job(started["job_id"])
        self.assertEqual("SUCCEEDED", final["status"])
        review = final["result"]["final_verification"]["review"]
        self.assertEqual(("changes_requested", "claude", "codex", 1),
                         (review["status"], review["provider"], review["implementer_provider"], review["findings"]))
        reviewer = [c for c in calls if c[1] == "ReviewResult"][0]
        self.assertEqual(("claude", True), (reviewer[0], reviewer[2]))
        self.assertIn("return a+b", reviewer[3])
        self.assertEqual("address_review_findings", final["result"]["next_action"])


if __name__ == "__main__":
    unittest.main()
