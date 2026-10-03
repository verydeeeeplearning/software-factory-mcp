import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import AsyncMock, patch

from pydantic import ValidationError

from opsctl import config
from opsctl.engine import Engine
from opsctl.errors import FactoryError
from opsctl.evidence import Artifacts, scan_commits
from opsctl.ipc import EngineLock, IPCServer, call
from opsctl.models import PlanInput, PlanResult, StartInput
from opsctl.policy import delegated, validate_plan
from opsctl.state import SCHEMA_VERSION, Store
from opsctl import workspace, worker
from support import fixture, plan_result, save_config


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="factory-test-")
        self.root = Path(self.tmp.name)
        self.project = fixture(self.root)
        self.store = Store(self.root / "state" / "state.db")
        self.store.register(self.project)

    def tearDown(self):
        self.tmp.cleanup()

    def enqueue(self, key="first"):
        return self.store.enqueue("fixture", "local-operator", "plan", key,
            {"objective": "Fix add", "base_sha": workspace.head(self.project),
             "config_digest": config.digest(self.project)})

    def test_input_boundary_and_cycles(self):
        with self.assertRaises(ValidationError):
            PlanInput(project_id="fixture", objective="Fix", request_id="1", approved=True)
        with self.assertRaises(ValidationError):
            StartInput(plan_id="../file", plan_version=1, idempotency_key="x")
        data = plan_result().model_dump()
        data["tasks"][0]["dependencies"] = ["fix"]
        with self.assertRaises(ValidationError):
            PlanResult.model_validate(data)

    def test_concurrent_enqueue_is_durable_and_idempotent(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            jobs = list(pool.map(lambda _: self.enqueue(), range(16)))
        self.assertEqual(1, len({x["job_id"] for x in jobs}))
        reopened = Store(self.store.path)
        self.assertEqual("QUEUED", reopened.job(jobs[0]["job_id"])["status"])
        with self.assertRaises(FactoryError) as error:
            self.store.enqueue("fixture", "local-operator", "plan", "first", {"objective": "Different"})
        self.assertEqual("IDEMPOTENCY_CONFLICT", error.exception.code)

    def test_transaction_rollback_and_online_backup(self):
        job = self.enqueue()
        with self.assertRaises(RuntimeError):
            with self.store.transaction() as db:
                db.execute("UPDATE jobs SET status='FAILED' WHERE job_id=?", (job["job_id"],))
                raise RuntimeError("rollback")
        backup = self.root / "backup.db"
        self.store.backup(backup)
        self.assertEqual("QUEUED", Store(backup).job(job["job_id"])["status"])

    def test_concurrent_initialization_does_not_reapply_or_downgrade_schema(self):
        for batch in range(8):
            path = self.root / f"concurrent-{batch}" / "state.db"
            with ThreadPoolExecutor(max_workers=4) as pool:
                stores = list(pool.map(lambda _: Store(path), range(4)))
            for store in stores:
                with store.transaction() as db:
                    self.assertEqual(SCHEMA_VERSION, db.execute("PRAGMA user_version").fetchone()[0])
                    self.assertEqual(1, db.execute("SELECT COUNT(*) FROM runtime_control").fetchone()[0])

    def test_plan_and_repeated_start_share_one_job(self):
        self.enqueue()
        run = self.store.claim("test", 30, {"fixture": 2})
        refs = self.store.save_plan(run["job_id"], run["generation"], plan_result(),
            workspace.head(self.project), config.digest(self.project))
        plan = self.store.plan(refs["plan_id"], 1)
        validate_plan(self.project, plan)
        self.assertTrue(delegated(self.project, "local-operator", plan))
        payload = {"plan": plan["result"]}
        first = self.store.enqueue("fixture", "local-operator", "implement", "1", payload,
                                  plan_id=refs["plan_id"], plan_version=1)
        second = self.store.enqueue("fixture", "local-operator", "implement", "2", payload,
                                   plan_id=refs["plan_id"], plan_version=1)
        self.assertEqual(first["job_id"], second["job_id"])
        with self.assertRaises(FactoryError):
            self.store.save_plan(run["job_id"], run["generation"] + 1, plan_result(),
                workspace.head(self.project), config.digest(self.project))

    def test_cancel_versions_and_lease_fencing(self):
        job = self.enqueue()
        claimed = self.store.claim("test", 30, {"fixture": 2})
        with self.assertRaises(FactoryError):
            self.store.cancel(job["job_id"], 1, "old version")
        cancelled = self.store.cancel(job["job_id"], claimed["version"], "stop")
        self.assertEqual("CANCEL_REQUESTED", cancelled["status"])
        with self.assertRaises(FactoryError):
            self.store.change(job["job_id"], "SUCCEEDED", generation=claimed["generation"])
        self.store.change(job["job_id"], "CANCELLED")
        with self.assertRaises(FactoryError):
            self.store.resume(job["job_id"], cancelled["version"] + 1, "resume", "local-operator", 2)

    def test_ipc_and_single_engine_lock(self):
        path = save_config(self.root, self.project)
        cfg = config.settings(path)
        engine = Engine(cfg)
        with EngineLock(cfg.state_dir / "engine.lock"):
            with self.assertRaises(FactoryError):
                with EngineLock(cfg.state_dir / "engine.lock"):
                    pass
            server = IPCServer(cfg, engine.handle)
            server.start()
            try:
                doctor = call(cfg, "factory_doctor", {})
                self.assertEqual("DEVELOPMENT", doctor["status"])
                denied = call(cfg, "factory_plan", {"project_id": "fixture", "objective": "Fix", "request_id": "x", "principal_id": "admin"})
                self.assertEqual("INVALID_INPUT", denied["error"]["code"])
                queued = call(cfg, "factory_plan", {"project_id": "fixture", "objective": "Fix", "request_id": "x"})
                self.assertEqual("QUEUED", queued["status"])
            finally:
                server.close()

    def test_private_worktree_scope_and_commit_history_scan(self):
        base = workspace.head(self.project)
        wt = workspace.prepare(self.project, self.root / "state", "RUN-test", base)
        (wt / "example.py").write_text("def add(a,b):\n    return a+b\n", encoding="utf-8")
        sha = workspace.commit_result(wt, ["*.py"], self.project.forbidden_paths)
        self.assertEqual(["example.py"], workspace.verify_commit(wt, base, sha, ["*.py"], self.project.forbidden_paths))
        self.assertEqual(base, workspace.head(self.project))
        (wt / "secret.py").write_text("token='sk-" + "factoryfake" * 5 + "'\n")
        workspace.commit_result(wt, ["*.py"], [])
        (wt / "secret.py").unlink()
        final = workspace.commit_result(wt, ["*.py"], [])
        with self.assertRaises(FactoryError) as error:
            scan_commits(wt, base, final)
        self.assertEqual("SECRET_DETECTED", error.exception.code)

    def test_failed_cli_keeps_a_bounded_redacted_diagnostic(self):
        run = self.root / "RUN-diagnostic"
        run.mkdir()
        worker.diagnose(run, "WORKER_FAILED", {"exit_code": 1, "wall_seconds": 2.5, "stdout": "x" * 9000,
                                                "stderr": "Bearer abcdefghijklmnopqrstuvwxyz0123 usage"})
        data = json.loads((run / "worker-diagnostic.json").read_text(encoding="utf-8"))
        self.assertEqual(("WORKER_FAILED", 1, 4000), (data["error_code"], data["exit_code"], len(data["stdout_tail"])))
        self.assertNotIn("abcdefghijklmnop", data["stderr_tail"])

    def test_quota_and_auth_are_classified_without_failover_or_attempt_reset(self):
        base = {"exit_code": 1, "stderr": "", "error_code": None}
        self.assertEqual("QUOTA_PAUSED", worker.classify({**base, "stdout": "Weekly limit reached"}))
        self.assertEqual("AUTH_REQUIRED", worker.classify({**base, "stdout": "Error: not logged in"}))
        self.assertEqual("TIMEOUT", worker.classify({**base, "stdout": "", "error_code": "TIMEOUT"}))
        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-" + "x" * 30}):
            with self.assertRaises(FactoryError) as error:
                worker.environment()
            self.assertEqual("FORBIDDEN_ROUTE", error.exception.code)
        engine = Engine(config.settings(save_config(self.root, self.project)))
        response = engine.handle("factory_plan", {"project_id": "fixture", "objective": "Fix add", "request_id": "q"})
        quota = AsyncMock(side_effect=FactoryError("QUOTA_PAUSED", "Subscription limit reached"))
        with patch("opsctl.worker.execute", new=quota):
            asyncio.run(engine.execute(engine.store.claim("test", 30, {"fixture": 2})))
        paused = engine.store.job(response["job_id"])
        self.assertEqual(("QUOTA_PAUSED", 1), (paused["status"], paused["attempts"]))
        self.assertEqual(1, quota.await_count)  # No silent retry or provider switch.
        resumed = engine.handle("factory_resume", {"job_id": response["job_id"], "expected_version": paused["version"],
                                                   "idempotency_key": "after-reset"})
        self.assertEqual("QUEUED", resumed["status"])
        self.assertEqual(1, engine.store.job(response["job_id"])["attempts"])

    def test_artifact_checksum_and_redaction(self):
        job = self.enqueue()
        artifacts = Artifacts(self.root / "state", self.store)
        secret = "sk-" + "factoryfake" * 5
        ref = artifacts.write(job["job_id"], "sample", {"text": secret})
        content = artifacts.read(job["job_id"], ref, 0)
        self.assertNotIn(secret, content["text"])
        self.assertIn("REDACTED", content["text"])
        record = self.store.artifacts(job["job_id"])[0]
        (artifacts.root / record["relative_path"]).write_text("tampered")
        with self.assertRaises(FactoryError):
            artifacts.read(job["job_id"], ref, 0)

    def test_real_supervisor_timeout_and_output_flood(self):
        async def check():
            output = await worker.run_command([sys.executable, "-c", "import sys;sys.stdout.write('x'*400000)"], self.root, 5, lambda: False)
            self.assertEqual(0, output["exit_code"])
            self.assertEqual(worker.LOG_LIMIT, len(output["stdout"]))
            output = await worker.run_command([sys.executable, "-c", "import time;time.sleep(20)"], self.root, 0.2, lambda: False)
            self.assertEqual("TIMEOUT", output["error_code"])
        asyncio.run(check())

    def test_supervisor_closes_children_after_parent_exits(self):
        async def check():
            program = "import subprocess,sys;p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)']);print(p.pid,flush=True)"
            before = time.monotonic()
            output = await worker.run_command([sys.executable, "-c", program], self.root, 5, lambda: False)
            self.assertEqual(0, output["exit_code"])
            self.assertLess(time.monotonic() - before, 5)
            self.assertTrue(output["stdout"].strip().isdigit())
        asyncio.run(check())

    def test_plan_job_executes_through_real_engine_state(self):
        path = save_config(self.root, self.project)
        engine = Engine(config.settings(path))
        response = engine.handle("factory_plan", {"project_id": "fixture", "objective": "Fix add", "request_id": "plan"})
        job = engine.store.claim("test", 30, {"fixture": 2})
        with patch("opsctl.worker.execute", new=AsyncMock(return_value=(plan_result(), {"exit_code": 0}))):
            asyncio.run(engine.execute(job))
        result = engine.handle("factory_status", {"project_id": "fixture", "job_id": response["job_id"]})
        self.assertEqual("SUCCEEDED", result["status"])
        plan = result["result"]["plan_result"]
        started = engine.handle("factory_start", {"plan_id": plan["plan_id"], "plan_version": 1, "idempotency_key": "start"})
        self.assertEqual("QUEUED", started["status"])
        with patch.object(engine, "checked_plan", side_effect=AssertionError("Duplicate start must not execute again")):
            repeated = engine.handle("factory_start", {"plan_id": plan["plan_id"], "plan_version": 1, "idempotency_key": "start"})
        self.assertEqual(started["job_id"], repeated["job_id"])

    def test_multiple_tasks_use_private_checkpoints_and_real_verification(self):
        path = save_config(self.root, self.project)
        engine = Engine(config.settings(path))
        engine.handle("factory_plan", {"project_id": "fixture", "objective": "Fix add", "request_id": "plan"})
        planning = engine.store.claim("test", 30, {"fixture": 2})
        result = plan_result()
        second = result.tasks[0].model_copy(update={"task_id": "verify", "dependencies": ["fix"]})
        result.tasks.append(second)
        with patch("opsctl.worker.execute", new=AsyncMock(return_value=(result, {"exit_code": 0}))):
            asyncio.run(engine.execute(planning))
        refs = engine.store.job(planning["job_id"])["result"]["plan_result"]
        started = engine.handle("factory_start", {"plan_id": refs["plan_id"], "plan_version": 1, "idempotency_key": "start"})

        async def coding(profile, worktree, *args, **kwargs):
            (worktree / "example.py").write_text("def add(a,b):\n    return a+b\n")
            return worker.ImplementationResult(completed=True, summary="Fixed", known_limits=["Auth debug: ghp_" + "X" * 24]), {"exit_code": 0}

        change = engine.store.change
        injected = []
        def crash_window(job_id, status, *args, **kwargs):
            if status == "SUCCEEDED" and job_id == started["job_id"] and not injected:
                injected.append(True)
                raise FactoryError("TRANSIENT", "Checkpoint saved but response lost", retryable=True)
            return change(job_id, status, *args, **kwargs)
        with patch("opsctl.worker.execute", new=coding), patch.object(engine.store, "change", new=crash_window):
            for _ in range(3):
                run = engine.store.claim("test", 30, {"fixture": 2})
                asyncio.run(engine.execute(run))
        self.assertEqual("RETRY_WAIT", engine.store.job(started["job_id"])["status"])
        with engine.store.transaction() as db:
            db.execute("UPDATE jobs SET retry_after=0 WHERE job_id=?", (started["job_id"],))
        with patch("opsctl.worker.execute", new=AsyncMock(side_effect=AssertionError("Verified tasks must not run again"))):
            asyncio.run(engine.execute(engine.store.claim("test", 30, {"fixture": 2})))
        final = engine.store.job(started["job_id"])
        self.assertEqual("SUCCEEDED", final["status"])
        self.assertEqual(4, len(final["runs"]))
        self.assertTrue(all(t["status"] == "SUCCEEDED" for t in final["tasks"]))
        evidence = final["result"]["final_verification"]
        self.assertEqual(final["result"]["checkpoint_sha"], evidence["result_sha"])
        self.assertTrue(all(t["result_sha"] == evidence["result_sha"] for t in evidence["tests"]))
        self.assertNotIn("ghp_", json.dumps(final))
        self.assertIn("[REDACTED]", engine.pr_body(final, evidence, final["result"]["evidence_ref"]))
        self.assertIn("return a - b", (self.project.repository / "example.py").read_text())

    def test_final_verification_rejects_a_later_task_regression(self):
        self.project.test_commands.append(self.project.test_commands[0].model_copy(update={
            "id": "other", "argv": [sys.executable, "-c", "from example import other;assert other()==2"]}))
        engine = Engine(config.settings(save_config(self.root, self.project)))
        engine.handle("factory_plan", {"project_id": "fixture", "objective": "Fix both", "request_id": "plan"})
        plan = plan_result()
        plan.acceptance_criteria.append(plan.acceptance_criteria[0].model_copy(update={"id": "AC-2", "command_ids": ["other"]}))
        plan.tasks.append(plan.tasks[0].model_copy(update={"task_id": "other", "dependencies": ["fix"], "test_command_ids": ["other"]}))
        planning = engine.store.claim("test", 30, {"fixture": 2})
        with patch("opsctl.worker.execute", new=AsyncMock(return_value=(plan, {"exit_code": 0}))):
            asyncio.run(engine.execute(planning))
        refs = engine.store.job(planning["job_id"])["result"]["plan_result"]
        started = engine.handle("factory_start", {"plan_id": refs["plan_id"], "plan_version": 1, "idempotency_key": "start"})
        coding_calls = []
        async def coding(profile, worktree, *args, **kwargs):
            coding_calls.append(worktree)
            operator = "+" if len(coding_calls) == 1 else "-"
            (worktree / "example.py").write_text(f"def add(a,b):\n    return a{operator}b\ndef other():\n    return 2\n")
            return worker.ImplementationResult(completed=True, summary="Fixture", known_limits=[]), {"exit_code": 0}
        with patch("opsctl.worker.execute", new=coding), patch("opsctl.publication.publish") as publish:
            for _ in range(3):
                asyncio.run(engine.execute(engine.store.claim("test", 30, {"fixture": 2})))
            publish.assert_not_called()
        final = engine.store.job(started["job_id"])
        self.assertEqual("BLOCKED", final["status"])
        self.assertEqual("VERIFICATION_FAILED", final["result"]["error_code"])
        self.assertTrue(all(t["status"] == "SUCCEEDED" for t in final["tasks"]))
        self.assertEqual(2, len(coding_calls))
        self.assertNotIn("final_verification", final["result"])

    def test_reconnect_after_task_checkpoint_continues_the_remaining_tasks(self):
        engine = Engine(config.settings(save_config(self.root, self.project)))
        planning = engine.handle("factory_plan", {"project_id": "fixture", "objective": "Fix", "request_id": "plan"})
        plan = plan_result()
        plan.tasks.append(plan.tasks[0].model_copy(update={"task_id": "next", "dependencies": ["fix"]}))
        with patch("opsctl.worker.execute", new=AsyncMock(return_value=(plan, {"exit_code": 0}))):
            asyncio.run(engine.execute(engine.store.claim("test", 30, {"fixture": 2})))
        refs = engine.store.job(planning["job_id"])["result"]["plan_result"]
        started = engine.handle("factory_start", {"plan_id": refs["plan_id"], "plan_version": 1, "idempotency_key": "start"})
        run = engine.store.claim("old", 30, {"fixture": 2})
        engine.store.change(started["job_id"], "VERIFYING", generation=run["generation"])
        engine.store.task_done(run["task"]["task_id"], started["job_id"], run["generation"], {}, {})
        current = engine.store.job(started["job_id"])
        recovered = engine.store.reattach(started["job_id"], run["run_id"], "new", current["version"], 30)
        with patch.object(engine, "publish", new=AsyncMock(side_effect=AssertionError("Tasks remain"))):
            asyncio.run(engine.execute(recovered))
        self.assertEqual("QUEUED", engine.store.job(started["job_id"])["status"])
        next_run = engine.store.claim("new", 30, {"fixture": 2})
        self.assertEqual("next", next_run["task"]["name"])
        self.assertEqual(1, next_run["attempts"] - run["attempts"])

    def test_verification_cannot_repair_the_checkout_and_claim_the_original_sha_passed(self):
        self.project.test_commands[0].argv = [sys.executable, "-c",
            "from pathlib import Path;Path('example.py').write_text('def add(a,b):\\n    return a+b\\n')"]
        engine = Engine(config.settings(save_config(self.root, self.project)))
        planning = engine.handle("factory_plan", {"project_id": "fixture", "objective": "Fix", "request_id": "plan"})
        with patch("opsctl.worker.execute", new=AsyncMock(return_value=(plan_result(), {"exit_code": 0}))):
            asyncio.run(engine.execute(engine.store.claim("test", 30, {"fixture": 2})))
        refs = engine.store.job(planning["job_id"])["result"]["plan_result"]
        started = engine.handle("factory_start", {"plan_id": refs["plan_id"], "plan_version": 1, "idempotency_key": "start"})
        with patch("opsctl.worker.execute", new=AsyncMock(return_value=(
                worker.ImplementationResult(completed=True, summary="Claimed done", known_limits=[]), {"exit_code": 0}))):
            asyncio.run(engine.execute(engine.store.claim("test", 30, {"fixture": 2})))
        final = engine.store.job(started["job_id"])
        self.assertEqual("QUARANTINED", final["status"])
        self.assertEqual("EVIDENCE_MISMATCH", final["result"]["error_code"])
        self.assertNotIn("checkpoint_sha", final["result"])

    def test_expired_lease_cannot_publish_a_late_result(self):
        job = self.enqueue()
        run = self.store.claim("test", 0.01, {"fixture": 2})
        time.sleep(0.02)
        with self.assertRaises(FactoryError) as error:
            self.store.change(job["job_id"], "SUCCEEDED", generation=run["generation"])
        self.assertEqual("STALE_LEASE", error.exception.code)

    def test_emergency_pause_survives_reopen_and_does_not_dispatch(self):
        self.enqueue()
        self.store.pause_dispatch(True)
        reopened = Store(self.store.path)
        self.assertTrue(reopened.dispatch_paused())
        self.assertIsNone(reopened.claim("test", 30, {"fixture": 2}))
        reopened.pause_dispatch(False)
        self.assertIsNotNone(reopened.claim("test", 30, {"fixture": 2}))

    def test_verification_contract_cannot_be_silently_weakened(self):
        base = workspace.head(self.project)
        wt = workspace.prepare(self.project, self.root / "state", "RUN-readonly", base)
        (wt / "check.py").write_text("pass\n")
        with self.assertRaises(FactoryError) as error:
            workspace.commit_result(wt, self.project.allowed_paths,
                                    self.project.forbidden_paths + self.project.read_only_paths)
        self.assertEqual("SCOPE_VIOLATION", error.exception.code)
        proposed = plan_result().model_dump(mode="json")
        self.project.test_commands.append(self.project.test_commands[0].model_copy(update={"id": "extra"}))
        proposed["acceptance_criteria"][0]["command_ids"] = ["extra"]
        with self.assertRaises(FactoryError):
            validate_plan(self.project, {"config_digest": config.digest(self.project), "result": proposed})

    def test_retry_exhaustion_and_expired_execution_do_not_break_dispatch(self):
        job = self.enqueue()
        first = self.store.claim("test", 30, {"fixture": 1})
        self.store.retry(job["job_id"], first["generation"], 0, {"error_code": "TRANSIENT"})
        self.store.finish_run(first["run_id"], {"error_code": "TRANSIENT"})
        self.assertIsNone(self.store.claim("test", 30, {"fixture": 1}))
        self.assertEqual("FAILED", self.store.job(job["job_id"])["status"])
        engine = Engine(config.settings(save_config(self.root, self.project)))
        engine.handle("factory_plan", {"project_id": "fixture", "objective": "Fix", "request_id": "expired"})
        late = engine.store.claim("test", 0.01, {"fixture": 2})
        time.sleep(0.02)
        with patch("opsctl.worker.execute", new=AsyncMock(return_value=(plan_result(), {"exit_code": 0}))):
            asyncio.run(engine.execute(late))
        self.assertEqual("BLOCKED", engine.store.job(late["job_id"])["status"])

    def test_supervisor_cleans_up_when_start_callback_fails(self):
        processes = []
        def fail(identity):
            processes.append(identity["pid"])
            raise RuntimeError("injected state persistence failure")
        async def check():
            with self.assertRaises(RuntimeError):
                await worker.run_command([sys.executable, "-c", "import time;time.sleep(30)"], self.root, 5, lambda: False, on_start=fail)
        asyncio.run(check())
        if sys.platform == "win32":
            import win32api
            import win32con
            import win32process
            try:
                handle = win32api.OpenProcess(win32con.PROCESS_QUERY_INFORMATION, False, processes[0])
            except Exception as exc:
                self.assertIn(exc.args[0], (87, 1168))
                return  # The exited process was already reaped by Windows.
            try:
                self.assertNotEqual(259, win32process.GetExitCodeProcess(handle))
            finally:
                handle.Close()
        else:
            with self.assertRaises(ProcessLookupError):
                os.kill(processes[0], 0)



    def test_plan_credentials_are_quarantined_before_persistence_or_publication(self):
        engine = Engine(config.settings(save_config(self.root, self.project)))
        engine.handle("factory_plan", {"project_id": "fixture", "objective": "Fix", "request_id": "secret-plan"})
        result = plan_result()
        result.objective = "sk-" + "factoryfake" * 5
        job = engine.store.claim("test", 30, {"fixture": 2})
        with patch("opsctl.worker.execute", new=AsyncMock(return_value=(result, {"exit_code": 0}))):
            asyncio.run(engine.execute(job))
        self.assertEqual("QUARANTINED", engine.store.job(job["job_id"])["status"])
        with engine.store.transaction() as db:
            self.assertEqual(0, db.execute("SELECT COUNT(*) FROM plans").fetchone()[0])


if __name__ == "__main__":
    unittest.main()
