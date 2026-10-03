import json
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import yaml
from pydantic import ValidationError
from support import fixture, plan_result, save_config

from opsctl import config
from opsctl.engine import Engine
from opsctl.models import (
    GitHubConfig,
    PrincipalBinding,
    ReleaseEnvironment,
)
from opsctl.workspace import git

LATER = datetime.now(timezone.utc) + timedelta(days=1)
SHA = "a" * 40
ARTIFACT = "sha256:" + "b" * 64


def policy(*roles):
    return {"version": 1, "rules": [{"role": r} for r in roles], "expires_at": LATER.isoformat()}


class FakeGitHub:
    """Remote state for releases: comments by digest, dispatched runs and environment deployments."""

    def __init__(self):
        self.decided: dict[str, list[dict]] = {}
        self.dispatched: list[dict] = []
        self.runs: list[dict] = []
        self.deployed: list[dict] = []
        self.auto_complete = "success"

    def __call__(self, *args, **kwargs):
        return self

    def close(self):
        pass

    def shared_issue(self, kind, identity, digest, title, body):
        return {"number": 5, "html_url": "https://github.com/fixture/example/issues/5"}

    def decisions(self, kind, issue_number, identity, digest, allowed, ttl, not_before, body):
        return [d for d in self.decided.get((identity, digest), []) if d["actor_id"] in allowed]

    def approve(self, release, actor, kind="approve", age=0, digest=None):
        """A comment on this Release's own Issue; digest defaults to the Release's exact digest."""
        at = time.time() - age
        key = (release["release_id"], digest or release["release_digest"])
        self.decided.setdefault(key, []).append({"actor_id": actor, "decision": kind, "decided_at": at,
            "expires_at": at + 600, "source_ref": f"https://github.com/fixture/example/issues/5#c{actor}"})

    def dispatch_workflow(self, workflow, ref, inputs, before_send=None):
        if before_send:
            before_send()
        self.dispatched.append({"workflow": workflow, "ref": ref, "inputs": inputs})
        if self.auto_complete:
            self.runs.append({"id": len(self.runs) + 1, "display_title": f"deploy {inputs['release_id']}",
                "path": workflow, "head_branch": ref, "event": "workflow_dispatch", "status": "completed",
                "conclusion": self.auto_complete, "html_url": "https://github.com/fixture/example/actions/runs/1"})
            self.deployed.append({"sha": inputs["result_sha"], "created_at": time.time(),
                                  "payload": {"release_digest": inputs["release_digest"]}})

    def workflow_runs(self, workflow, ref):
        return list(self.runs)

    def deployments(self, environment):
        return list(self.deployed)


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="factory-release-")
        self.root = Path(self.tmp.name)
        project = fixture(self.root)
        project.allowed_remote = "https://github.com/fixture/example.git"
        git(project.repository, "remote", "add", "origin", project.allowed_remote)
        project.github = GitHubConfig(owner="fixture", repository="example", app_id=1, installation_id=2,
                                      private_key_file=self.root / "absent.pem")
        self.health = self.root / "healthy"
        self.health.write_text("ok", encoding="utf-8")
        check = [sys.executable, "-c", f"import pathlib,sys;sys.exit(0 if pathlib.Path({str(self.health)!r}).exists() else 1)"]
        project.release = {"environments": [
            {"name": "staging", "workflow": ".github/workflows/deploy.yml", "approval_policy": policy("engineering"),
             "enabled": True, "observation_seconds": 0, "health_command": {"id": "health", "argv": check}},
            {"name": "production", "workflow": ".github/workflows/deploy.yml", "requires": "staging",
             "approval_policy": policy("engineering", "product"), "enabled": True, "observation_seconds": 0,
             "health_command": {"id": "health", "argv": check}}]}
        self.project = project
        self.remote = FakeGitHub()
        self.patcher = patch("opsctl.release.GitHub", new=self.remote)
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.tmp.cleanup()

    def engine(self):
        path = save_config(self.root, self.project)
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        data["principals"] = [PrincipalBinding(principal_id=n, roles=r, github_ids=g).model_dump(mode="json") for n, r, g in (
            ("alice", ["engineering", "product"], [101]), ("bob", ["product"], [102]), ("dave", ["engineering"], [104]))]
        data["principals"][2]["peer_uids"] = [3001]
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        engine = Engine(config.settings(path))
        engine.releases.interval = 0  # Tests drive each observation explicitly.
        return engine

    def published_job(self, engine, sha=SHA, ci="green"):
        payload = {"plan": plan_result().model_dump(mode="json"), "base_sha": "0" * 40, "config_digest": "x", "payload_digest": sha}
        job = engine.store.enqueue("fixture", "local-operator", "implement", sha, payload, plan_id="PLAN-" + sha[:6], plan_version=1)
        with engine.store.transaction() as db:
            db.execute("UPDATE jobs SET status='SUCCEEDED' WHERE job_id=?", (job["job_id"],))
            db.execute("INSERT INTO publications VALUES(?,?,?)", (job["job_id"], json.dumps({
                "result_sha": sha, "pr_number": 1, "pr_url": "https://github.com/fixture/example/pull/1",
                "ci": {"status": ci, "result_sha": sha}}), time.time()))
        return job["job_id"]

    def request(self, engine, job_id, environment, key, artifact=ARTIFACT):
        return engine.handle("release_request", {"job_id": job_id, "environment": environment,
                                                 "artifact_digest": artifact, "idempotency_key": key})

    def drive(self, engine, times=6):
        for _ in range(times):
            engine.poll_releases()

    def release(self, engine, release_id):
        return engine.handle("release_status", {"project_id": "fixture", "release_id": release_id})

    def test_production_policy_requires_two_distinct_roles_and_a_protected_workflow(self):
        base = {"name": "production", "workflow": ".github/workflows/deploy.yml", "approval_policy": policy("engineering")}
        with self.assertRaises(ValidationError):
            ReleaseEnvironment.model_validate(base)
        with self.assertRaises(ValidationError):
            ReleaseEnvironment.model_validate({**base, "approval_policy": policy("engineering", "engineering")})
        with self.assertRaises(ValidationError):
            ReleaseEnvironment.model_validate({**base, "approval_policy": policy("engineering", "product"),
                                               "workflow": "scripts/deploy.sh"})
        ReleaseEnvironment.model_validate({**base, "approval_policy": policy("engineering", "product")})

    def test_requests_require_enabled_environment_green_ci_and_prerequisite(self):
        engine = self.engine()
        job_id = self.published_job(engine)
        self.assertEqual("PREREQUISITE_MISSING", self.request(engine, job_id, "production", "p")["error"]["code"])
        pending = self.published_job(engine, sha="c" * 40, ci="pending")
        self.assertEqual("CI_NOT_GREEN", self.request(engine, pending, "staging", "c")["error"]["code"])
        first = self.request(engine, job_id, "staging", "s")
        self.assertEqual("REQUESTED", first["status"])
        self.assertEqual(first["release_id"], self.request(engine, job_id, "staging", "s")["release_id"])
        conflict = self.request(engine, job_id, "staging", "s", artifact="sha256:" + "c" * 64)
        self.assertEqual("IDEMPOTENCY_CONFLICT", conflict["error"]["code"])
        self.assertEqual("RELEASE_ACTIVE", self.request(engine, job_id, "staging", "other")["error"]["code"])
        for environment in self.project.release.environments:
            environment.enabled = False
        disabled = self.engine()
        self.assertEqual("ENVIRONMENT_DISABLED", self.request(disabled, job_id, "staging", "d")["error"]["code"])
        self.assertFalse(disabled.handle("factory_doctor", {})["production_deployment_enabled"])

    def test_two_people_in_two_roles_release_the_exact_digest_then_observe(self):
        engine = self.engine()
        job_id = self.published_job(engine)
        staging = self.request(engine, job_id, "staging", "s")
        self.drive(engine)
        self.assertEqual("AWAITING_APPROVAL", self.release(engine, staging["release_id"])["status"])
        self.remote.approve(staging, 104)
        self.drive(engine)
        self.assertEqual("SUCCEEDED", self.release(engine, staging["release_id"])["status"])
        production = self.request(engine, job_id, "production", "p")
        digest = production["release_digest"]
        self.remote.approve(production, 101)  # One person holding both roles fills only one slot.
        self.drive(engine)
        status = self.release(engine, production["release_id"])
        self.assertEqual("AWAITING_APPROVAL", status["status"])
        self.assertEqual(1, len(self.remote.dispatched))
        self.remote.approve(production, 102, digest="0" * 64)  # Approval of another digest does not count.
        self.remote.approve(production, 102, age=700)  # Expired approval does not count.
        self.drive(engine)
        self.assertEqual("AWAITING_APPROVAL", self.release(engine, production["release_id"])["status"])
        self.remote.approve(production, 102)
        self.drive(engine)
        final = self.release(engine, production["release_id"])
        self.assertEqual("SUCCEEDED", final["status"])
        self.assertEqual(2, len(self.remote.dispatched))
        sent = self.remote.dispatched[-1]
        self.assertEqual((".github/workflows/deploy.yml", "main"), (sent["workflow"], sent["ref"]))
        self.assertEqual({"release_id": production["release_id"], "result_sha": SHA, "artifact_digest": ARTIFACT,
                          "release_digest": digest, "environment": "production"}, sent["inputs"])
        self.assertEqual({"alice", "bob"}, {a["principal_id"] for a in final["result"]["approvers"]})
        self.assertEqual("SUCCEEDED", engine.store.job(job_id)["status"])  # Releases never rewrite Jobs.

    def test_rejection_expiry_and_bypass_are_refused(self):
        engine = self.engine()
        job_id = self.published_job(engine)
        rejected = self.request(engine, job_id, "staging", "r")
        self.remote.approve(rejected, 104)
        self.remote.approve(rejected, 101, kind="reject")
        self.drive(engine)
        self.assertEqual("REJECTED", self.release(engine, rejected["release_id"])["status"])
        expired = self.request(engine, job_id, "staging", "e")
        with engine.store.transaction() as db:
            db.execute("UPDATE releases SET expires_at=0 WHERE release_id=?", (expired["release_id"],))
        self.remote.approve(expired, 104)
        self.drive(engine)
        self.assertEqual("EXPIRED", self.release(engine, expired["release_id"])["status"])
        bypass = self.request(engine, job_id, "staging", "b")
        self.remote.deployed.append({"sha": "d" * 40, "created_at": time.time(), "payload": {}})
        self.remote.approve(bypass, 104)
        self.drive(engine)
        result = self.release(engine, bypass["release_id"])
        self.assertEqual(("QUARANTINED", "BYPASS_DETECTED"), (result["status"], result["result"].get("error_code")), result)

    def test_unregistered_workflow_run_is_not_accepted(self):
        engine = self.engine()
        job_id = self.published_job(engine)
        self.remote.auto_complete = None
        release = self.request(engine, job_id, "staging", "w")
        self.remote.approve(release, 104)
        self.drive(engine)
        self.assertEqual("DEPLOYING", self.release(engine, release["release_id"])["status"])
        self.remote.runs.append({"id": 9, "display_title": f"deploy {release['release_id']}", "path": ".github/workflows/other.yml",
            "head_branch": "main", "event": "workflow_dispatch", "status": "completed", "conclusion": "success"})
        self.drive(engine)
        result = self.release(engine, release["release_id"])
        self.assertEqual(("QUARANTINED", "BYPASS_DETECTED"), (result["status"], result["result"].get("error_code")), result)

    def test_health_failure_rolls_back_once_to_the_previous_successful_release(self):
        engine = self.engine()
        first_job = self.published_job(engine)
        first = self.request(engine, first_job, "staging", "1")
        self.remote.approve(first, 104)
        self.drive(engine)
        self.assertEqual("SUCCEEDED", self.release(engine, first["release_id"])["status"])
        second_job = self.published_job(engine, sha="e" * 40)
        second = self.request(engine, second_job, "staging", "2")
        self.remote.approve(second, 104)
        self.health.unlink()
        self.drive(engine, 14)
        failed = self.release(engine, second["release_id"])
        self.assertEqual("FAILED", failed["status"])
        rollback = self.release(engine, failed["result"]["rollback_release_id"])
        self.assertEqual(SHA, rollback["result_sha"])
        self.assertEqual(first["release_id"], rollback["rollback_of"])
        self.assertEqual("FAILED", rollback["status"])  # Health still failing: no second rollback.
        self.assertNotIn("rollback_release_id", rollback["result"])
        self.assertEqual(3, len(self.remote.dispatched))

    def test_dispatch_timeout_quarantines_and_only_an_operator_resolves_it(self):
        engine = self.engine()
        job_id = self.published_job(engine)
        self.remote.auto_complete = None
        release = self.request(engine, job_id, "staging", "t")
        self.remote.approve(release, 104)
        self.drive(engine)
        with engine.store.transaction() as db:
            row = json.loads(db.execute("SELECT result_json FROM releases WHERE release_id=?", (release["release_id"],)).fetchone()[0])
            row["dispatched_at"] = 0
            db.execute("UPDATE releases SET result_json=? WHERE release_id=?", (json.dumps(row), release["release_id"]))
        self.drive(engine)
        self.assertEqual("QUARANTINED", self.release(engine, release["release_id"])["status"])
        self.assertEqual("RELEASE_ACTIVE", self.request(engine, job_id, "staging", "next")["error"]["code"])
        refused = engine.handle("release_resolve", {"release_id": release["release_id"], "note": "checked"}, {"uid": 3001})
        self.assertEqual("NOT_AUTHORIZED", refused["error"]["code"])
        resolved = engine.handle("release_resolve", {"release_id": release["release_id"], "note": "No run was started"})
        self.assertEqual("FAILED", resolved["status"])
        self.assertEqual("REQUESTED", self.request(engine, job_id, "staging", "next")["status"])

    def test_existing_run_after_restore_is_reconciled_instead_of_dispatched_again(self):
        engine = self.engine()
        job_id = self.published_job(engine)
        release = self.request(engine, job_id, "staging", "r")
        self.remote.approve(release, 104)
        self.drive(engine, 2)
        self.assertEqual("APPROVED", self.release(engine, release["release_id"])["status"])
        self.remote.runs.append({"id": 1, "display_title": f"deploy {release['release_id']}", "path": ".github/workflows/deploy.yml",
            "head_branch": "main", "event": "workflow_dispatch", "status": "completed", "conclusion": "success"})
        self.remote.deployed.append({"sha": release["result_sha"], "created_at": time.time(),
                                     "payload": {"release_digest": release["release_digest"]}})
        self.drive(engine)
        self.assertEqual([], self.remote.dispatched)
        self.assertEqual("SUCCEEDED", self.release(engine, release["release_id"])["status"])


if __name__ == "__main__":
    unittest.main()
