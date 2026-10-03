"""Release lifecycle (M4), separate from development Jobs.

A Release deploys one published, CI-green result to a registered environment. Approval is bound to a digest
of the exact SHA, artifact, workflow and policy; deployment happens only through the registered protected
workflow; observation failures trigger one rollback to the previous successful Release.
"""

import logging
import os
import subprocess
import time
from contextlib import closing
from typing import Callable, Iterable

from opsctl import council
from opsctl.config import digest
from opsctl.errors import FactoryError
from opsctl.github import GitHub
from opsctl.models import (
    Project,
    ReleaseEnvironment,
    ReleaseRequestInput,
    ReleaseResolveInput,
    ReleaseStatusInput,
    Settings,
)
from opsctl.state import Store, encode, identifier, row_data

log = logging.getLogger(__name__)

TERMINAL = {"SUCCEEDED", "FAILED", "REJECTED", "EXPIRED", "QUARANTINED"}
# A quarantined Release is no longer advanced but still blocks its environment until an operator resolves it.
CLOSED = TERMINAL - {"QUARANTINED"}
TRANSITIONS = {
    "REQUESTED": {"AWAITING_APPROVAL", "EXPIRED"},
    "AWAITING_APPROVAL": {"APPROVED", "REJECTED", "EXPIRED"},
    "APPROVED": {"DEPLOYING", "AWAITING_APPROVAL", "EXPIRED", "FAILED"},
    "DEPLOYING": {"OBSERVING", "FAILED", "QUARANTINED"},
    "OBSERVING": {"SUCCEEDED", "FAILED", "QUARANTINED"},
    "QUARANTINED": {"FAILED"},
}
HEALTH_ENV = ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "HOME", "LANG")


