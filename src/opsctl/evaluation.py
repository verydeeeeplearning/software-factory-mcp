"""Feedback records and evaluation-gated worker policy changes (M6).

Feedback (human fixes, UI acceptance, review findings) is linked to the Job and the worker policy version
that produced it, as counts and paths rather than raw traces. A candidate policy must beat or match the active
one on the registered holdout cases, needs a human operator to start a canary, is rolled back automatically
when the canary does worse, and becomes active only by a second explicit operator action.
"""

import hashlib
import json
import time
from contextlib import closing
from typing import Callable, Iterable

from opsctl import workspace
from opsctl.config import digest
from opsctl.errors import FactoryError
from opsctl.evidence import SECRET_PATTERNS
from opsctl.models import (
    EvaluationPromoteInput,
    EvaluationProposeInput,
    EvaluationRecordInput,
    EvaluationReplayInput,
    EvaluationReportInput,
    EvaluationStatusInput,
    Project,
    WorkerPolicy,
)
from opsctl.state import Store, encode, identifier, row_data

FINISHED = ("SUCCEEDED", "FAILED", "QUARANTINED")


def version_of(policy: dict | None) -> str:
    return (policy or {}).get("version", "baseline")


def policy_version(job: dict) -> str:
    return version_of(job["payload"].get("worker_policy"))


def summarize(outcomes: list[dict]) -> dict:
    return {"passed": sum(o["passed"] for o in outcomes), "total": len(outcomes),
            "wall_seconds": round(sum(o["wall_seconds"] for o in outcomes), 3), "cases": outcomes}


