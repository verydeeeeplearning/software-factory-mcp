CREATE TABLE evaluation_records (
    record_id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(project_id),
    job_id TEXT NOT NULL REFERENCES jobs(job_id), policy_version TEXT NOT NULL, kind TEXT NOT NULL,
    principal TEXT NOT NULL, payload_json TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE TABLE policy_candidates (
    candidate_id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(project_id),
    version TEXT NOT NULL, policy_json TEXT NOT NULL, status TEXT NOT NULL,
    result_json TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL, updated_at REAL NOT NULL,
    UNIQUE(project_id, version)
);
PRAGMA user_version = 8;
