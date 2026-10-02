CREATE TABLE plan_records (
    plan_id TEXT NOT NULL, plan_version INTEGER NOT NULL,
    issue_number INTEGER NOT NULL, issue_url TEXT NOT NULL,
    PRIMARY KEY(plan_id, plan_version),
    FOREIGN KEY(plan_id, plan_version) REFERENCES plans(plan_id, version)
);
CREATE TABLE publications (
    job_id TEXT PRIMARY KEY REFERENCES jobs(job_id),
    result_json TEXT NOT NULL, updated_at REAL NOT NULL
);
PRAGMA user_version = 3;
