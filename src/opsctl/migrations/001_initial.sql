CREATE TABLE IF NOT EXISTS projects (
    project_id TEXT PRIMARY KEY, config_digest TEXT NOT NULL,
    config_json TEXT NOT NULL, registered_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS plans (
    plan_id TEXT NOT NULL, version INTEGER NOT NULL,
    project_id TEXT NOT NULL REFERENCES projects(project_id),
    base_sha TEXT NOT NULL, config_digest TEXT NOT NULL,
    payload_digest TEXT NOT NULL, result_json TEXT NOT NULL,
    created_at REAL NOT NULL, PRIMARY KEY(plan_id, version)
);
CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(project_id),
    principal TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1, payload_json TEXT NOT NULL,
    result_json TEXT NOT NULL DEFAULT '{}', plan_id TEXT, plan_version INTEGER,
    attempts INTEGER NOT NULL DEFAULT 0, generation INTEGER NOT NULL DEFAULT 0,
    retry_after REAL, cancel_reason TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS one_implementation_per_plan
    ON jobs(plan_id, plan_version) WHERE kind = 'implement';
CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(job_id),
    name TEXT NOT NULL, payload_json TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'QUEUED',
    result_json TEXT NOT NULL DEFAULT '{}', UNIQUE(job_id, name)
);
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(job_id),
    task_id TEXT REFERENCES tasks(task_id), attempt INTEGER NOT NULL,
    generation INTEGER NOT NULL, owner TEXT NOT NULL, lease_until REAL NOT NULL,
    started_at REAL NOT NULL, ended_at REAL, process_json TEXT NOT NULL DEFAULT '{}',
    result_json TEXT NOT NULL DEFAULT '{}', UNIQUE(job_id, generation)
);
CREATE TABLE IF NOT EXISTS operations (
    operation_id TEXT PRIMARY KEY, project_id TEXT NOT NULL,
    principal TEXT NOT NULL, method TEXT NOT NULL, request_key TEXT NOT NULL,
    payload_digest TEXT NOT NULL, job_id TEXT REFERENCES jobs(job_id),
    status TEXT NOT NULL DEFAULT 'PENDING', result_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL, updated_at REAL NOT NULL,
    UNIQUE(project_id, principal, method, request_key)
);
CREATE TABLE IF NOT EXISTS approvals (
    approval_id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, plan_version INTEGER NOT NULL,
    actor_id TEXT NOT NULL, role TEXT NOT NULL, payload_digest TEXT NOT NULL,
    expires_at REAL NOT NULL, source_ref TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS outbox (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL REFERENCES jobs(job_id),
    project_id TEXT NOT NULL, principal TEXT NOT NULL, kind TEXT NOT NULL,
    payload_json TEXT NOT NULL, created_at REAL NOT NULL,
    delivered_at REAL, attempts INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS artifacts (
    artifact_id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(job_id),
    run_id TEXT REFERENCES runs(run_id), relative_path TEXT NOT NULL UNIQUE,
    checksum TEXT NOT NULL, size INTEGER NOT NULL, kind TEXT NOT NULL,
    created_at REAL NOT NULL
);
PRAGMA user_version = 1;

