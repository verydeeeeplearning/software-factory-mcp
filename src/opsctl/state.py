import json
import sqlite3
import time
from contextlib import closing, contextmanager
from importlib.resources import files
from pathlib import Path
from typing import Any, Iterator
from uuid import uuid4

from opsctl.config import digest
from opsctl.errors import FactoryError
from opsctl.models import PlanResult, Project, TERMINAL

TRANSITIONS = {
    "QUEUED": {"RUNNING", "CANCELLED", "BLOCKED"},
    "RUNNING": {"VERIFYING", "SUCCEEDED", "RETRY_WAIT", "QUOTA_PAUSED", "BLOCKED",
                "QUARANTINED", "CANCEL_REQUESTED", "FAILED"},
    "VERIFYING": {"SUCCEEDED", "QUEUED", "BLOCKED", "QUARANTINED", "CANCEL_REQUESTED", "FAILED"},
    "RETRY_WAIT": {"QUEUED", "RUNNING", "CANCELLED", "BLOCKED"},
    "QUOTA_PAUSED": {"QUEUED", "CANCELLED"},
    "BLOCKED": {"QUEUED", "CANCELLED"},
    "QUARANTINED": {"CANCELLED"},
    "CANCEL_REQUESTED": {"CANCELLED", "BLOCKED"},
}


def identifier(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex}"