class ReleaseRecords:
    """Persistence for Releases and their observed decisions."""

    def __init__(self, store: Store):
        self.store = store

    @staticmethod
    def _get(db, release_id: str) -> dict:
        row = db.execute("SELECT * FROM releases WHERE release_id=?", (release_id,)).fetchone()
        if row is None:
            raise FactoryError("NOT_FOUND", "Release was not found")
        return row_data(row)

    @staticmethod
    def _event(db, release: dict, status: str) -> None:
        db.execute("INSERT INTO outbox(job_id,project_id,principal,kind,payload_json,created_at) VALUES(?,?,?,?,?,?)",
                   (release["job_id"], release["project_id"], release["requested_by"], "RELEASE_" + status,
                    encode({"release_id": release["release_id"], "environment": release["environment"],
                            "summary": f"Release {release['environment']} {status.lower()}"}), time.time()))

    def get(self, release_id: str) -> dict:
        with closing(self.store.connect()) as db:
            return self._get(db, release_id)

    def find(self, project_id: str, principal: str, key: str) -> dict | None:
        with closing(self.store.connect()) as db:
            row = db.execute("SELECT * FROM releases WHERE project_id=? AND requested_by=? AND request_key=?",
                             (project_id, principal, key)).fetchone()
            return row_data(row) if row else None

    def listing(self, project_id: str, limit: int) -> list[dict]:
        with closing(self.store.connect()) as db:
            return [row_data(r) for r in db.execute(
                "SELECT * FROM releases WHERE project_id=? ORDER BY created_at DESC LIMIT ?", (project_id, limit))]

    def pending(self) -> list[dict]:
        marks = ",".join("?" * len(TERMINAL))
        with closing(self.store.connect()) as db:
            return [row_data(r) for r in db.execute(
                f"SELECT * FROM releases WHERE status NOT IN ({marks}) ORDER BY created_at LIMIT 100", tuple(TERMINAL))]

    def succeeded(self, project_id: str, environment: str, result_sha: str, artifact: str) -> bool:
        with closing(self.store.connect()) as db:
            return db.execute("SELECT 1 FROM releases WHERE project_id=? AND environment=? AND result_sha=? "
                              "AND artifact_digest=? AND status='SUCCEEDED' AND rollback_of IS NULL",
                              (project_id, environment, result_sha, artifact)).fetchone() is not None

    def dispatched(self, project_id: str, environment: str) -> set[tuple[str, str]]:
        with closing(self.store.connect()) as db:
            return {(r["release_digest"], r["result_sha"]) for r in db.execute(
                "SELECT release_digest,result_sha FROM releases WHERE project_id=? AND environment=? "
                "AND status IN ('DEPLOYING','OBSERVING','SUCCEEDED','FAILED')", (project_id, environment))}

    def create(self, values: dict) -> dict:
        now = time.time()
        marks = ",".join("?" * len(CLOSED))
        with self.store.transaction() as db:
            if db.execute(f"SELECT 1 FROM releases WHERE project_id=? AND environment=? AND status NOT IN ({marks})",
                          (values["project_id"], values["environment"], *CLOSED)).fetchone():
                raise FactoryError("RELEASE_ACTIVE", "Another Release for this environment is still in progress")
            record = {"release_id": identifier("REL"), "version": 1, "rollback_of": None, "result": {},
                      "created_at": now, "updated_at": now, **values}
            db.execute("INSERT INTO releases(release_id,project_id,job_id,environment,result_sha,artifact_digest,"
                       "release_digest,status,version,requested_by,request_key,payload_digest,rollback_of,result_json,"
                       "expires_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                record["release_id"], record["project_id"], record["job_id"], record["environment"],
                record["result_sha"], record["artifact_digest"], record["release_digest"], record["status"], 1,
                record["requested_by"], record["request_key"], record["payload_digest"], record["rollback_of"],
                encode(record["result"]), record["expires_at"], now, now))
            release = self._get(db, record["release_id"])
            self._event(db, release, release["status"])
            return release

    def change(self, release: dict, status: str, result: dict | None = None) -> dict:
        with self.store.transaction() as db:
            return self._change(db, release, status, result or {})

    def _current(self, db, release: dict) -> dict:
        """Re-read the Release and refuse to act on a stale copy (CAS on version)."""
        current = self._get(db, release["release_id"])
        if current["version"] != release["version"]:
            raise FactoryError("STALE_VERSION", "Release changed concurrently")
        return current

    def _change(self, db, release: dict, status: str, result: dict) -> dict:
        current = self._current(db, release)
        if status not in TRANSITIONS.get(current["status"], set()):
            raise FactoryError("INVALID_STATE", f"Cannot transition {current['status']} to {status}")
        db.execute("UPDATE releases SET status=?,result_json=?,version=version+1,updated_at=? WHERE release_id=?",
                   (status, encode({**current["result"], **result}), time.time(), release["release_id"]))
        updated = self._get(db, release["release_id"])
        self._event(db, updated, status)
        return updated

    def update(self, release: dict, result: dict) -> None:
        """Record observation details without a state transition (CAS on version)."""
        with self.store.transaction() as db:
            current = self._current(db, release)
            db.execute("UPDATE releases SET result_json=?,version=version+1,updated_at=? WHERE release_id=?",
                       (encode({**current["result"], **result}), time.time(), release["release_id"]))

    def resolve(self, release: dict, principal: str, note: str) -> dict:
        return self.change(release, "FAILED", {"resolved_by": principal, "resolution": note})

    def fail(self, release: dict, error_code: str, previous: dict | None, ttl: int) -> dict:
        """Fail and, at most once, create a pre-authorized rollback to the previous successful Release."""
        with self.store.transaction() as db:
            rollback_id = None
            if previous and release["rollback_of"] is None:
                rollback_id, now = identifier("REL"), time.time()
                db.execute("INSERT INTO releases(release_id,project_id,job_id,environment,result_sha,artifact_digest,"
                           "release_digest,status,requested_by,request_key,payload_digest,rollback_of,result_json,"
                           "expires_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                    rollback_id, previous["project_id"], previous["job_id"], previous["environment"],
                    previous["result_sha"], previous["artifact_digest"], previous["release_digest"], "APPROVED",
                    release["requested_by"], "rollback:" + release["release_id"], previous["payload_digest"],
                    previous["release_id"], encode({"authorized_by": previous["release_id"],
                                                    "reason": f"Rollback after {error_code}"}), now + ttl, now, now))
            result = {"error_code": error_code, **({"rollback_release_id": rollback_id} if rollback_id else {})}
            failed = self._change(db, release, "FAILED", result)
            if rollback_id:
                self._event(db, self._get(db, rollback_id), "APPROVED")
            return failed

    def previous_success(self, release: dict) -> dict | None:
        with closing(self.store.connect()) as db:
            row = db.execute("SELECT * FROM releases WHERE project_id=? AND environment=? AND status='SUCCEEDED' "
                             "AND created_at<? AND release_digest!=? ORDER BY created_at DESC LIMIT 1",
                             (release["project_id"], release["environment"], release["created_at"],
                              release["release_digest"])).fetchone()
            return row_data(row) if row else None

    def record_decisions(self, release_id: str, decisions: list[dict]) -> None:
        with self.store.transaction() as db:
            db.execute("DELETE FROM release_decisions WHERE release_id=?", (release_id,))
            for d in decisions:
                db.execute("INSERT INTO release_decisions VALUES(?,?,?,?,?,?,?)", (release_id, int(d["actor_id"]),
                           d["decision"], d["decided_at"], d["expires_at"], d["source_ref"], time.time()))

    def decisions(self, release_id: str) -> list[dict]:
        with closing(self.store.connect()) as db:
            return [dict(r) for r in db.execute("SELECT actor_id,decision,decided_at,expires_at FROM release_decisions "
                                                "WHERE release_id=? AND observed_at>?", (release_id, time.time() - 60))]


