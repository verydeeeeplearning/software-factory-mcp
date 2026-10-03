import json
import sqlite3
import time
from contextlib import closing, contextmanager
from importlib.resources import files
from pathlib import Path
from typing import Any, Callable, Iterator
from uuid import uuid4

from opsctl.config import digest
from opsctl.errors import FactoryError
from opsctl.models import TERMINAL, PlanResult, Project
from opsctl.policy import conflicts

MIGRATIONS = ("001_initial.sql", "002_runtime_control.sql", "003_shared_records.sql",
              "004_notifications.sql", "005_council_and_scopes.sql", "006_releases.sql",
              "007_incidents.sql", "008_evaluation.sql")
SCHEMA_VERSION = len(MIGRATIONS)

TRANSITIONS = {
    "QUEUED": {"RUNNING", "CANCELLED", "BLOCKED", "FAILED"},
    "RUNNING": {"VERIFYING", "SUCCEEDED", "RETRY_WAIT", "QUOTA_PAUSED", "BLOCKED",
                "QUARANTINED", "CANCEL_REQUESTED", "FAILED"},
    "VERIFYING": {"SUCCEEDED", "QUEUED", "RETRY_WAIT", "QUOTA_PAUSED", "BLOCKED", "QUARANTINED", "CANCEL_REQUESTED", "FAILED"},
    "RETRY_WAIT": {"QUEUED", "RUNNING", "CANCELLED", "BLOCKED", "FAILED"},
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
            deadline = time.monotonic() + 5
            while True:
                try:
                    db.execute("PRAGMA journal_mode=WAL").fetchone()
                    break
                except sqlite3.OperationalError as exc:
                    # SQLite's journal-mode transition can return BUSY without invoking busy_timeout.
                    if (getattr(exc, "sqlite_errorcode", 0) & 0xff) not in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
                        raise
                    if time.monotonic() >= deadline:
                        raise FactoryError("DATABASE_BUSY", "Database startup is busy", retryable=True) from exc
                    time.sleep(0.05)
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if not 0 <= version <= SCHEMA_VERSION:
                raise FactoryError("SCHEMA_MISMATCH", "Database requires a different package version")
            for target, name in enumerate(MIGRATIONS, start=1):
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version >= target:
                    continue
                before = path.with_name(path.name + f".before-v{target}")
                if version and not before.exists():
                    with closing(sqlite3.connect(before)) as snapshot:
                        db.backup(snapshot)
                schema = files("opsctl").joinpath("migrations/" + name).read_text(encoding="utf-8")
                db.execute("BEGIN IMMEDIATE")
                try:
                    # Recheck under the write lock: another process may already have migrated.
                    if db.execute("PRAGMA user_version").fetchone()[0] < target:
                        statement = ""
                        for line in schema.splitlines(keepends=True):
                            statement += line
                            if sqlite3.complete_statement(statement):
                                db.execute(statement)
                                statement = ""
                        if statement.strip():
                            raise FactoryError("SCHEMA_MISMATCH", "Migration has an incomplete SQL statement")
                    db.commit()
                except BaseException:
                    db.rollback()
                    raise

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
            saved = job["result"].get("plan_result")
            if saved:
                if saved["payload_digest"] != payload_digest:
                    raise FactoryError("EVIDENCE_MISMATCH", "A saved immutable plan cannot be replaced")
                return {k: saved[k] for k in ("plan_id", "plan_version", "payload_digest")}
            db.execute("INSERT INTO plans VALUES(?,?,?,?,?,?,?,?)",
                       (plan_id, 1, job["project_id"], base_sha, config_digest, payload_digest,
                        result.model_dump_json(), time.time()))
            reference = {"plan_id": plan_id, "plan_version": 1, "payload_digest": payload_digest}
            merged = {**job["result"], "plan_result": {**reference, **result.model_dump(mode="json")}}
            db.execute("UPDATE jobs SET result_json=? WHERE job_id=?", (encode(merged), job_id))
            return reference

    def plan(self, plan_id: str, version: int) -> dict:
        with closing(self.connect()) as db:
            row = db.execute("SELECT * FROM plans WHERE plan_id=? AND version=?", (plan_id, version)).fetchone()
            if row is None:
                raise FactoryError("NOT_FOUND", "Plan was not found")
            return row_data(row)

    def plan_job(self, plan_id: str) -> dict | None:
        with closing(self.connect()) as db:
            row = db.execute("SELECT * FROM jobs WHERE kind='plan' AND json_extract(result_json,'$.plan_result.plan_id')=?",
                             (plan_id,)).fetchone()
            return row_data(row) if row else None

    def implementation(self, plan_id: str, version: int) -> dict | None:
        with closing(self.connect()) as db:
            row = db.execute("SELECT * FROM jobs WHERE plan_id=? AND plan_version=? AND kind='implement'",
                             (plan_id, version)).fetchone()
            return row_data(row) if row else None

    def has_implementation(self, plan_id: str, version: int) -> bool:
        with closing(self.connect()) as db:
            return db.execute("SELECT 1 FROM jobs WHERE plan_id=? AND plan_version=? AND kind='implement'",
                              (plan_id, version)).fetchone() is not None

    @staticmethod
    def _fence(db: sqlite3.Connection, job: dict, generation: int) -> None:
        lease = db.execute("SELECT lease_until,ended_at FROM runs WHERE job_id=? AND generation=?",
                           (job["job_id"], generation)).fetchone()
        if (job["generation"] != generation or job["status"] not in {"RUNNING", "VERIFYING"}
                or lease is None or lease[0] <= time.time() or lease[1] is not None):
            raise FactoryError("STALE_LEASE", "Run no longer owns this job")

    def claim(self, owner: str, lease_seconds: float, max_attempts: dict[str, int],
              scope: Callable[[dict, dict | None], list[dict]] | None = None) -> dict | None:
        """Claim the oldest runnable Job whose lock scope does not conflict with any open Run."""
        now = time.time()
        with self.transaction() as db:
            if json.loads(db.execute("SELECT value_json FROM runtime_control WHERE key='dispatch_paused'").fetchone()[0]):
                return None
            # dispatch() only claims after every unowned open Run is confirmed stopped, so locks come from
            # Runs of Jobs that are still executing; a stopped Run of a BLOCKED/QUEUED Job holds nothing.
            held = [(row[0], json.loads(row[1])) for row in db.execute(
                "SELECT r.job_id,r.scope_json FROM runs r JOIN jobs j USING(job_id) WHERE r.ended_at IS NULL "
                "AND j.status IN ('RUNNING','VERIFYING','CANCEL_REQUESTED')")]
            # ponytail: the oldest 50 runnable Jobs are considered per claim; widen if queues grow.
            rows = db.execute(
                "SELECT * FROM jobs WHERE status='QUEUED' OR (status='RETRY_WAIT' AND retry_after<=?) "
                "ORDER BY created_at LIMIT 50", (now,),
            ).fetchall()
            for row in rows:
                job = row_data(row)
                task, attempts = self._next_task(db, job)
                if attempts >= max_attempts.get(job["project_id"], 2):
                    self._change(db, job, "FAILED", {"error_code": "ATTEMPT_LIMIT"})
                    continue
                wanted = scope(job, task) if scope else []
                if any(owner_job != job["job_id"] and conflicts(wanted, other) for owner_job, other in held):
                    continue
                db.execute("UPDATE runs SET ended_at=?,result_json=? WHERE job_id=? AND ended_at IS NULL",
                           (now, encode({"error_code": "SUPERSEDED"}), job["job_id"]))
                if task:
                    db.execute("UPDATE tasks SET status='RUNNING' WHERE task_id=?", (task["task_id"],))
                generation = job["generation"] + 1
                run_id = identifier("RUN")
                db.execute("UPDATE jobs SET status='RUNNING',version=version+1,attempts=attempts+1,"
                           "generation=?,updated_at=? WHERE job_id=?", (generation, now, job["job_id"]))
                db.execute("INSERT INTO runs(run_id,job_id,task_id,attempt,generation,owner,lease_until,started_at,"
                           "scope_json) VALUES(?,?,?,?,?,?,?,?,?)",
                           (run_id, job["job_id"], task["task_id"] if task else None,
                            attempts + 1, generation, owner, now + lease_seconds, now, encode(wanted)))
                result = self._job(db, job["job_id"])
                result.update(run_id=run_id, task=task)
                self._event(db, result, "RUNNING", {"run_id": run_id})
                return result
            return None

    @staticmethod
    def _next_task(db: sqlite3.Connection, job: dict) -> tuple[dict | None, int]:
        if job["kind"] != "implement":
            return None, job["attempts"]
        tasks = [row_data(x) for x in db.execute("SELECT * FROM tasks WHERE job_id=? ORDER BY rowid", (job["job_id"],))]
        done = {x["name"] for x in tasks if x["status"] == "SUCCEEDED"}
        ready = [x for x in tasks if x["status"] != "SUCCEEDED" and set(x["payload"]["dependencies"]) <= done]
        if ready:
            task = ready[0]
            return task, db.execute("SELECT COUNT(*) FROM runs WHERE task_id=?", (task["task_id"],)).fetchone()[0]
        if any(x["status"] != "SUCCEEDED" for x in tasks):
            raise FactoryError("INVALID_STATE", "No runnable task remains")
        return None, db.execute("SELECT COUNT(*) FROM runs WHERE job_id=? AND task_id IS NULL", (job["job_id"],)).fetchone()[0]

    def heartbeat(self, job_id: str, generation: int, lease_seconds: float) -> None:
        with self.transaction() as db:
            job = self._job(db, job_id)
            self._fence(db, job, generation)
            db.execute("UPDATE runs SET lease_until=? WHERE job_id=? AND generation=? AND ended_at IS NULL",
                       (time.time() + lease_seconds, job_id, generation))

    def process(self, run_id: str, identity: dict) -> None:
        with self.transaction() as db:
            db.execute("UPDATE runs SET process_json=? WHERE run_id=? AND ended_at IS NULL", (encode(identity), run_id))

    def open_runs(self) -> list[dict]:
        with closing(self.connect()) as db:
            return [row_data(row) for row in db.execute("SELECT * FROM runs WHERE ended_at IS NULL ORDER BY started_at")]

    def reattach(self, job_id: str, run_id: str, owner: str, version: int, lease_seconds: float) -> dict:
        with self.transaction() as db:
            job = self._job(db, job_id)
            run = db.execute("SELECT * FROM runs WHERE run_id=? AND job_id=? AND ended_at IS NULL", (run_id, job_id)).fetchone()
            if (job["version"] != version or job["status"] not in {"RUNNING", "VERIFYING", "CANCEL_REQUESTED"}
                    or run is None or run["generation"] != job["generation"]):
                raise FactoryError("STALE_VERSION", "Run ownership changed before reconnection")
            generation = job["generation"] + 1
            db.execute("UPDATE jobs SET generation=?,version=version+1,updated_at=? WHERE job_id=?",
                       (generation, time.time(), job_id))
            db.execute("UPDATE runs SET generation=?,owner=?,lease_until=? WHERE run_id=?",
                       (generation, owner, time.time() + lease_seconds, run_id))
            task = db.execute("SELECT * FROM tasks WHERE task_id=?", (run["task_id"],)).fetchone() if run["task_id"] else None
            result = self._job(db, job_id)
            result.update(run_id=run_id, task=row_data(task) if task and task["status"] != "SUCCEEDED" else None,
                          reconnected=True, task_checkpointed=bool(task and task["status"] == "SUCCEEDED"))
            self._event(db, result, "RECONNECTED", {"run_id": run_id, "previous_generation": run["generation"], "generation": generation})
            return result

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

    def task_done(self, task_id: str, job_id: str, generation: int, result: dict, checkpoint: dict) -> bool:
        with self.transaction() as db:
            job = self._job(db, job_id)
            self._fence(db, job, generation)
            db.execute("UPDATE tasks SET status='SUCCEEDED',result_json=? WHERE task_id=? AND job_id=?",
                       (encode(result), task_id, job_id))
            db.execute("UPDATE jobs SET result_json=?,version=version+1,updated_at=? WHERE job_id=?",
                       (encode({**job["result"], **checkpoint}), time.time(), job_id))
            return db.execute("SELECT COUNT(*) FROM tasks WHERE job_id=? AND status!='SUCCEEDED'", (job_id,)).fetchone()[0] == 0

    def verification_done(self, job_id: str, generation: int, evidence: dict, artifact_ref: str) -> dict:
        with self.transaction() as db:
            job = self._job(db, job_id)
            self._fence(db, job, generation)
            if (evidence["result_sha"] != job["result"].get("checkpoint_sha")
                    or db.execute("SELECT 1 FROM tasks WHERE job_id=? AND status!='SUCCEEDED'", (job_id,)).fetchone()):
                raise FactoryError("EVIDENCE_MISMATCH", "Final verification differs from the checkpoint")
            result = {**job["result"], "final_verification": evidence, "evidence_ref": artifact_ref}
            db.execute("UPDATE jobs SET result_json=?,version=version+1,updated_at=? WHERE job_id=?",
                       (encode(result), time.time(), job_id))
            return self._job(db, job_id)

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
            _, attempts = self._next_task(db, job)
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

    def events(self, project_id: str, principal: str | None, cursor: int, limit: int = 20) -> list[dict]:
        """Project events after a cursor; ``principal=None`` returns every authorized reader's view."""
        with closing(self.connect()) as db:
            return [row_data(x) for x in db.execute(
                "SELECT * FROM outbox WHERE project_id=? AND (? IS NULL OR principal=?) AND event_id>? "
                "ORDER BY event_id LIMIT ?", (project_id, principal, principal, cursor, limit))]

    def sync_recipient(self, recipient_id: str, config_digest: str) -> None:
        # A newly registered recipient starts after existing history; it never replays old events.
        with self.transaction() as db:
            start = db.execute("SELECT COALESCE(MAX(event_id),0) FROM outbox").fetchone()[0]
            db.execute("INSERT INTO notification_recipients VALUES(?,?,?,?) ON CONFLICT(recipient_id) "
                       "DO UPDATE SET config_digest=excluded.config_digest,start_event_id=excluded.start_event_id "
                       "WHERE notification_recipients.config_digest!=excluded.config_digest",
                       (recipient_id, config_digest, start, time.time()))

    def due_deliveries(self, recipient_id: str, principal: str, project_ids: list[str],
                       kinds: list[str], limit: int = 20) -> list[dict]:
        marks = ",".join("?" * len(project_ids))
        kind_marks = ",".join("?" * len(kinds))
        with closing(self.connect()) as db:
            start = db.execute("SELECT start_event_id FROM notification_recipients WHERE recipient_id=?",
                               (recipient_id,)).fetchone()
            if start is None:
                return []
            return [row_data(x) for x in db.execute(
                "SELECT o.*,COALESCE(d.attempts,0) AS delivery_attempts FROM outbox o LEFT JOIN deliveries d "
                "ON d.event_id=o.event_id AND d.recipient_id=? WHERE o.event_id>? AND o.principal=? "
                f"AND o.project_id IN ({marks}) AND o.kind IN ({kind_marks}) "
                "AND (d.status IS NULL OR (d.status='RETRY' AND d.next_attempt_at<=?)) ORDER BY o.event_id LIMIT ?",
                (recipient_id, start[0], principal, *project_ids, *kinds, time.time(), limit))]

    def record_delivery(self, event_id: int, recipient_id: str, error_code: str | None,
                        *, permanent: bool, max_attempts: int) -> None:
        now = time.time()
        with self.transaction() as db:
            row = db.execute("SELECT attempts,status FROM deliveries WHERE event_id=? AND recipient_id=?",
                             (event_id, recipient_id)).fetchone()
            if row and row["status"] in {"DELIVERED", "FAILED"}:
                return
            attempts = (row["attempts"] if row else 0) + 1
            status = ("DELIVERED" if error_code is None else
                      "FAILED" if permanent or attempts >= max_attempts else "RETRY")
            db.execute("INSERT INTO deliveries VALUES(?,?,?,?,?,?,?) ON CONFLICT(event_id,recipient_id) DO UPDATE "
                       "SET status=excluded.status,attempts=excluded.attempts,next_attempt_at=excluded.next_attempt_at,"
                       "delivered_at=excluded.delivered_at,error_code=excluded.error_code",
                       (event_id, recipient_id, status, attempts, now + min(3600, 30 * 2 ** (attempts - 1)),
                        now if status == "DELIVERED" else None, error_code))
            db.execute("UPDATE outbox SET attempts=attempts+1,delivered_at=COALESCE(delivered_at,?) WHERE event_id=?",
                       (now if status == "DELIVERED" else None, event_id))

    def deliveries(self, event_ids: list[int]) -> dict[int, list[dict]]:
        result: dict[int, list[dict]] = {}
        with closing(self.connect()) as db:
            for start in range(0, len(event_ids), 500):
                chunk = event_ids[start:start + 500]
                for row in db.execute(f"SELECT event_id,recipient_id,status,attempts FROM deliveries WHERE event_id IN "
                                      f"({','.join('?' * len(chunk))}) ORDER BY recipient_id", chunk):
                    result.setdefault(row["event_id"], []).append(
                        {"recipient_id": row["recipient_id"], "status": row["status"], "attempts": row["attempts"]})
        return result

    def delivery_health(self, recipient_id: str) -> dict:
        with closing(self.connect()) as db:
            counts = dict(db.execute("SELECT status,COUNT(*) FROM deliveries WHERE recipient_id=? GROUP BY status",
                                     (recipient_id,)).fetchall())
        return {"delivered": counts.get("DELIVERED", 0), "pending": counts.get("RETRY", 0), "failed": counts.get("FAILED", 0)}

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

    def projects_with_open_jobs(self) -> set[str]:
        marks = ",".join("?" * len(TERMINAL))
        with closing(self.connect()) as db:
            rows = db.execute(f"SELECT DISTINCT project_id FROM jobs WHERE status NOT IN ({marks})", sorted(TERMINAL))
            return {row[0] for row in rows}

    def pause_dispatch(self, paused: bool) -> None:
        self.set_runtime("dispatch_paused", paused)

    def runtime(self, key: str):
        with closing(self.connect()) as db:
            row = db.execute("SELECT value_json FROM runtime_control WHERE key=?", (key,)).fetchone()
            return json.loads(row[0]) if row else None

    def set_runtime(self, key: str, value) -> None:
        with self.transaction() as db:
            db.execute("INSERT INTO runtime_control VALUES(?,?,?) ON CONFLICT(key) DO UPDATE "
                       "SET value_json=excluded.value_json,updated_at=excluded.updated_at",
                       (key, encode(value), time.time()))

    def dispatch_paused(self) -> bool:
        return self.runtime("dispatch_paused")

    def fence(self, job_id: str, generation: int) -> None:
        with self.transaction() as db:
            if json.loads(db.execute("SELECT value_json FROM runtime_control WHERE key='dispatch_paused'").fetchone()[0]):
                raise FactoryError("CANCELLED", "Dispatch is paused")
            self._fence(db, self._job(db, job_id), generation)

    def record_plan_issue(self, job_id: str, generation: int, plan_id: str, version: int, issue: dict) -> None:
        with self.transaction() as db:
            self._fence(db, self._job(db, job_id), generation)
            db.execute("INSERT OR IGNORE INTO plan_records VALUES(?,?,?,?)",
                       (plan_id, version, issue["number"], issue["html_url"]))

    def plan_issue(self, plan_id: str, version: int) -> dict | None:
        with closing(self.connect()) as db:
            row = db.execute("SELECT * FROM plan_records WHERE plan_id=? AND plan_version=?", (plan_id, version)).fetchone()
            return dict(row) if row else None

    def record_approvals(self, plan: dict, approvals: list[dict]) -> None:
        """Replace the plan's observed decisions with the latest authenticated observation."""
        with self.transaction() as db:
            db.execute("DELETE FROM approvals WHERE plan_id=? AND plan_version=?", (plan["plan_id"], plan["version"]))
            now = time.time()
            for approval in approvals:
                db.execute("INSERT INTO approvals(approval_id,plan_id,plan_version,actor_id,role,payload_digest,"
                           "expires_at,source_ref,created_at,decision,decided_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)", (
                    identifier("APPROVAL"), plan["plan_id"], plan["version"], str(approval["actor_id"]),
                    "plan-operator", plan["payload_digest"], approval["expires_at"], approval["source_ref"], now,
                    approval.get("decision", "approve"), approval.get("decided_at", now)))

    def plan_decisions(self, plan: dict) -> list[dict]:
        """Decisions from an observation in the last minute, bound to the plan's exact digest."""
        with closing(self.connect()) as db:
            return [{"actor_id": int(row["actor_id"]), "decision": row["decision"], "decided_at": row["decided_at"],
                     "expires_at": row["expires_at"]} for row in db.execute(
                "SELECT * FROM approvals WHERE plan_id=? AND plan_version=? AND payload_digest=? AND created_at>?",
                (plan["plan_id"], plan["version"], plan["payload_digest"], time.time() - 60))]

    def shared_plans(self) -> list[dict]:
        with closing(self.connect()) as db:
            return [row_data(row) for row in db.execute(
                "SELECT p.*,r.issue_number FROM plans p JOIN plan_records r "
                "ON p.plan_id=r.plan_id AND p.version=r.plan_version "
                "WHERE NOT EXISTS(SELECT 1 FROM jobs j WHERE j.plan_id=p.plan_id "
                "AND j.plan_version=p.version AND j.kind='implement') ORDER BY p.created_at DESC LIMIT 100")]

    def plan_approved(self, plan: dict) -> bool:
        with closing(self.connect()) as db:
            return db.execute("SELECT 1 FROM approvals WHERE plan_id=? AND plan_version=? AND decision='approve' "
                "AND payload_digest=? AND expires_at>? AND created_at>? LIMIT 1",
                (plan["plan_id"], plan["version"], plan["payload_digest"], time.time(), time.time() - 60)).fetchone() is not None

    def publication(self, job_id: str) -> dict | None:
        with closing(self.connect()) as db:
            row = db.execute("SELECT result_json FROM publications WHERE job_id=?", (job_id,)).fetchone()
            return json.loads(row[0]) if row else None

    def record_publication(self, job_id: str, generation: int, result: dict) -> None:
        with self.transaction() as db:
            self._fence(db, self._job(db, job_id), generation)
            db.execute("INSERT INTO publications VALUES(?,?,?) ON CONFLICT(job_id) DO NOTHING",
                       (job_id, encode(result), time.time()))
            stored = json.loads(db.execute("SELECT result_json FROM publications WHERE job_id=?", (job_id,)).fetchone()[0])
            if any(stored.get(k) != result.get(k) for k in ("result_sha", "pr_number", "pr_url")):
                raise FactoryError("EVIDENCE_MISMATCH", "Publication record differs from the verified result")

    def external_intent(self, job_id: str, generation: int, kind: str, payload: dict) -> dict:
        if kind not in {"push", "pr"}:
            raise FactoryError("INVALID_INPUT", "Unknown external operation")
        with self.transaction() as db:
            job = self._job(db, job_id)
            self._fence(db, job, generation)
            if json.loads(db.execute("SELECT value_json FROM runtime_control WHERE key='dispatch_paused'").fetchone()[0]):
                raise FactoryError("CANCELLED", "Dispatch is paused")
            method = "external:" + kind
            hashed = digest(payload)
            row = db.execute("SELECT * FROM operations WHERE project_id=? AND principal=? AND method=? AND request_key=?",
                             (job["project_id"], job["principal"], method, job_id)).fetchone()
            if row:
                if row["payload_digest"] != hashed:
                    raise FactoryError("EVIDENCE_MISMATCH", "External operation intent changed")
                return row_data(row)
            operation_id = identifier("OP")
            now = time.time()
            db.execute("INSERT INTO operations VALUES(?,?,?,?,?,?,?,?,?,?,?)", (
                operation_id, job["project_id"], job["principal"], method, job_id, hashed, job_id, "PENDING",
                encode({"intent": payload}), now, now))
            self._event(db, job, "EXTERNAL_INTENT", {"operation_id": operation_id, "kind": kind})
            return row_data(db.execute("SELECT * FROM operations WHERE operation_id=?", (operation_id,)).fetchone())

    def external_observed(self, operation_id: str, observation: dict) -> None:
        # No lease fence here: an already-created remote result must survive cancellation/ownership changes.
        with self.transaction() as db:
            row = db.execute("SELECT * FROM operations WHERE operation_id=? AND method IN ('external:push','external:pr')", (operation_id,)).fetchone()
            if row is None:
                raise FactoryError("NOT_FOUND", "External operation intent is missing")
            operation = row_data(row)
            intent = operation["result"]["intent"]
            expected_keys = {"branch", "result_sha"} | ({"pr_number", "pr_url"} if operation["method"] == "external:pr" else set())
            if set(observation) != expected_keys:
                raise FactoryError("EVIDENCE_MISMATCH", "Unexpected remote observation fields")
            if (observation.get("result_sha") != intent["result_sha"]
                    or observation.get("branch") != intent["branch"]):
                raise FactoryError("EVIDENCE_MISMATCH", "Remote observation differs from its intent")
            if operation["method"] == "external:pr" and (type(observation["pr_number"]) is not int
                    or observation["pr_number"] <= 0
                    or observation["pr_url"] != intent["remote"].removesuffix(".git") + "/pull/" + str(observation["pr_number"])):
                raise FactoryError("EVIDENCE_MISMATCH", "Remote PR reference differs from its repository")
            previous = operation["result"].get("observation")
            if previous:
                if previous != observation:
                    raise FactoryError("EVIDENCE_MISMATCH", "Remote observation changed")
                return
            result = {"intent": intent, "observation": observation}
            db.execute("UPDATE operations SET status='DONE',result_json=?,updated_at=? WHERE operation_id=?",
                       (encode(result), time.time(), operation_id))
            job = self._job(db, operation["job_id"])
            self._event(db, job, "EXTERNAL_OBSERVED", {"operation_id": operation_id, **observation})
            if operation["method"] == "external:pr":
                published = {**observation, "secret_scan": intent["secret_scan"], "ci": {
                    "status": "unknown", "reason": "CI has not been observed", "result_sha": intent["result_sha"]}}
                db.execute("INSERT INTO publications VALUES(?,?,?) ON CONFLICT(job_id) DO NOTHING",
                           (job["job_id"], encode(published), time.time()))
                saved = json.loads(db.execute("SELECT result_json FROM publications WHERE job_id=?", (job["job_id"],)).fetchone()[0])
                if any(saved.get(key) != observation[key] for key in ("result_sha", "pr_number", "pr_url")):
                    raise FactoryError("EVIDENCE_MISMATCH", "PR observation conflicts with the saved publication")

    def external_operations(self, job_id: str) -> list[dict]:
        with closing(self.connect()) as db:
            return [row_data(row) for row in db.execute("SELECT * FROM operations WHERE job_id=? "
                "AND method IN ('external:push','external:pr') ORDER BY created_at", (job_id,))]

    def pending_external(self, before: float) -> list[dict]:
        with closing(self.connect()) as db:
            return [row_data(row) for row in db.execute("SELECT * FROM operations WHERE status='PENDING' "
                "AND method IN ('external:push','external:pr') AND updated_at<? ORDER BY created_at LIMIT 100", (before,))]

    def external_checked(self, operation_id: str) -> None:
        with self.transaction() as db:
            db.execute("UPDATE operations SET updated_at=? WHERE operation_id=?", (time.time(), operation_id))

    def pending_ci(self, before: float) -> list[dict]:
        with closing(self.connect()) as db:
            rows = db.execute("SELECT p.*,j.project_id FROM publications p JOIN jobs j USING(job_id) WHERE p.updated_at<?", (before,))
            return [record for row in rows if (record := row_data(row))["result"]["ci"]["status"] == "pending"
                    or record["result"]["ci"].get("reason") == "CI has not been observed"]

    def update_ci(self, job_id: str, result_sha: str, ci: dict) -> None:
        with self.transaction() as db:
            row = db.execute("SELECT result_json FROM publications WHERE job_id=?", (job_id,)).fetchone()
            if row is None or ci.get("result_sha") != result_sha:
                raise FactoryError("EVIDENCE_MISMATCH", "CI update does not match the published commit")
            result = json.loads(row[0])
            if result["result_sha"] != result_sha:
                raise FactoryError("EVIDENCE_MISMATCH", "CI update does not match the published commit")
            result["ci"] = ci
            db.execute("UPDATE publications SET result_json=?,updated_at=? WHERE job_id=?", (encode(result), time.time(), job_id))
