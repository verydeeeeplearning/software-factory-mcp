import asyncio
import json
import logging
import os
import platform
import shutil
import threading
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import ValidationError

from opsctl import __version__
from opsctl import config as configuration
from opsctl.errors import FactoryError
from opsctl.evidence import Artifacts, SECRET_PATTERNS
from opsctl.ipc import EngineLock, IPCServer
from opsctl.models import INPUTS, PlanResult, Settings, TERMINAL
from opsctl.policy import authorize, delegated, validate_plan
from opsctl.state import Store
from opsctl import workspace, worker

log = logging.getLogger(__name__)


class Engine:
    def __init__(self, config: Settings):
        self.config = config
        if os.name == "nt" and not config.development:
            raise FactoryError("PLATFORM_NOT_ACCEPTED", "Windows requires explicit development mode")
        self.store = Store(config.state_dir / "state.db")
        self.artifacts = Artifacts(config.state_dir, self.store)
        self.stop = threading.Event()
        self.owner = uuid4().hex
        self.projects = configuration.projects(config)
        for project in self.projects.values():
            self.store.register(project)

    def project(self, project_id: str):
        current = configuration.projects(self.config)
        project = current.get(project_id)
        if project is None:
            raise FactoryError("NOT_FOUND", "Project is not registered")
        authorize(project, self.config.principal)
        return project

    def public_job(self, job: dict) -> dict:
        return {
            "schema_version": "1", "project_id": job["project_id"], "job_id": job["job_id"],
            "status": job["status"], "state_version": job["version"],
            "summary": job["result"].get("summary", "Job accepted"),
            "next_action": job["result"].get("next_action", "poll_status"),
            "result": {k: v for k, v in job["result"].items() if k != "checkpoint_repository"},
            "evidence_refs": [a["artifact_id"] for a in self.store.artifacts(job["job_id"])],
        }

    def handle(self, method: str, arguments: dict) -> dict:
        try:
            if method == "operator_stop":
                if arguments:
                    raise FactoryError("INVALID_INPUT", "Stop takes no arguments")
                self.stop.set()
                for job in self.store.unfinished():
                    if job["status"] != "CANCEL_REQUESTED":
                        self.store.cancel(job["job_id"], job["version"], "Operator stop")
                return {"schema_version": "1", "status": "STOP_REQUESTED"}
            model = INPUTS.get(method)
            if model is None:
                raise FactoryError("INVALID_INPUT", "Unknown engine method")
            request = model.model_validate(arguments)
            return getattr(self, method)(request)
        except FactoryError as exc:
            return exc.result()
        except ValidationError:
            return FactoryError("INVALID_INPUT", "Tool arguments do not match the registered schema").result()

    def factory_doctor(self, request) -> dict:
        projects = [self.project(request.project_id)] if request.project_id else [
            p for p in self.projects.values() if self.config.principal in p.read_principals]
        return {
            "schema_version": "1", "status": "DEVELOPMENT" if self.config.development else "READY",
            "summary": "Engine is reachable", "package_version": __version__, "platform": platform.system(),
            "engine_owner": self.owner, "project_ids": [p.project_id for p in projects],
            "disk_free_bytes": shutil.disk_usage(self.config.state_dir).free,
            "quota_status": "unknown", "production_deployment_enabled": False,
            "platform_isolation_verified": False,
            "blockers": (["macOS isolation and deployment gates require final acceptance"] if self.config.development
                         else ["Platform acceptance record is required before production use"]),
            "next_action": "Review project registration and final platform acceptance",
        }

    def factory_plan(self, request) -> dict:
        project = self.project(request.project_id)
        if any(pattern.search(request.objective) for pattern in SECRET_PATTERNS):
            raise FactoryError("INVALID_INPUT", "Remove credential material from the objective")
        payload = {"objective": request.objective, "base_sha": workspace.head(project),
                   "config_digest": configuration.digest(project)}
        return self.public_job(self.store.enqueue(project.project_id, self.config.principal, "plan", request.request_id, payload))

    def checked_plan(self, plan_id: str, version: int):
        plan = self.store.plan(plan_id, version)
        project = self.project(plan["project_id"])
        validate_plan(project, plan)
        if workspace.head(project) != plan["base_sha"]:
            raise FactoryError("STALE_PLAN", "Base branch changed; create a new plan")
        return project, plan

    def factory_start(self, request) -> dict:
        project, plan = self.checked_plan(request.plan_id, request.plan_version)
        if not delegated(project, self.config.principal, plan):
            raise FactoryError("APPROVAL_REQUIRED", "A valid delegation or authenticated approval is required")
        payload = {"plan": plan["result"], "base_sha": plan["base_sha"],
                   "config_digest": plan["config_digest"], "payload_digest": plan["payload_digest"]}
        return self.public_job(self.store.enqueue(project.project_id, self.config.principal, "implement",
            request.idempotency_key, payload, plan_id=request.plan_id, plan_version=request.plan_version))

    def factory_status(self, request) -> dict:
        self.project(request.project_id)
        if request.job_id:
            job = self.store.job(request.job_id)
            if job["project_id"] != request.project_id:
                raise FactoryError("NOT_AUTHORIZED", "Job belongs to another project")
            result = self.public_job(job)
        else:
            result = {"schema_version": "1", "project_id": request.project_id, "status": "OK",
                      "jobs": [self.public_job(x) for x in self.store.jobs(request.project_id, request.limit)]}
        events = self.store.events(request.project_id, self.config.principal, request.cursor, request.limit)
        result["events"] = events
        result["next_cursor"] = events[-1]["event_id"] if events else request.cursor
        return result

    def factory_evidence(self, request) -> dict:
        job = self.store.job(request.job_id)
        self.project(job["project_id"])
        if request.artifact_id:
            return {"schema_version": "1", "status": "OK", **self.artifacts.read(
                request.job_id, request.artifact_id, request.cursor)}
        return {"schema_version": "1", "status": "OK", "job_id": request.job_id,
                "artifacts": [{k: a[k] for k in ("artifact_id", "kind", "checksum", "size", "created_at")}
                              for a in self.store.artifacts(request.job_id)]}

    def factory_cancel(self, request) -> dict:
        job = self.store.job(request.job_id)
        self.project(job["project_id"])
        return self.public_job(self.store.cancel(request.job_id, request.expected_version, request.reason))

    def factory_resume(self, request) -> dict:
        job = self.store.job(request.job_id)
        project = self.project(job["project_id"])
        if job["kind"] == "implement":
            _, plan = self.checked_plan(job["plan_id"], job["plan_version"])
            if not delegated(project, self.config.principal, plan):
                raise FactoryError("APPROVAL_REQUIRED", "Approval is no longer valid")
        elif workspace.head(project) != job["payload"]["base_sha"]:
            raise FactoryError("STALE_PLAN", "Base branch changed")
        return self.public_job(self.store.resume(job["job_id"], request.expected_version,
            request.idempotency_key, self.config.principal, project.worker.max_attempts))

    def cancelled(self, job_id: str) -> bool:
        return self.stop.is_set() or self.store.job(job_id)["status"] == "CANCEL_REQUESTED"

    async def execute(self, job: dict) -> None:
        run_id, generation = job["run_id"], job["generation"]
        try:
            project = self.project(job["project_id"])
            if not self.config.development:
                raise FactoryError("SANDBOX_UNAVAILABLE", "Operating sandbox acceptance is required")
            if configuration.digest(project) != job["payload"]["config_digest"]:
                raise FactoryError("STALE_PLAN", "Project configuration changed")
            worktree = await asyncio.to_thread(workspace.prepare, project, self.config.state_dir,
                run_id, job["result"].get("checkpoint_sha", job["payload"]["base_sha"]),
                Path(job["result"]["checkpoint_repository"]) if job["result"].get("checkpoint_repository") else None)
            cancelled = lambda: self.cancelled(job["job_id"])
            on_start = lambda identity: self.store.process(run_id, identity)
            if job["kind"] == "plan":
                prompt = (
                    "Plan the requested repository change. Read-only planning: do not change files. "
                    "Return the required structured plan. Use only the registered path patterns and command IDs. "
                    "The engine supplies a verified repository_context snapshot at base_sha. Prefer that snapshot "
                    "instead of shell-reading files. If it is incomplete and you need missing context, include questions. "
                    "For ambiguous requests include questions; do not claim approval. "
                    "Acceptance criteria must refer to registered test commands.\n" + json.dumps({
                        "objective": job["payload"]["objective"], "allowed_paths": project.allowed_paths,
                        "forbidden_paths": project.forbidden_paths,
                        "repository_context": await asyncio.to_thread(workspace.context_snapshot, worktree,
                            project.allowed_paths, project.forbidden_paths),
                        "test_commands": [c.model_dump() for c in project.test_commands]}, ensure_ascii=False)
                )
                result, logs = await worker.execute(project.worker, worktree, prompt, PlanResult, cancelled, on_start, planning=True)
                ref = self.artifacts.write(job["job_id"], "worker-log", logs, run_id)
                plan_ref = self.store.save_plan(job["job_id"], generation, result,
                    job["payload"]["base_sha"], job["payload"]["config_digest"])
                self.store.finish_run(run_id, {"exit_code": 0, "artifact_ref": ref})
                self.store.change(job["job_id"], "SUCCEEDED", {
                    "summary": "Plan generated", "plan_result": {**plan_ref, **result.model_dump(mode="json")},
                    "next_action": "resolve_questions" if result.questions else "review_plan_and_start"}, generation=generation)
            else:
                await self.implement(job, project, worktree, cancelled, on_start)
        except FactoryError as exc:
            self.store.finish_run(run_id, {"error_code": exc.code})
            current = self.store.job(job["job_id"])
            if current["status"] == "CANCEL_REQUESTED" or exc.code == "CANCELLED":
                if current["status"] == "CANCEL_REQUESTED":
                    self.store.change(job["job_id"], "CANCELLED", {"summary": "Run terminated"})
                return
            if current["status"] in TERMINAL:
                return
            status = ("QUOTA_PAUSED" if exc.code == "QUOTA_PAUSED" else
                      "QUARANTINED" if exc.code in {"SCOPE_VIOLATION", "SECRET_DETECTED", "EVIDENCE_MISMATCH"}
                      else "BLOCKED" if not exc.retryable else "FAILED")
            self.store.change(job["job_id"], status, {"summary": str(exc), "error_code": exc.code,
                "next_action": "operator_review"}, generation=generation)
        except Exception:
            log.exception("Engine execution failed for %s", job["job_id"])
            self.store.finish_run(run_id, {"error_code": "INTERNAL_ERROR"})
            current = self.store.job(job["job_id"])
            status = "CANCELLED" if current["status"] == "CANCEL_REQUESTED" else "FAILED"
            self.store.change(job["job_id"], status, {"summary": "Execution failed; inspect engine diagnostics"})

    async def implement(self, job, project, worktree, cancelled, on_start):
        task = job["task"]["payload"]
        prompt = ("Implement only this approved task. Do not push, create PRs, or alter policy. "
            "Use the engine's verified repository_context snapshot. Edit with the file patch tool; "
            "do not require shell reads when the complete snapshot is provided. Run registered tests when permitted; "
            "the controller independently reruns them. completed means the requested code edit is done; "
            "report any permission/test limitations in known_limits rather than claiming tests passed.\n") + json.dumps(
            {"task": task, "forbidden_paths": project.forbidden_paths,
             "repository_context": await asyncio.to_thread(workspace.context_snapshot, worktree,
                 task["allowed_paths"], project.forbidden_paths),
             "test_commands": [c.model_dump() for c in project.test_commands if c.id in task["test_command_ids"]]}, ensure_ascii=False)
        result, logs = await worker.execute(project.worker, worktree, prompt, worker.ImplementationResult, cancelled, on_start)
        self.artifacts.write(job["job_id"], "worker-log", logs, job["run_id"])
        if not result.completed:
            raise FactoryError("WORKER_BLOCKED", "Worker did not complete the requested task")
        self.store.change(job["job_id"], "VERIFYING", generation=job["generation"])
        result_sha = await asyncio.to_thread(workspace.commit_result, worktree, task["allowed_paths"], project.forbidden_paths)
        paths = await asyncio.to_thread(workspace.verify_commit, worktree, job["payload"]["base_sha"],
                                        result_sha, project.allowed_paths, project.forbidden_paths)
        from opsctl.evidence import scan_commits
        scan = await asyncio.to_thread(scan_commits, worktree, job["payload"]["base_sha"], result_sha)
        tests = []
        for command in project.test_commands:
            if command.id in task["test_command_ids"]:
                output = await worker.run_command(command.argv, worktree, command.timeout_seconds, cancelled)
                ref = self.artifacts.write(job["job_id"], "test-output", output, job["run_id"])
                if output["error_code"]:
                    raise FactoryError(output["error_code"], "Verification command did not finish")
                tests.append({"command_id": command.id, "exit_code": output["exit_code"], "artifact_ref": ref})
                if output["exit_code"]:
                    raise FactoryError("VERIFICATION_FAILED", "Registered verification command failed")
        evidence = {"schema_version": "1", "job_id": job["job_id"], "run_id": job["run_id"],
                    "base_sha": job["payload"]["base_sha"], "result_sha": result_sha,
                    "changed_paths": paths, "tests": tests, "secret_scan": scan,
                    "review": {"status": "not_run"}, "ci": {"status": "not_run"},
                    "known_limits": result.known_limits, "development": self.config.development}
        ref = self.artifacts.write(job["job_id"], "evidence", evidence, job["run_id"])
        last = self.store.task_done(job["task"]["task_id"], job["job_id"], job["generation"], evidence)
        self.store.finish_run(job["run_id"], {"exit_code": 0, "evidence_ref": ref})
        self.store.change(job["job_id"], "SUCCEEDED" if last else "QUEUED", {
            "summary": "Local implementation verified; remote publication is not yet enabled" if last else "Task verified",
            "checkpoint_sha": result_sha, "checkpoint_repository": str(worktree), "evidence_ref": ref,
            "ci": {"status": "not_run"}, "next_action": "review_evidence"}, generation=job["generation"])

    async def loop(self):
        # A process surviving an old engine is not automatically a resumable verified run.
        for job in self.store.unfinished():
            self.store.change(job["job_id"], "BLOCKED", {"summary": "Engine restarted; previous run requires reconciliation"})
        while not self.stop.is_set():
            limits = {p.project_id: p.worker.max_attempts for p in self.projects.values()}
            job = self.store.claim(self.owner, 30, limits)
            if job:
                execution = asyncio.create_task(self.execute(job))
                while not execution.done():
                    await asyncio.sleep(2)
                    try:
                        self.store.heartbeat(job["job_id"], job["generation"], 30)
                    except FactoryError:
                        pass
                await execution
            else:
                await asyncio.sleep(self.config.poll_seconds)

    def run(self):
        with EngineLock(self.config.state_dir / "engine.lock"):
            ipc = IPCServer(self.config, self.handle)
            ipc.start()
            try:
                asyncio.run(self.loop())
            finally:
                ipc.close()
