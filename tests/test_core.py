import asyncio
import json
import sqlite3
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
from opsctl.evidence import Artifacts, redact, scan_commits
from opsctl.ipc import EngineLock, IPCServer, call
from opsctl.models import PlanInput, PlanResult, StartInput
from opsctl.policy import delegated, validate_plan
from opsctl.state import Store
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
            return worker.ImplementationResult(completed=True, summary="Fixed", known_limits=[]), {"exit_code": 0}

        with patch("opsctl.worker.execute", new=coding):
            for _ in range(2):
                run = engine.store.claim("test", 30, {"fixture": 2})
                asyncio.run(engine.execute(run))
        final = engine.store.job(started["job_id"])
        self.assertEqual("SUCCEEDED", final["status"])
        self.assertEqual(2, len(final["runs"]))
        self.assertTrue(all(t["status"] == "SUCCEEDED" for t in final["tasks"]))
        self.assertIn("return a - b", (self.project.repository / "example.py").read_text())

    def test_expired_lease_cannot_publish_a_late_result(self):
        job = self.enqueue()
        run = self.store.claim("test", 0.01, {"fixture": 2})
        time.sleep(0.02)
        with self.assertRaises(FactoryError) as error:
            self.store.change(job["job_id"], "SUCCEEDED", generation=run["generation"])
        self.assertEqual("STALE_LEASE", error.exception.code)



if __name__ == "__main__":
    unittest.main()