def encode(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def row_data(row: sqlite3.Row) -> dict:
    result = dict(row)
    for key in list(result):
        if key.endswith("_json"):
            result[key[:-5]] = json.loads(result.pop(key))
    return result


class Store:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1):
                raise FactoryError("SCHEMA_MISMATCH", "Database requires a different package version")
            if version == 0:
                schema = files("opsctl").joinpath("migrations/001_initial.sql").read_text(encoding="utf-8")
                db.executescript("BEGIN IMMEDIATE;\n" + schema + "\nCOMMIT;")

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=5000")
        return db

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        db = self.connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def register(self, project: Project) -> None:
        with self.transaction() as db:
            db.execute(
                "INSERT INTO projects VALUES(?,?,?,?) ON CONFLICT(project_id) DO UPDATE "
                "SET config_digest=excluded.config_digest, config_json=excluded.config_json",
                (project.project_id, digest(project), project.model_dump_json(), time.time()),
            )

    @staticmethod
    def _job(db: sqlite3.Connection, job_id: str) -> dict:
        row = db.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        if row is None:
            raise FactoryError("NOT_FOUND", "Job was not found")
        return row_data(row)

    @staticmethod
    def _event(db: sqlite3.Connection, job: dict, kind: str, payload: dict) -> None:
        db.execute(
            "INSERT INTO outbox(job_id,project_id,principal,kind,payload_json,created_at) VALUES(?,?,?,?,?,?)",
            (job["job_id"], job["project_id"], job["principal"], kind, encode(payload), time.time()),
        )

    def job(self, job_id: str) -> dict:
        with closing(self.connect()) as db:
            result = self._job(db, job_id)
            result["runs"] = [row_data(x) for x in db.execute(
                "SELECT * FROM runs WHERE job_id=? ORDER BY generation", (job_id,))]
            result["tasks"] = [row_data(x) for x in db.execute(
                "SELECT * FROM tasks WHERE job_id=? ORDER BY rowid", (job_id,))]
            return result

    def jobs(self, project_id: str, limit: int = 20) -> list[dict]:
        with closing(self.connect()) as db:
            return [row_data(x) for x in db.execute(
                "SELECT * FROM jobs WHERE project_id=? ORDER BY created_at DESC LIMIT ?",
                (project_id, limit),
            )]

    def enqueue(self, project_id: str, principal: str, kind: str, request_key: str,
                payload: dict, *, plan_id: str | None = None, plan_version: int | None = None) -> dict:
        method = f"enqueue:{kind}"
        hashed = digest(payload)
        now = time.time()
        with self.transaction() as db:
            existing = db.execute(
                "SELECT * FROM operations WHERE project_id=? AND principal=? AND method=? AND request_key=?",
                (project_id, principal, method, request_key),
            ).fetchone()
            if existing:
                if existing["payload_digest"] != hashed:
                    raise FactoryError("IDEMPOTENCY_CONFLICT", "Request key was used with different input")
                return self._job(db, existing["job_id"])
            if kind == "implement":
                existing_job = db.execute(
                    "SELECT job_id FROM jobs WHERE plan_id=? AND plan_version=? AND kind='implement'",
                    (plan_id, plan_version),
                ).fetchone()
                if existing_job:
                    job_id = existing_job[0]
                else:
                    job_id = None
            else:
                job_id = None
            if job_id is None:
                job_id = identifier("JOB")
                db.execute(
                    "INSERT INTO jobs(job_id,project_id,principal,kind,status,payload_json,plan_id,"
                    "plan_version,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (job_id, project_id, principal, kind, "QUEUED", encode(payload), plan_id, plan_version, now, now),
                )
                if kind == "implement":
                    for task in payload["plan"]["tasks"]:
                        db.execute("INSERT INTO tasks(task_id,job_id,name,payload_json) VALUES(?,?,?,?)",
                                   (identifier("TASK"), job_id, task["task_id"], encode(task)))
                self._event(db, self._job(db, job_id), "QUEUED", {})
            db.execute(
                "INSERT INTO operations(operation_id,project_id,principal,method,request_key,payload_digest,"
                "job_id,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (identifier("OP"), project_id, principal, method, request_key, hashed, job_id, "DONE", now, now),
            )
            return self._job(db, job_id)

    def save_plan(self, job_id: str, generation: int, result: PlanResult,
                  base_sha: str, config_digest: str) -> dict:
        with self.transaction() as db:
            job = self._job(db, job_id)
            self._fence(db, job, generation)
            plan_id = identifier("PLAN")
            payload_digest = digest({"result": result.model_dump(mode="json"),
                                     "base_sha": base_sha, "config_digest": config_digest})
            db.execute("INSERT INTO plans VALUES(?,?,?,?,?,?,?,?)",
                       (plan_id, 1, job["project_id"], base_sha, config_digest, payload_digest,
                        result.model_dump_json(), time.time()))
            return {"plan_id": plan_id, "plan_version": 1, "payload_digest": payload_digest}

    def plan(self, plan_id: str, version: int) -> dict:
        with closing(self.connect()) as db:
            row = db.execute("SELECT * FROM plans WHERE plan_id=? AND version=?", (plan_id, version)).fetchone()
            if row is None:
                raise FactoryError("NOT_FOUND", "Plan was not found")
            return row_data(row)

    @staticmethod
    def _fence(db: sqlite3.Connection, job: dict, generation: int) -> None:
        lease = db.execute("SELECT lease_until FROM runs WHERE job_id=? AND generation=?",
                           (job["job_id"], generation)).fetchone()
        if (job["generation"] != generation or job["status"] not in {"RUNNING", "VERIFYING"}
                or lease is None or lease[0] <= time.time()):
            raise FactoryError("STALE_LEASE", "Run no longer owns this job")

    def claim(self, owner: str, lease_seconds: float, max_attempts: dict[str, int]) -> dict | None:
        now = time.time()
        with self.transaction() as db:
            row = db.execute(
                "SELECT * FROM jobs WHERE status='QUEUED' OR (status='RETRY_WAIT' AND retry_after<=?) "
                "ORDER BY created_at LIMIT 1", (now,),
            ).fetchone()
            if row is None:
                return None
            job = row_data(row)
            task = None
            if job["kind"] == "implement":
                tasks = [row_data(x) for x in db.execute("SELECT * FROM tasks WHERE job_id=? ORDER BY rowid", (job["job_id"],))]
                done = {x["name"] for x in tasks if x["status"] == "SUCCEEDED"}
                ready = [x for x in tasks if x["status"] != "SUCCEEDED" and set(x["payload"]["dependencies"]) <= done]
                if not ready:
                    raise FactoryError("INVALID_STATE", "No runnable task remains")
                task = ready[0]
                attempts = db.execute("SELECT COUNT(*) FROM runs WHERE task_id=?", (task["task_id"],)).fetchone()[0]
            else:
                attempts = job["attempts"]
            if attempts >= max_attempts.get(job["project_id"], 2):
                self._change(db, job, "FAILED", {"error_code": "ATTEMPT_LIMIT"})
                return None
            if task:
                db.execute("UPDATE tasks SET status='RUNNING' WHERE task_id=?", (task["task_id"],))
            generation = job["generation"] + 1
            run_id = identifier("RUN")
            db.execute("UPDATE jobs SET status='RUNNING',version=version+1,attempts=attempts+1,"
                       "generation=?,updated_at=? WHERE job_id=?", (generation, now, job["job_id"]))
            db.execute("INSERT INTO runs(run_id,job_id,task_id,attempt,generation,owner,lease_until,started_at) "
                       "VALUES(?,?,?,?,?,?,?,?)",
                       (run_id, job["job_id"], task["task_id"] if task else None,
                        attempts + 1, generation, owner, now + lease_seconds, now))
            result = self._job(db, job["job_id"])
            result.update(run_id=run_id, task=task)
            self._event(db, result, "RUNNING", {"run_id": run_id})
            return result

    def heartbeat(self, job_id: str, generation: int, lease_seconds: float) -> None:
        with self.transaction() as db:
            job = self._job(db, job_id)
            self._fence(db, job, generation)
            db.execute("UPDATE runs SET lease_until=? WHERE job_id=? AND generation=? AND ended_at IS NULL",
                       (time.time() + lease_seconds, job_id, generation))

    def process(self, run_id: str, identity: dict) -> None:
        with self.transaction() as db:
            db.execute("UPDATE runs SET process_json=? WHERE run_id=? AND ended_at IS NULL", (encode(identity), run_id))

    @staticmethod
    def _change(db: sqlite3.Connection, job: dict, status: str, result: dict) -> dict:
        if status not in TRANSITIONS.get(job["status"], set()):
            raise FactoryError("INVALID_STATE", f"Cannot transition {job['status']} to {status}")
        merged = {**job["result"], **result}
        db.execute("UPDATE jobs SET status=?,result_json=?,version=version+1,updated_at=? WHERE job_id=?",
                   (status, encode(merged), time.time(), job["job_id"]))
        updated = Store._job(db, job["job_id"])
        Store._event(db, updated, status, {"summary": merged.get("summary", "")})
        return updated

    def change(self, job_id: str, status: str, result: dict | None = None,
               *, generation: int | None = None, expected_version: int | None = None) -> dict:
        with self.transaction() as db:
            job = self._job(db, job_id)
            if expected_version is not None and expected_version != job["version"]:
                raise FactoryError("STALE_VERSION", "Job state version has changed")
            if generation is not None:
                self._fence(db, job, generation)
            return self._change(db, job, status, result or {})

    def finish_run(self, run_id: str, result: dict) -> None:
        with self.transaction() as db:
            db.execute("UPDATE runs SET result_json=?,ended_at=? WHERE run_id=? AND ended_at IS NULL",
                       (encode(result), time.time(), run_id))

    def task_done(self, task_id: str, job_id: str, generation: int, result: dict) -> bool:
        with self.transaction() as db:
            self._fence(db, self._job(db, job_id), generation)
            db.execute("UPDATE tasks SET status='SUCCEEDED',result_json=? WHERE task_id=? AND job_id=?",
                       (encode(result), task_id, job_id))
            return db.execute("SELECT COUNT(*) FROM tasks WHERE job_id=? AND status!='SUCCEEDED'", (job_id,)).fetchone()[0] == 0

    def cancel(self, job_id: str, version: int, reason: str) -> dict:
        with self.transaction() as db:
            job = self._job(db, job_id)
            if job["version"] != version:
                raise FactoryError("STALE_VERSION", "Job state version has changed")
            if job["status"] in TERMINAL or job["status"] == "CANCEL_REQUESTED":
                return job
            running = job["status"] in {"RUNNING", "VERIFYING"}
            db.execute("UPDATE jobs SET cancel_reason=? WHERE job_id=?", (reason, job_id))
            return self._change(db, job, "CANCEL_REQUESTED" if running else "CANCELLED", {})

    def resume(self, job_id: str, version: int, request_key: str, principal: str, max_attempts: int) -> dict:
        with self.transaction() as db:
            job = self._job(db, job_id)
            payload_digest = digest({"job_id": job_id, "expected_version": version})
            existing = db.execute("SELECT * FROM operations WHERE project_id=? AND principal=? AND method='resume' AND request_key=?",
                                  (job["project_id"], principal, request_key)).fetchone()
            if existing:
                if existing["payload_digest"] != payload_digest:
                    raise FactoryError("IDEMPOTENCY_CONFLICT", "Resume key conflicts with previous input")
                return job
            if version != job["version"]:
                raise FactoryError("STALE_VERSION", "Job state version has changed")
            latest = db.execute("SELECT task_id,attempt FROM runs WHERE job_id=? ORDER BY generation DESC LIMIT 1", (job_id,)).fetchone()
            attempts = latest["attempt"] if latest else job["attempts"]
            if attempts >= max_attempts:
                raise FactoryError("ATTEMPT_LIMIT", "Run attempt limit is exhausted")
            if job["status"] not in {"BLOCKED", "QUOTA_PAUSED", "RETRY_WAIT"}:
                raise FactoryError("INVALID_STATE", "This job cannot be resumed")
            result = self._change(db, job, "QUEUED", {"summary": "Resume accepted"})
            now = time.time()
            db.execute("INSERT INTO operations(operation_id,project_id,principal,method,request_key,payload_digest,"
                       "job_id,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (identifier("OP"), job["project_id"], principal, "resume", request_key,
                        payload_digest, job_id, "DONE", now, now))
            return result

    def events(self, project_id: str, principal: str, cursor: int, limit: int = 20) -> list[dict]:
        with closing(self.connect()) as db:
            return [row_data(x) for x in db.execute(
                "SELECT * FROM outbox WHERE project_id=? AND principal=? AND event_id>? ORDER BY event_id LIMIT ?",
                (project_id, principal, cursor, limit))]

    def artifact(self, job_id: str, relative_path: str, checksum: str, size: int,
                 kind: str, run_id: str | None = None) -> str:
        artifact_id = identifier("ART")
        with self.transaction() as db:
            db.execute("INSERT INTO artifacts VALUES(?,?,?,?,?,?,?,?)",
                       (artifact_id, job_id, run_id, relative_path, checksum, size, kind, time.time()))
        return artifact_id

    def artifacts(self, job_id: str) -> list[dict]:
        with closing(self.connect()) as db:
            return [row_data(x) for x in db.execute("SELECT * FROM artifacts WHERE job_id=? ORDER BY created_at", (job_id,))]

    def backup(self, destination: Path) -> None:
        with closing(self.connect()) as source, closing(sqlite3.connect(destination)) as target:
            source.backup(target)

    def retry(self, job_id: str, generation: int, delay: float, result: dict) -> dict:
        with self.transaction() as db:
            job = self._job(db, job_id)
            self._fence(db, job, generation)
            updated = self._change(db, job, "RETRY_WAIT", result)
            db.execute("UPDATE jobs SET retry_after=? WHERE job_id=?", (time.time() + delay, job_id))
            return updated

    def unfinished(self) -> list[dict]:
        with closing(self.connect()) as db:
            return [row_data(x) for x in db.execute("SELECT * FROM jobs WHERE status IN ('RUNNING','VERIFYING','CANCEL_REQUESTED')")]