class Releases:
    def __init__(self, store: Store, config: Settings, project: Callable[..., Project]):
        self.store, self.config, self.project = store, config, project
        self.records = ReleaseRecords(store)
        # Each Release is observed at most this often, keeping GitHub calls and health probes bounded.
        self.interval = 15.0
        self.last_polled: dict[str, float] = {}

    @staticmethod
    def environment(project: Project, name: str) -> ReleaseEnvironment:
        for environment in (project.release.environments if project.release else []):
            if environment.name == name:
                return environment
        raise FactoryError("NOT_FOUND", "Release environment is not registered")

    @staticmethod
    def public(release: dict) -> dict:
        return {"schema_version": "1", "state_version": release["version"],
                **{k: release[k] for k in ("release_id", "project_id", "job_id", "environment", "status", "result_sha",
                                           "artifact_digest", "release_digest", "rollback_of", "result", "expires_at")}}

    def production_enabled(self, projects: Iterable[Project]) -> bool:
        return any(e.enabled and e.name == "production" for p in projects if p.release for e in p.release.environments)

    def request(self, request: ReleaseRequestInput, principal: str) -> dict:
        job = self.store.job(request.job_id)
        project = self.project(job["project_id"], principal, operate=True)
        environment = self.environment(project, request.environment)
        if not environment.enabled:
            raise FactoryError("ENVIRONMENT_DISABLED", "This environment is disabled until its release gate is accepted")
        published = self.store.publication(job["job_id"])
        if job["kind"] != "implement" or job["status"] != "SUCCEEDED" or not published:
            raise FactoryError("INVALID_STATE", "Only a succeeded, published implementation can be released")
        ci = published.get("ci", {})
        if ci.get("status") != "green" or ci.get("result_sha") != published["result_sha"]:
            raise FactoryError("CI_NOT_GREEN", "Required CI is not green for the exact published SHA")
        payload_digest = digest({"job_id": job["job_id"], "environment": environment.name,
                                 "artifact_digest": request.artifact_digest})
        existing = self.records.find(project.project_id, principal, request.idempotency_key)
        if existing:
            if existing["payload_digest"] != payload_digest:
                raise FactoryError("IDEMPOTENCY_CONFLICT", "Request key was used with different input")
            return self.public(existing)
        if environment.requires and not self.records.succeeded(project.project_id, environment.requires,
                                                               published["result_sha"], request.artifact_digest):
            raise FactoryError("PREREQUISITE_MISSING", f"Release the same SHA and artifact to {environment.requires} first")
        release_digest = digest({"project_id": project.project_id, "environment": environment.name,
            "result_sha": published["result_sha"], "artifact_digest": request.artifact_digest,
            "workflow": environment.workflow, "workflow_ref": environment.workflow_ref,
            "policy": environment.approval_policy.model_dump(mode="json")})
        return self.public(self.records.create({
            "project_id": project.project_id, "job_id": job["job_id"], "environment": environment.name,
            "result_sha": published["result_sha"], "artifact_digest": request.artifact_digest,
            "release_digest": release_digest, "status": "REQUESTED", "requested_by": principal,
            "request_key": request.idempotency_key, "payload_digest": payload_digest,
            "expires_at": time.time() + environment.request_ttl_seconds}))

    def resolve(self, request: ReleaseResolveInput, principal: str) -> dict:
        """Operator closes a quarantined Release after reconciling the environment by hand."""
        release = self.records.get(request.release_id)
        self.project(release["project_id"], principal, operate=True)
        if release["status"] != "QUARANTINED":
            raise FactoryError("INVALID_STATE", "Only a quarantined Release can be resolved")
        return self.public(self.records.resolve(release, principal, request.note))

    def status(self, request: ReleaseStatusInput, principal: str) -> dict:
        self.project(request.project_id, principal)
        if request.release_id:
            release = self.records.get(request.release_id)
            if release["project_id"] != request.project_id:
                raise FactoryError("NOT_AUTHORIZED", "Release belongs to another project")
            return {**self.public(release), "status": release["status"]}
        return {"schema_version": "1", "status": "OK",
                "releases": [self.public(r) for r in self.records.listing(request.project_id, request.limit)]}

    def poll(self) -> None:
        for release in self.records.pending():
            now = time.monotonic()
            if now - self.last_polled.get(release["release_id"], -self.interval) < self.interval:
                continue
            self.last_polled[release["release_id"]] = now
            try:
                self.advance(release)
            except FactoryError as exc:
                log.warning("Release %s observation unavailable: %s", release["release_id"], exc.code)

    def body(self, release: dict, environment: ReleaseEnvironment) -> str:
        return encode({"release_id": release["release_id"], "environment": environment.name,
                       "result_sha": release["result_sha"], "artifact_digest": release["artifact_digest"],
                       "workflow": environment.workflow, "workflow_ref": environment.workflow_ref,
                       "policy_version": environment.approval_policy.version, "release_digest": release["release_digest"]})

    def observe(self, client: GitHub, release: dict, environment: ReleaseEnvironment, ttl: int) -> dict:
        roles = {rule.role for rule in environment.approval_policy.rules}
        actors = {g for b in self.config.principals if roles & set(b.roles) for g in b.github_ids}
        decisions = client.decisions("release", release["result"]["issue_number"], release["release_id"],
            release["release_digest"], actors, ttl,
            int(release["created_at"]), self.body(release, environment))
        self.records.record_decisions(release["release_id"], decisions)
        return council.evaluate(environment.approval_policy, self.records.decisions(release["release_id"]),
                                self.config.principals, time.time())

    def advance(self, release: dict) -> None:
        project = self.project(release["project_id"])
        environment = self.environment(project, release["environment"])
        status, now = release["status"], time.time()
        if status in {"REQUESTED", "AWAITING_APPROVAL"} and now >= release["expires_at"]:
            self.records.change(release, "EXPIRED", {"error_code": "RELEASE_EXPIRED"})
            return
        client = GitHub(project.github, purpose="release")
        try:
            if status == "REQUESTED":
                issue = client.shared_issue("release", release["release_id"], release["release_digest"],
                    f"Release {environment.name}: {release['result_sha'][:12]}", self.body(release, environment))
                self.records.change(release, "AWAITING_APPROVAL",
                                    {"issue_number": issue["number"], "issue_url": issue["html_url"]})
            elif status == "AWAITING_APPROVAL":
                verdict = self.observe(client, release, environment, project.github.approval_ttl_seconds)
                if verdict["reason"] == "REJECTED":
                    self.records.change(release, "REJECTED", {"rejected_by": verdict["rejected_by"]})
                elif verdict["approved"]:
                    self.records.change(release, "APPROVED", {"approvers": verdict["approvers"]})
            elif status == "APPROVED":
                self.deploy(client, release, environment, project.github.approval_ttl_seconds)
            elif status == "DEPLOYING":
                self.watch(client, release, environment)
            elif status == "OBSERVING":
                if self.bypassed(client, release, environment):
                    self.records.change(release, "QUARANTINED", {"error_code": "BYPASS_DETECTED"})
                elif not self.healthy(environment):
                    failures = release["result"].get("health_failures", 0) + 1
                    if failures >= 2:
                        self.records.fail(release, "HEALTH_CHECK_FAILED", self.records.previous_success(release),
                                          environment.request_ttl_seconds)
                    else:
                        self.records.update(release, {"health_failures": failures})
                elif now >= release["result"]["observe_until"]:
                    self.records.change(release, "SUCCEEDED", {"observed_at": now})
        finally:
            client.close()

    def deploy(self, client: GitHub, release: dict, environment: ReleaseEnvironment, ttl: int) -> None:
        if release["rollback_of"] is None:
            # Re-check the quorum against a fresh observation immediately before dispatch.
            verdict = self.observe(client, release, environment, ttl)
            if not verdict["approved"]:
                self.records.change(release, "AWAITING_APPROVAL", {"approvers": [], "revoked": True})
                return
        if self.store.dispatch_paused():
            return
        if any(release["release_id"] in (r.get("display_title") or "")
               for r in client.workflow_runs(environment.workflow, environment.workflow_ref)):
            self.records.change(release, "DEPLOYING", {"dispatched_at": time.time(), "dispatch_reconciled": True})
            return
        inputs = {"release_id": release["release_id"], "result_sha": release["result_sha"],
                  "artifact_digest": release["artifact_digest"], "release_digest": release["release_digest"],
                  "environment": environment.name}
        # Record the intent first: a lost dispatch response is never retried into a second deployment.
        deploying = self.records.change(release, "DEPLOYING", {"dispatched_at": time.time(), "inputs": inputs})

        def fence() -> None:
            current = self.records.get(release["release_id"])
            if current["status"] != "DEPLOYING" or current["version"] != deploying["version"] or self.store.dispatch_paused():
                raise FactoryError("CANCELLED", "Release changed before dispatch")
        try:
            client.dispatch_workflow(environment.workflow, environment.workflow_ref, inputs, before_send=fence)
        except FactoryError as exc:
            log.warning("Release %s dispatch response uncertain: %s", release["release_id"], exc.code)

    def watch(self, client: GitHub, release: dict, environment: ReleaseEnvironment) -> None:
        runs = [r for r in client.workflow_runs(environment.workflow, environment.workflow_ref)
                if release["release_id"] in (r.get("display_title") or "")]
        if any(r.get("path") != environment.workflow or r.get("head_branch") != environment.workflow_ref
               or r.get("event") != "workflow_dispatch" for r in runs) or len(runs) > 1:
            self.records.change(release, "QUARANTINED", {"error_code": "BYPASS_DETECTED"})
            return
        if not runs:
            if time.time() - release["result"]["dispatched_at"] > environment.dispatch_timeout_seconds:
                self.records.change(release, "QUARANTINED", {"error_code": "DISPATCH_UNCONFIRMED"})
            return
        run = runs[0]
        if run.get("status") != "completed":
            return
        if run.get("conclusion") != "success":
            self.records.fail(release, "DEPLOY_FAILED", self.records.previous_success(release),
                              environment.request_ttl_seconds)
        elif self.bypassed(client, release, environment):
            self.records.change(release, "QUARANTINED", {"error_code": "BYPASS_DETECTED"})
        else:
            self.records.change(release, "OBSERVING", {"run_url": run.get("html_url"),
                                "observe_until": time.time() + environment.observation_seconds})

    def bypassed(self, client: GitHub, release: dict, environment: ReleaseEnvironment) -> bool:
        """A deployment this engine did not request (unknown digest or SHA) after the Release began."""
        known = self.records.dispatched(release["project_id"], environment.name)
        return any(item["created_at"] >= release["created_at"]
                   and (item["payload"].get("release_digest"), item["sha"]) not in known
                   for item in client.deployments(environment.name))

    def healthy(self, environment: ReleaseEnvironment) -> bool:
        command = environment.health_command
        if command is None:
            return True
        env = {k: os.environ[k] for k in HEALTH_ENV if k in os.environ}
        try:
            return subprocess.run(command.argv, cwd=self.config.state_dir, env=env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   timeout=command.timeout_seconds).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False
