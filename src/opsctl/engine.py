import asyncio
import json
import logging
import os
import platform
import shutil
import signal
import threading
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import ValidationError

from opsctl import __version__
from opsctl import config as configuration
from opsctl.errors import FactoryError
from opsctl.evidence import Artifacts, SECRET_PATTERNS, redact
from opsctl.ipc import EngineLock, IPCServer
from opsctl.models import INPUTS, PlanResult, Settings, TERMINAL
from opsctl.github import GitHub
from opsctl.policy import authorize, delegated, validate_plan
from opsctl.state import Store
from opsctl import publication, recovery, supervisor, workspace, worker

log = logging.getLogger(__name__)


class Engine:
    def __init__(self, config: Settings):
        self.config = config
        if os.name == "nt" and not config.development:
            raise FactoryError("PLATFORM_NOT_ACCEPTED", "Windows requires explicit development mode")
        config.state_dir.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            config.state_dir.chmod(0o700)
        self.store = Store(config.state_dir / "state.db")
        self.artifacts = Artifacts(config.state_dir, self.store)
        self.stop = threading.Event()
        self.owner = uuid4().hex
        self.last_approval_poll = 0.0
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
        result = {
            "schema_version": "1", "project_id": job["project_id"], "job_id": job["job_id"],
            "status": job["status"], "state_version": job["version"],
            "summary": job["result"].get("summary", "Job accepted"),
            "next_action": job["result"].get("next_action", "poll_status"),
            "result": {k: v for k, v in job["result"].items() if k != "checkpoint_repository"},
            "evidence_refs": [a["artifact_id"] for a in self.store.artifacts(job["job_id"])],
        }
        published = self.store.publication(job["job_id"])
        if published:
            result["publication"] = published
        plan = job["result"].get("plan_result")
        if plan:
            shared = self.store.plan_issue(plan["plan_id"], plan["plan_version"])
            if shared:
                result["plan_issue"] = shared
        result["external_operations"] = [{"operation_id": op["operation_id"], "kind": op["method"].split(":")[1],
            "status": op["status"], **op["result"]} for op in self.store.external_operations(job["job_id"])]
        return result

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
            if method in {"operator_pause", "operator_unpause"}:
                if arguments:
                    raise FactoryError("INVALID_INPUT", "Dispatch control takes no arguments")
                self.store.pause_dispatch(method == "operator_pause")
                if method == "operator_pause":
                    for job in self.store.unfinished():
                        if job["status"] != "CANCEL_REQUESTED":
                            self.store.cancel(job["job_id"], job["version"], "Emergency dispatch pause")
                return {"schema_version": "1", "status": "PAUSED" if self.store.dispatch_paused() else "UNPAUSED"}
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
            "schema_version": "1", "status": "DEVELOPMENT" if self.config.development else "BLOCKED",
            "summary": "Engine is reachable", "package_version": __version__, "platform": platform.system(),
            "engine_owner": self.owner, "project_ids": [p.project_id for p in projects],
            "engine_pid": os.getpid(),
            "disk_free_bytes": shutil.disk_usage(self.config.state_dir).free,
            "quota_status": "unknown", "production_deployment_enabled": False,
            "dispatch_paused": self.store.dispatch_paused(),
            "platform_isolation_verified": False,
            "backup": self.backup_health(), "restoration": self.store.runtime("restoration"),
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
        plan = self.store.plan(request.plan_id, request.plan_version)
        project = self.project(plan["project_id"])
        if not self.store.has_implementation(request.plan_id, request.plan_version):
            project, plan = self.checked_plan(request.plan_id, request.plan_version)
            self.check_approval(project, plan, cached=True)
        payload = {"plan": plan["result"], "base_sha": plan["base_sha"],
                   "config_digest": plan["config_digest"], "payload_digest": plan["payload_digest"]}
        return self.public_job(self.store.enqueue(project.project_id, self.config.principal, "implement",
            request.idempotency_key, payload, plan_id=request.plan_id, plan_version=request.plan_version))

    def check_approval(self, project, plan, *, cached=False):
        if delegated(project, self.config.principal, plan):
            return
        shared = self.store.plan_issue(plan["plan_id"], plan["version"])
        if not project.github or not shared:
            raise FactoryError("APPROVAL_REQUIRED", "A valid delegation or authenticated approval is required")
        if cached:
            if not self.store.plan_approved(plan):
                raise FactoryError("APPROVAL_REQUIRED", "Authenticated plan approval has not been observed; check the plan Issue")
            return
        client = GitHub(project.github)
        try:
            approvals = client.plan_approvals(shared["issue_number"], plan["plan_id"], plan["payload_digest"],
                set(project.github.plan_approver_ids), project.github.approval_ttl_seconds, int(plan["created_at"]),
                self.plan_body(plan))
            self.store.record_approvals(plan, approvals)
        finally:
            client.close()
        if not approvals:
            raise FactoryError("APPROVAL_REQUIRED", "No current authenticated plan approval was found")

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
        for run in job["runs"]:
            if run["ended_at"] is None and not self.run_stopped(run):
                raise FactoryError("RUN_ACTIVE", "Previous execution has not been confirmed stopped")
        if job["kind"] == "implement":
            _, plan = self.checked_plan(job["plan_id"], job["plan_version"])
            self.check_approval(project, plan, cached=True)
        elif workspace.head(project) != job["payload"]["base_sha"]:
            raise FactoryError("STALE_PLAN", "Base branch changed")
        return self.public_job(self.store.resume(job["job_id"], request.expected_version,
            request.idempotency_key, self.config.principal, project.worker.max_attempts))

    def cancelled(self, job_id: str) -> bool:
        return (self.stop.is_set() or self.store.dispatch_paused()
                or self.store.job(job_id)["status"] == "CANCEL_REQUESTED")

    async def execute(self, job: dict) -> None:
        run_id, generation = job["run_id"], job["generation"]
        try:
            project = self.project(job["project_id"])
            if not self.config.development:
                raise FactoryError("SANDBOX_UNAVAILABLE", "Operating sandbox acceptance is required")
            if configuration.digest(project) != job["payload"]["config_digest"]:
                raise FactoryError("STALE_PLAN", "Project configuration changed")
            if job["kind"] == "implement":
                _, plan = await asyncio.to_thread(self.checked_plan, job["plan_id"], job["plan_version"])
                if not job.get("reconnected"):
                    await asyncio.to_thread(self.check_approval, project, plan)
                if job.get("task_checkpointed"):
                    self.store.change(job["job_id"], "QUEUED", {"summary": "Recovered verified task checkpoint"}, generation=generation)
                    self.store.finish_run(run_id, {"exit_code": 0})
                    return
                if job["task"] is None:
                    await self.publish(job, project)
                    return
            if job.get("reconnected"):
                worktree = self.config.state_dir / "workspaces" / run_id / "task"
                if not worktree.is_dir() or worktree.is_symlink():
                    raise FactoryError("SUPERVISOR_UNCERTAIN", "Run workspace is unavailable")
            else:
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
                if job["result"].get("plan_result"):
                    saved = job["result"]["plan_result"]
                    result = PlanResult.model_validate(self.store.plan(saved["plan_id"], saved["plan_version"])["result"])
                    plan_ref = {k: saved[k] for k in ("plan_id", "plan_version", "payload_digest")}
                else:
                    result, logs = await worker.execute(project.worker, worktree, prompt, PlanResult, cancelled, on_start,
                                                       planning=True, recover=job.get("reconnected", False))
                    self.artifacts.write(job["job_id"], "worker-log", logs, run_id)
                    if any(pattern.search(result.model_dump_json()) for pattern in SECRET_PATTERNS):
                        raise FactoryError("SECRET_DETECTED", "Plan output contains credential material")
                    plan_ref = self.store.save_plan(job["job_id"], generation, result,
                        job["payload"]["base_sha"], job["payload"]["config_digest"])
                if project.github:
                    await asyncio.to_thread(self.share_plan, project, job, plan_ref, result)
                self.store.change(job["job_id"], "SUCCEEDED", {
                    "summary": "Plan generated", "plan_result": {**plan_ref, **result.model_dump(mode="json")},
                    "next_action": "resolve_questions" if result.questions else "review_plan_and_start"}, generation=generation)
                self.store.finish_run(run_id, {"exit_code": 0})
            else:
                await self.implement(job, project, worktree, cancelled, on_start)
        except FactoryError as exc:
            current = self.store.job(job["job_id"])
            cleaned = await supervisor.cancel(self.config.state_dir / "workspaces" / run_id)
            if not cleaned:
                if current["generation"] == generation and current["status"] in {"RUNNING", "VERIFYING", "CANCEL_REQUESTED"}:
                    self.store.change(job["job_id"], "BLOCKED", {"summary": "Execution cleanup is unconfirmed",
                        "error_code": "SUPERVISOR_UNCERTAIN", "next_action": "operator_review"}, expected_version=current["version"])
                return  # Retain an open Run: resume and dispatch cannot assume it is stopped.
            if current["status"] == "CANCEL_REQUESTED" or exc.code == "CANCELLED":
                if current["status"] in {"RUNNING", "VERIFYING"}:
                    current = self.store.cancel(job["job_id"], current["version"], "Execution cancelled")
                if current["status"] == "CANCEL_REQUESTED":
                    self.store.change(job["job_id"], "CANCELLED", {"summary": "Run terminated"})
                self.store.finish_run(run_id, {"error_code": exc.code})
                return
            if current["status"] in TERMINAL:
                self.store.finish_run(run_id, {"error_code": exc.code})
                return
            if exc.code == "STALE_LEASE":
                if current["generation"] == generation and current["status"] in {"RUNNING", "VERIFYING"}:
                    try:
                        self.store.change(job["job_id"], "BLOCKED", {
                            "summary": "Lease expired; reconcile the previous run before resuming",
                            "error_code": exc.code, "next_action": "operator_review"}, expected_version=current["version"])
                    except FactoryError:
                        pass  # A newer state owns the decision.
                self.store.finish_run(run_id, {"error_code": exc.code})
                return
            if exc.retryable:
                self.store.retry(job["job_id"], generation, min(60, 2 ** job["attempts"]), {
                    "summary": str(exc), "error_code": exc.code, "next_action": "wait_for_retry"})
                self.store.finish_run(run_id, {"error_code": exc.code})
                return
            status = ("QUOTA_PAUSED" if exc.code == "QUOTA_PAUSED" else
                      "QUARANTINED" if exc.code in {"SCOPE_VIOLATION", "SECRET_DETECTED", "EVIDENCE_MISMATCH"}
                      else "BLOCKED" if not exc.retryable else "FAILED")
            self.store.change(job["job_id"], status, {"summary": str(exc), "error_code": exc.code,
                "next_action": "operator_review"}, generation=generation)
            self.store.finish_run(run_id, {"error_code": exc.code})
        except Exception:
            log.exception("Engine execution failed for %s", job["job_id"])
            cleaned = await supervisor.cancel(self.config.state_dir / "workspaces" / run_id)
            if cleaned:
                self.store.finish_run(run_id, {"error_code": "INTERNAL_ERROR"})
            current = self.store.job(job["job_id"])
            status = "BLOCKED" if not cleaned else "CANCELLED" if current["status"] == "CANCEL_REQUESTED" else "FAILED"
            self.store.change(job["job_id"], status, {"summary": "Execution failed; inspect engine diagnostics"})

    def share_plan(self, project, job, reference, result):
        if self.store.plan_issue(reference["plan_id"], reference["plan_version"]):
            return
        self.store.fence(job["job_id"], job["generation"])
        client = GitHub(project.github)
        try:
            body = self.plan_body(self.store.plan(reference["plan_id"], reference["plan_version"]))
            issue = client.plan_issue(reference["plan_id"], reference["payload_digest"],
                                      "Factory plan: " + result.objective[:180], body)
            self.store.record_plan_issue(job["job_id"], job["generation"], reference["plan_id"], reference["plan_version"], issue)
        finally:
            client.close()

    @staticmethod
    def plan_body(plan):
        return json.dumps({"plan_id": plan["plan_id"], "plan_version": plan["version"],
            "payload_digest": plan["payload_digest"], "base_sha": plan["base_sha"],
            "plan": plan["result"]}, ensure_ascii=False, indent=2)

    async def publish(self, job, project):
        if self.store.job(job["job_id"])["status"] != "VERIFYING":
            self.store.change(job["job_id"], "VERIFYING", generation=job["generation"])
        checkpoint = job["result"]
        verified = checkpoint.get("final_verification")
        if verified is None:
            worktree = self.config.state_dir / "workspaces" / job["run_id"] / "task"
            if not job.get("reconnected"):
                worktree = await asyncio.to_thread(workspace.prepare, project, self.config.state_dir,
                    job["run_id"], checkpoint["checkpoint_sha"], Path(checkpoint["checkpoint_repository"]))
            plan = job["payload"]["plan"]
            command_ids = {name for criterion in plan["acceptance_criteria"] for name in criterion["command_ids"]}
            command_ids.update(name for task in plan["tasks"] for name in task["test_command_ids"])
            tests = await self.verify(job, project, worktree, checkpoint["checkpoint_sha"], command_ids)
            from opsctl.evidence import scan_commits
            paths = await asyncio.to_thread(workspace.verify_commit, worktree, job["payload"]["base_sha"],
                checkpoint["checkpoint_sha"], project.allowed_paths, project.forbidden_paths + project.read_only_paths)
            scan = await asyncio.to_thread(scan_commits, worktree, job["payload"]["base_sha"], checkpoint["checkpoint_sha"])
            tasks = self.store.job(job["job_id"])["tasks"]
            verified = {"schema_version": "1", "job_id": job["job_id"], "run_id": job["run_id"],
                "base_sha": job["payload"]["base_sha"], "result_sha": checkpoint["checkpoint_sha"],
                "changed_paths": paths, "tests": tests, "acceptance_criteria": plan["acceptance_criteria"],
                "task_evidence": [{"task_id": t["name"], "result_sha": t["result"]["result_sha"],
                                   "artifact_ref": t["result"].get("artifact_ref")} for t in tasks],
                "secret_scan": scan, "review": {"status": "not_run"}, "ci": {"status": "not_run"},
                "known_limits": list(dict.fromkeys(limit for t in tasks for limit in t["result"]["known_limits"])),
                "development": self.config.development}
            ref = self.artifacts.write(job["job_id"], "evidence", verified, job["run_id"])
            checkpoint = self.store.verification_done(job["job_id"], job["generation"], verified, ref)["result"]
        if verified["result_sha"] != checkpoint["checkpoint_sha"]:
            raise FactoryError("EVIDENCE_MISMATCH", "Final evidence differs from the publication SHA")
        self.artifacts.read(job["job_id"], checkpoint["evidence_ref"], 0)
        if not project.github:
            await asyncio.to_thread(publication.prepare_publish, project, self.config.state_dir, job["job_id"],
                Path(checkpoint["checkpoint_repository"]), job["payload"]["base_sha"], checkpoint["checkpoint_sha"])
            self.store.change(job["job_id"], "SUCCEEDED", {"summary": "Local implementation verified",
                "next_action": "review_evidence"}, generation=job["generation"])
            self.store.finish_run(job["run_id"], {"exit_code": 0})
            return
        published = self.store.publication(job["job_id"])
        if published and published["result_sha"] != checkpoint["checkpoint_sha"]:
            raise FactoryError("EVIDENCE_MISMATCH", "Publication differs from the saved checkpoint")
        if published is None:
            body = self.pr_body(job, verified, checkpoint["evidence_ref"])
            published = await asyncio.to_thread(publication.publish, project, self.config.state_dir, job["job_id"],
                Path(checkpoint["checkpoint_repository"]), job["payload"]["base_sha"], checkpoint["checkpoint_sha"], body,
                lambda: self.store.fence(job["job_id"], job["generation"]),
                authorize=lambda: self.recheck_publication(job), store=self.store,
                generation=job["generation"], run_id=job["run_id"])
            self.store.record_publication(job["job_id"], job["generation"], published)
            self.store.update_ci(job["job_id"], published["result_sha"], published["ci"])
        self.artifacts.write(job["job_id"], "publication", published, job["run_id"])
        self.store.change(job["job_id"], "SUCCEEDED", {"summary": "Verified implementation published as Draft PR",
            "next_action": "review_pr_and_ci"}, generation=job["generation"])
        self.store.finish_run(job["run_id"], {"exit_code": 0, "result_sha": published["result_sha"]})

    def recheck_publication(self, job):
        project, plan = self.checked_plan(job["plan_id"], job["plan_version"])
        self.check_approval(project, plan)
        self.store.fence(job["job_id"], job["generation"])

    @staticmethod
    def pr_body(job, evidence, ref):
        plan = job["payload"]["plan"]
        return (plan["objective"] + "\n\nAcceptance criteria:\n"
            + "\n".join(f"- {c['id']}: {c['description']} ({', '.join(c['command_ids'])})" for c in plan["acceptance_criteria"])
            + "\n\nChanged paths:\n" + "\n".join("- " + path for path in evidence["changed_paths"])
            + "\n\nFinal SHA verification:\n" + "\n".join(f"- {t['command_id']}: exit {t['exit_code']}" for t in evidence["tests"])
            + "\n\n" + json.dumps({"plan_id": job["plan_id"], "base_sha": evidence["base_sha"],
                "result_sha": evidence["result_sha"], "evidence_ref": ref, "review": "not_run",
                "ci": "pending observation after PR creation", "known_limits": evidence["known_limits"],
                "development": evidence["development"]}, ensure_ascii=False, indent=2))

    async def verify(self, job, project, worktree, result_sha, command_ids):
        tests = []
        await asyncio.to_thread(workspace.verify_checkout, worktree, result_sha)
        for command in project.test_commands:
            if command.id not in command_ids:
                continue
            output = await worker.verify_command(command.argv, worktree, command.timeout_seconds, command.id,
                lambda: self.cancelled(job["job_id"]), lambda value: self.store.process(job["run_id"], value),
                recover=job.get("reconnected", False))
            ref = self.artifacts.write(job["job_id"], "test-output", output, job["run_id"])
            await asyncio.to_thread(workspace.verify_checkout, worktree, result_sha)
            if output["error_code"]:
                raise FactoryError(output["error_code"], "Verification command did not finish")
            tests.append({"command_id": command.id, "exit_code": output["exit_code"], "artifact_ref": ref,
                          "result_sha": result_sha})
            if output["exit_code"]:
                raise FactoryError("VERIFICATION_FAILED", "Registered verification command failed")
        if {t["command_id"] for t in tests} != set(command_ids):
            raise FactoryError("EVIDENCE_MISMATCH", "Final verification is missing a required command")
        return tests

    async def implement(self, job, project, worktree, cancelled, on_start):
        task = job["task"]["payload"]
        prompt = ("Implement only this approved task. Do not push, create PRs, or alter policy. "
            "Use the engine's verified repository_context snapshot. Edit with the file patch tool; "
            "do not require shell reads when the complete snapshot is provided. Run registered tests when permitted; "
            "the controller independently reruns them. completed means the requested code edit is done; "
            "report any permission/test limitations in known_limits rather than claiming tests passed.\n") + json.dumps(
            {"task": task, "forbidden_paths": project.forbidden_paths, "read_only_paths": project.read_only_paths,
             "repository_context": await asyncio.to_thread(workspace.context_snapshot, worktree,
                 task["allowed_paths"], project.forbidden_paths),
             "test_commands": [c.model_dump() for c in project.test_commands if c.id in task["test_command_ids"]]}, ensure_ascii=False)
        result, logs = await worker.execute(project.worker, worktree, prompt, worker.ImplementationResult, cancelled, on_start,
                                            recover=job.get("reconnected", False))
        self.artifacts.write(job["job_id"], "worker-log", logs, job["run_id"])
        if not result.completed:
            raise FactoryError("WORKER_BLOCKED", "Worker did not complete the requested task")
        if self.store.job(job["job_id"])["status"] != "VERIFYING":
            self.store.change(job["job_id"], "VERIFYING", generation=job["generation"])
        write_denied = project.forbidden_paths + project.read_only_paths
        result_sha = await asyncio.to_thread(workspace.commit_result, worktree, task["allowed_paths"], write_denied)
        paths = await asyncio.to_thread(workspace.verify_commit, worktree, job["payload"]["base_sha"],
                                        result_sha, project.allowed_paths, write_denied)
        from opsctl.evidence import scan_commits
        scan = await asyncio.to_thread(scan_commits, worktree, job["payload"]["base_sha"], result_sha)
        tests = await self.verify(job, project, worktree, result_sha, task["test_command_ids"])
        evidence = {"schema_version": "1", "job_id": job["job_id"], "run_id": job["run_id"],
                    "base_sha": job["payload"]["base_sha"], "result_sha": result_sha,
                    "changed_paths": paths, "tests": tests, "secret_scan": scan,
                    "review": {"status": "not_run"}, "ci": {"status": "not_run"},
                    "known_limits": [redact(limit) for limit in result.known_limits], "development": self.config.development}
        ref = self.artifacts.write(job["job_id"], "evidence", evidence, job["run_id"])
        self.store.task_done(job["task"]["task_id"], job["job_id"], job["generation"], {**evidence, "artifact_ref": ref}, {
            "checkpoint_sha": result_sha, "checkpoint_repository": str(worktree), "evidence_ref": ref})
        self.store.change(job["job_id"], "QUEUED", {
            "summary": "Task verified; continue remaining tasks and final verification",
            "ci": {"status": "not_run"}, "next_action": "review_evidence"}, generation=job["generation"])
        self.store.finish_run(job["run_id"], {"exit_code": 0, "evidence_ref": ref})

    def poll_ci(self):
        for record in self.store.pending_ci(time.time() - 30):
            try:
                project = self.project(record["project_id"])
            except FactoryError:
                continue
            if not project.github:
                continue
            manifest = self.store.job(record["job_id"])["payload"]
            if configuration.digest(project) != manifest.get("config_digest"):
                continue  # Changed required checks cannot silently validate an older manifest.
            client = GitHub(project.github)
            try:
                sha = record["result"]["result_sha"]
                self.store.update_ci(record["job_id"], sha, client.ci(sha))
            except FactoryError:
                self.store.update_ci(record["job_id"], sha, {**record["result"]["ci"], "observer_error": "GITHUB_UNAVAILABLE"})
                log.warning("CI observation unavailable for %s", record["job_id"])
            finally:
                client.close()

    def poll_external(self):
        # Reconciliation is read-only and may record results after a Job was cancelled.
        for operation in self.store.pending_external(time.time() - 30):
            client = None
            try:
                project = self.project(operation["project_id"])
                if not project.github:
                    continue
                intent = operation["result"]["intent"]
                expected = f"https://github.com/{project.github.owner}/{project.github.repository}.git"
                if expected != intent["remote"]:
                    continue
                client = GitHub(project.github)
                if operation["method"] == "external:push":
                    if client.optional_head(intent["branch"]) == intent["result_sha"]:
                        self.store.external_observed(operation["operation_id"], {"branch": intent["branch"], "result_sha": intent["result_sha"]})
                else:
                    pr = client.find_pr(operation["job_id"], intent["result_sha"], intent["branch"], project.base_branch)
                    if pr:
                        self.store.external_observed(operation["operation_id"], {"branch": intent["branch"],
                            "result_sha": intent["result_sha"], "pr_number": pr["number"], "pr_url": pr["html_url"]})
            except FactoryError:
                log.warning("Remote observation unavailable for %s", operation["operation_id"])
            finally:
                if client:
                    client.close()
                self.store.external_checked(operation["operation_id"])

    def poll_approvals(self):
        if time.monotonic() - self.last_approval_poll < 30:
            return
        self.last_approval_poll = time.monotonic()
        # ponytail: bounded recent-plan polling; add pagination if more than 100 plans await approval.
        for plan in self.store.shared_plans():
            try:
                project = self.project(plan["project_id"])
                if project.github and project.github.plan_approver_ids:
                    self.check_approval(project, plan)
            except FactoryError:
                pass  # Failed/revoked observations never create an approval.

    def backup_health(self):
        state = self.store.runtime("backup") or {}
        last = state.get("last_success", {})
        return {"enabled": self.config.backup_dir is not None,
            "status": state.get("status", "NEVER_RUN" if self.config.backup_dir else "DISABLED"),
            "interval_seconds": 3600, "retention_days": 7,
            "snapshot_started_at": last.get("snapshot_started_at"),
            "completed_at": last.get("completed_at"), "error_code": state.get("error_code"),
            "uncheckpointed_progress_included": False}

    def backup_due(self):
        if self.config.backup_dir is None:
            return
        now = time.time()
        state = self.store.runtime("backup") or {}
        policy_digest = configuration.digest({"directory": str(self.config.backup_dir), "key_file": str(self.config.backup_key_file)})
        last = state.get("last_success", {})
        age = now - last.get("snapshot_started_at", 0)
        if last.get("policy_digest") == policy_digest and 0 <= age < 3600:
            return
        if state.get("policy_digest") == policy_digest:
            if 0 <= now - state.get("last_attempt", 0) < 60:
                return
        state = {**state, "status": "RUNNING", "last_attempt": now, "policy_digest": policy_digest}
        self.store.set_runtime("backup", state)
        try:
            recovery.backup_key(self.config.backup_key_file)  # Scheduler never invents a missing recovery key.
            directory = self.config.backup_dir
            if directory.is_symlink() or directory.resolve() != directory.absolute():
                raise FactoryError("NOT_AUTHORIZED", "Backup directory cannot be redirected")
            report = recovery.create_backup(self.store, self.config.state_dir,
                directory / ("factory-" + uuid4().hex + ".sfmcp"), self.config.backup_key_file)
            report["policy_digest"] = policy_digest
            archives = state.get("archives", []) + [report]
            state = {**state, "status": "BACKED_UP", "last_success": report, "archives": archives, "error_code": None}
            self.store.set_runtime("backup", state)  # Record ownership before attempting retention.
            kept, removed = recovery.prune_backups(directory, archives, time.time())
            self.store.set_runtime("backup", {**state, "archives": kept, "removed_archives": removed})
        except Exception as exc:
            code = exc.code if isinstance(exc, FactoryError) else "BACKUP_FAILED"
            self.store.set_runtime("backup", {**state, "status": "FAILED", "error_code": code})
            log.warning("Scheduled backup failed: %s", code)

    async def services(self):
        async def backups():
            while not self.stop.is_set():
                await asyncio.to_thread(self.backup_due)
                await asyncio.to_thread(self.stop.wait, 60)
        backup_task = asyncio.create_task(backups()) if self.config.backup_dir else None
        try:
            await self.loop()
        finally:
            self.stop.set()
            if backup_task:
                await backup_task

    async def loop(self):
        if os.name != "nt" and threading.current_thread() is threading.main_thread():
            loop = asyncio.get_running_loop()
            for signum in (signal.SIGTERM, signal.SIGINT):
                loop.add_signal_handler(signum, self.handle, "operator_stop", {})
        reconnect = []
        for job in self.store.unfinished():
            details = self.store.job(job["job_id"])
            run = details["runs"][-1] if details["runs"] else None
            if run and supervisor.stages(self.config.state_dir / "workspaces" / run["run_id"]):
                try:
                    for stage in supervisor.stages(self.config.state_dir / "workspaces" / run["run_id"]):
                        supervisor.inspect(stage)
                    reconnect.append(self.store.reattach(job["job_id"], run["run_id"], self.owner, job["version"], 30))
                    continue
                except FactoryError:
                    pass
            self.store.change(job["job_id"], "BLOCKED", {"summary": "Engine restarted; previous run requires reconciliation"})
        while not self.stop.is_set():
            await asyncio.to_thread(self.poll_approvals)
            await asyncio.to_thread(self.poll_external)
            await asyncio.to_thread(self.poll_ci)
            if self.stop.is_set():
                break
            limits = {p.project_id: p.worker.max_attempts for p in self.projects.values()}
            job = reconnect.pop(0) if reconnect else None
            if job is None and all(self.run_stopped(run) for run in self.store.open_runs()):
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

    def run_stopped(self, run):
        folders = supervisor.stages(self.config.state_dir / "workspaces" / run["run_id"])
        try:
            if folders:
                statuses = [supervisor.inspect(folder) for folder in folders]
                return all(status["state"] == "exited" and (status.get("outcome") or status.get("launch_failed")) for status in statuses)
            process = run["process"]
            if process.get("pid"):
                current = supervisor.fingerprint(process["pid"])
                if current is None:
                    return True
                if process.get("birth"):
                    return current != process["birth"]
                return False  # Legacy wall-clock PID records cannot establish ownership.
            return True
        except FactoryError:
            return False

    def run(self):
        with EngineLock(self.config.state_dir / "engine.lock"):
            ipc = IPCServer(self.config, self.handle)
            try:
                ipc.start()
                asyncio.run(self.services())
            finally:
                ipc.close()
