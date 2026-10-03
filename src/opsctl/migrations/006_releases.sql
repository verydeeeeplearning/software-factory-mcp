CREATE TABLE releases (
    release_id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(project_id),
    job_id TEXT NOT NULL REFERENCES jobs(job_id), environment TEXT NOT NULL,
    result_sha TEXT NOT NULL, artifact_digest TEXT NOT NULL, release_digest TEXT NOT NULL,
    status TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1, requested_by TEXT NOT NULL,
    request_key TEXT NOT NULL, payload_digest TEXT NOT NULL, rollback_of TEXT REFERENCES releases(release_id),
    result_json TEXT NOT NULL DEFAULT '{}', expires_at REAL NOT NULL,
    created_at REAL NOT NULL, updated_at REAL NOT NULL,
    UNIQUE(project_id, requested_by, request_key)
);
CREATE TABLE release_decisions (
    release_id TEXT NOT NULL REFERENCES releases(release_id), actor_id INTEGER NOT NULL,
    decision TEXT NOT NULL, decided_at REAL NOT NULL, expires_at REAL NOT NULL,
    source_ref TEXT NOT NULL, observed_at REAL NOT NULL
);
PRAGMA user_version = 6;