class Evaluations:
    def __init__(self, store: Store, project: Callable[..., Project]):
        self.store, self.project = store, project

    # Persistence -----------------------------------------------------------------------------------------
    def _candidate(self, db, candidate_id: str) -> dict:
        row = db.execute("SELECT * FROM policy_candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
        if row is None:
            raise FactoryError("NOT_FOUND", "Policy candidate was not found")
        return row_data(row)

    def candidate(self, candidate_id: str) -> dict:
        with closing(self.store.connect()) as db:
            return self._candidate(db, candidate_id)

    def change(self, candidate: dict, status: str, result: dict, expected: set[str]) -> dict:
        with self.store.transaction() as db:
            current = self._candidate(db, candidate["candidate_id"])
            if current["status"] not in expected:
                raise FactoryError("INVALID_STATE", f"Candidate is {current['status']}")
            db.execute("UPDATE policy_candidates SET status=?,result_json=?,updated_at=? WHERE candidate_id=?",
                       (status, encode({**current["result"], **result}), time.time(), candidate["candidate_id"]))
            return self._candidate(db, candidate["candidate_id"])

    def control(self, project_id: str) -> dict:
        return self.store.runtime("policy:" + project_id) or {"active": None, "canary": None}

    def set_control(self, project_id: str, value: dict) -> None:
        self.store.set_runtime("policy:" + project_id, value)

    @staticmethod
    def public(candidate: dict) -> dict:
        return {"schema_version": "1", **{k: candidate[k] for k in ("candidate_id", "project_id", "version", "status",
                                                                    "policy", "result")}}

    # Policy selection --------------------------------------------------------------------------------------
    def policy_for(self, project: Project, plan_id: str) -> dict | None:
        """Policy for a new implementation Job; None means the built-in baseline (kept out of old payloads)."""
        control = self.control(project.project_id)
        canary = control.get("canary")
        if canary and project.evaluation:
            bucket = int(hashlib.sha256(plan_id.encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
            if bucket < project.evaluation.canary_fraction:
                return canary["policy"]
        return control.get("active")

    # Feedback ----------------------------------------------------------------------------------------------
    def record(self, request: EvaluationRecordInput, principal: str) -> dict:
        job = self.store.job(request.job_id)
        self.project(job["project_id"], principal, operate=True)
        if any(p.search(request.note) for p in SECRET_PATTERNS):
            raise FactoryError("INVALID_INPUT", "Remove credential material from the note")
        return self.add(job, request.kind, request.model_dump(mode="json", exclude={"job_id", "kind"}, exclude_none=True),
                        principal)

    def add(self, job: dict, kind: str, payload: dict, principal: str = "engine") -> dict:
        record_id, version = identifier("EVAL"), policy_version(job)
        with self.store.transaction() as db:
            db.execute("INSERT INTO evaluation_records VALUES(?,?,?,?,?,?,?,?)", (record_id, job["project_id"],
                       job["job_id"], version, kind, principal, encode(payload), time.time()))
        return {"schema_version": "1", "status": "RECORDED", "record_id": record_id, "job_id": job["job_id"],
                "policy_version": version, "kind": kind}

    # Candidates --------------------------------------------------------------------------------------------
    def propose(self, request: EvaluationProposeInput, principal: str) -> dict:
        project = self.project(request.project_id, principal, operate=True)
        if project.evaluation is None:
            raise FactoryError("INVALID_STATE", "Register holdout cases before proposing a policy")
        if any(p.search(request.policy.prompt_preamble) for p in SECRET_PATTERNS):
            raise FactoryError("INVALID_INPUT", "Remove credential material from the policy")
        if request.policy.version == "baseline":
            raise FactoryError("INVALID_INPUT", "The baseline version name is reserved")
        now = time.time()
        with self.store.transaction() as db:
            row = db.execute("SELECT candidate_id FROM policy_candidates WHERE project_id=? AND version=?",
                             (project.project_id, request.policy.version)).fetchone()
            if row:
                existing = self._candidate(db, row[0])
                if existing["policy"] != request.policy.model_dump(mode="json"):
                    raise FactoryError("IDEMPOTENCY_CONFLICT", "Policy versions are immutable")
                return self.public(existing)
            candidate_id = identifier("CAND")
            db.execute("INSERT INTO policy_candidates VALUES(?,?,?,?,?,?,?,?)", (candidate_id, project.project_id,
                       request.policy.version, encode(request.policy.model_dump(mode="json")), "PROPOSED", "{}", now, now))
            return self.public(self._candidate(db, candidate_id))

    def replay_job(self, request: EvaluationReplayInput, principal: str) -> dict:
        candidate = self.candidate(request.candidate_id)
        project = self.project(candidate["project_id"], principal, operate=True)
        if candidate["status"] == "REPLAYING":
            previous = self.store.job(candidate["result"]["replay_job_id"])
            if previous["status"] not in {"FAILED", "CANCELLED"}:
                return {"schema_version": "1", "status": previous["status"], "candidate_id": candidate["candidate_id"],
                        "job_id": previous["job_id"]}  # One live replay per candidate.
        elif candidate["status"] != "PROPOSED":
            raise FactoryError("INVALID_STATE", f"Candidate is {candidate['status']}")
        baseline = self.control(project.project_id).get("active") or WorkerPolicy(version="baseline").model_dump(mode="json")
        payload = {"candidate_id": candidate["candidate_id"], "candidate": candidate["policy"], "baseline": baseline,
                   "cases": [c.model_dump(mode="json") for c in project.evaluation.holdout],
                   "base_sha": workspace.head(project), "config_digest": digest(project)}
        job = self.store.enqueue(project.project_id, principal, "evaluation", request.request_id, payload)
        self.change(candidate, "REPLAYING", {"replay_job_id": job["job_id"]}, {"PROPOSED", "REPLAYING"})
        return {"schema_version": "1", "status": "QUEUED", "candidate_id": candidate["candidate_id"], "job_id": job["job_id"]}

    def replayed(self, job: dict, outcomes: dict[str, list[dict]]) -> dict:
        baseline, candidate = summarize(outcomes["baseline"]), summarize(outcomes["candidate"])
        passed = {o["case_id"] for o in outcomes["baseline"] if o["passed"]}
        regressions = [o["case_id"] for o in outcomes["candidate"] if o["case_id"] in passed and not o["passed"]]
        replay = {"job_id": job["job_id"], "baseline": baseline, "candidate": candidate, "regressions": regressions,
                  "baseline_version": job["payload"]["baseline"]["version"]}
        record = self.candidate(job["payload"]["candidate_id"])
        if record["result"].get("replay_job_id") != job["job_id"]:
            raise FactoryError("STALE_VERSION", "A newer replay owns this candidate")
        if record["status"] == "EVALUATED" and record["result"].get("replay", {}).get("job_id") == job["job_id"]:
            return record["result"]["replay"]  # Retried after a crash: the outcome is already recorded.
        self.change(record, "EVALUATED", {"replay": replay}, {"REPLAYING"})
        return replay

    def promote(self, request: EvaluationPromoteInput, principal: str) -> dict:
        candidate = self.candidate(request.candidate_id)
        project = self.project(candidate["project_id"], principal, operate=True)
        if request.action == "canary":
            replay = candidate["result"].get("replay")
            if candidate["status"] != "EVALUATED" or not replay:
                raise FactoryError("INVALID_STATE", "Replay the holdout cases before a canary")
            if replay["regressions"] or replay["candidate"]["passed"] < replay["baseline"]["passed"]:
                raise FactoryError("EVALUATION_REGRESSION", "The candidate is worse than the active policy on holdout cases")
            with self.store.transaction() as db:  # Check and start atomically: one canary per project.
                row = db.execute("SELECT value_json FROM runtime_control WHERE key=?", ("policy:" + project.project_id,)).fetchone()
                control = json.loads(row[0]) if row else {"active": None, "canary": None}
                if control.get("canary"):
                    raise FactoryError("INVALID_STATE", "Another canary is already running")
                if self._candidate(db, candidate["candidate_id"])["status"] != "EVALUATED":
                    raise FactoryError("INVALID_STATE", "Candidate changed concurrently")
                control["canary"] = {"candidate_id": candidate["candidate_id"], "policy": candidate["policy"],
                                     "started_at": time.time()}
                db.execute("INSERT INTO runtime_control VALUES(?,?,?) ON CONFLICT(key) DO UPDATE "
                           "SET value_json=excluded.value_json,updated_at=excluded.updated_at",
                           ("policy:" + project.project_id, encode(control), time.time()))
                db.execute("UPDATE policy_candidates SET status='CANARY',result_json=?,updated_at=? WHERE candidate_id=?",
                           (encode({**candidate["result"], "canary_started_by": principal}), time.time(),
                            candidate["candidate_id"]))
            return self.public(self.candidate(candidate["candidate_id"]))
        if candidate["status"] != "CANARY_PASSED":
            raise FactoryError("INVALID_STATE", "Only a passed canary can be activated")
        control = self.control(project.project_id)
        previous = control.get("active")
        self.set_control(project.project_id, {**control, "active": candidate["policy"]})  # Keep any other canary.
        if previous:
            with self.store.transaction() as db:
                db.execute("UPDATE policy_candidates SET status='SUPERSEDED',updated_at=? WHERE project_id=? "
                           "AND version=? AND status='PROMOTED'", (time.time(), project.project_id, previous["version"]))
        return self.public(self.change(candidate, "PROMOTED", {"activated_by": principal,
                                       "previous_version": version_of(previous)}, {"CANARY_PASSED"}))

    def status(self, request: EvaluationStatusInput, principal: str) -> dict:
        self.project(request.project_id, principal)
        if request.candidate_id:
            candidate = self.candidate(request.candidate_id)
            if candidate["project_id"] != request.project_id:
                raise FactoryError("NOT_AUTHORIZED", "Candidate belongs to another project")
            return self.public(candidate)
        with closing(self.store.connect()) as db:
            rows = [row_data(r) for r in db.execute("SELECT * FROM policy_candidates WHERE project_id=? "
                                                    "ORDER BY created_at DESC LIMIT 50", (request.project_id,))]
        control = self.control(request.project_id)
        return {"schema_version": "1", "status": "OK", "active_version": version_of(control.get("active")),
                "canary": control.get("canary"), "candidates": [self.public(r) for r in rows]}

    # Canary ------------------------------------------------------------------------------------------------
    def jobs(self, project_id: str, since: float = 0) -> list[dict]:
        with closing(self.store.connect()) as db:
            return [row_data(r) for r in db.execute("SELECT * FROM jobs WHERE project_id=? AND kind='implement' "
                                                    "AND created_at>=? ORDER BY created_at", (project_id, since))]

    def poll(self, projects: Iterable[Project]) -> None:
        for project in projects:
            control = self.control(project.project_id)
            canary = control.get("canary")
            if not canary or project.evaluation is None:
                continue
            active = version_of(control.get("active"))
            jobs = [j for j in self.jobs(project.project_id, canary["started_at"]) if j["status"] in FINISHED]
            tried = [j for j in jobs if policy_version(j) == canary["policy"]["version"]]
            baseline = [j for j in jobs if policy_version(j) == active]
            quarantined = any(j["status"] == "QUARANTINED" for j in tried)
            if len(tried) < project.evaluation.canary_jobs and not quarantined:
                continue
            rate = sum(j["status"] == "SUCCEEDED" for j in tried) / len(tried)
            # Without baseline data in the window, only a flawless canary passes.
            reference = sum(j["status"] == "SUCCEEDED" for j in baseline) / len(baseline) if baseline else 1.0
            evidence = {"canary": {"canary_rate": rate, "baseline_rate": reference, "canary_jobs": len(tried),
                                   "baseline_jobs": len(baseline), "quarantined": quarantined}}
            candidate = self.candidate(canary["candidate_id"])
            self.set_control(project.project_id, {**control, "canary": None})
            failed = quarantined or rate < reference - project.evaluation.max_regression
            self.change(candidate, "ROLLED_BACK" if failed else "CANARY_PASSED", evidence, {"CANARY"})

    # ROI ---------------------------------------------------------------------------------------------------
    def report(self, request: EvaluationReportInput, principal: str) -> dict:
        self.project(request.project_id, principal)
        jobs = self.jobs(request.project_id)
        with closing(self.store.connect()) as db:
            records = [row_data(r) for r in db.execute("SELECT * FROM evaluation_records WHERE project_id=?",
                                                       (request.project_id,))]
            escaped = {sha for r in db.execute("SELECT result_json FROM incidents WHERE project_id=?", (request.project_id,))
                       for sha in json.loads(r[0]).get("result_shas", [])}
            runs = {r["job_id"]: r["seconds"] for r in db.execute(
                "SELECT job_id,SUM(COALESCE(ended_at,started_at)-started_at) AS seconds FROM runs GROUP BY job_id")}
        policies: dict[str, dict] = {}
        for job in jobs:
            version = policy_version(job)
            entry = policies.setdefault(version, {"jobs": 0, "finished": 0, "succeeded": 0, "rework": 0,
                                                  "human_review_minutes": 0.0, "regression_escapes": 0,
                                                  "worker_wall_seconds": 0.0})
            entry["jobs"] += 1
            entry["finished"] += job["status"] in FINISHED
            entry["succeeded"] += job["status"] == "SUCCEEDED"
            mine = [r for r in records if r["job_id"] == job["job_id"]]
            review = (job["result"].get("final_verification") or {}).get("review", {})
            entry["rework"] += job["status"] == "SUCCEEDED" and (
                review.get("status") == "changes_requested" or any(r["kind"] == "human_fix" for r in mine))
            entry["human_review_minutes"] += sum(r["payload"].get("review_minutes") or 0 for r in mine)
            published = self.store.publication(job["job_id"])
            entry["regression_escapes"] += bool(published and published["result_sha"] in escaped)
            entry["worker_wall_seconds"] += round(runs.get(job["job_id"]) or 0, 3)
        for entry in policies.values():
            entry["success_rate"] = entry["succeeded"] / entry["finished"] if entry["finished"] else None
            entry["rework_rate"] = entry["rework"] / entry["succeeded"] if entry["succeeded"] else None
        return {"schema_version": "1", "status": "OK", "project_id": request.project_id, "policies": policies,
                "note": "Usage is measured worker wall time; subscription quota is not observable."}
