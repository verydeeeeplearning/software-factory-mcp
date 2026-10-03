"""Incident intake and regression-first triage (M5).

Evidence is scrubbed before storage: credential material is refused outright and customer identifiers are
redacted. Stable fingerprints deduplicate repeated failures. Triage only creates a plan; the fix still goes
through approval, verification and a Draft PR, and nothing is merged automatically.
"""

import hashlib
import re
import time
from contextlib import closing
from typing import Callable

from opsctl import workspace
from opsctl.config import digest
from opsctl.errors import FactoryError
from opsctl.evidence import SECRET_PATTERNS
from opsctl.models import (
    IncidentIngestInput,
    IncidentStatusInput,
    IncidentTriageInput,
    Project,
)
from opsctl.state import Store, encode, identifier, row_data

CUSTOMER_DATA = (
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[REDACTED-EMAIL]"),
    (re.compile(r"\b(?:\d[ -]?){13,19}\b"), "[REDACTED-NUMBER]"),
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b"), "[REDACTED-IP]"),
    (re.compile(r"\+?\d[\d ().-]{7,}\d"), "[REDACTED-PHONE]"),
)
SIGNAL = re.compile(r"(?i)error|exception|assert|fail|traceback|panic|fatal")
EVIDENCE_CODES = {"REPRODUCTION_NOT_CONFIRMED", "REGRESSION_TEST_MISSING"}


def scrub(text: str) -> tuple[str, int]:
    count = 0
    for pattern, replacement in CUSTOMER_DATA:
        text, found = pattern.subn(replacement, text)
        count += found
    return text, count


def fingerprint(text: str) -> str:
    """Hash the failure signature, ignoring paths, numbers and addresses that vary between occurrences."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    signal = [line for line in lines if SIGNAL.search(line)][:8] or lines[:8]
    normalized = []
    for line in signal:
        line = line.lower()
        line = re.sub(r"(?:[a-z]:)?(?:[\\/]+[^\\/\s\"']+)+[\\/]+([^\\/\s\"']+)", r"\1", line)
        line = re.sub(r"0x[0-9a-f]+|\b[0-9a-f]{7,}\b", "<hex>", line)
        line = re.sub(r"\d+", "<n>", line)
        normalized.append(re.sub(r"\s+", " ", line))
    return hashlib.sha256(("\n".join(normalized)).encode()).hexdigest()


class Incidents:
    def __init__(self, store: Store, project: Callable[..., Project]):
        self.store, self.project = store, project

    def _get(self, db, incident_id: str) -> dict:
        row = db.execute("SELECT * FROM incidents WHERE incident_id=?", (incident_id,)).fetchone()
        if row is None:
            raise FactoryError("NOT_FOUND", "Incident was not found")
        return row_data(row)

    def record(self, project_id: str, source: str, title: str, excerpt: str,
               result_sha: str | None = None, reference: str | None = None) -> dict:
        if any(p.search(title) or p.search(excerpt) or (reference and p.search(reference)) for p in SECRET_PATTERNS):
            raise FactoryError("INVALID_INPUT", "Remove credential material; incident evidence was not stored")
        if reference:
            reference = scrub(reference.split("?", 1)[0].split("#", 1)[0])[0]
        title, title_hits = scrub(title)
        excerpt, excerpt_hits = scrub(excerpt)
        # CI signatures come from the failed check names; logs and traces from their error lines.
        key, now = fingerprint(title if source == "ci" else excerpt), time.time()
        redacted = title_hits + excerpt_hits
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM incidents WHERE project_id=? AND fingerprint=?", (project_id, key)).fetchone()
            if row:
                incident = row_data(row)
                incident_id = incident["incident_id"]
                db.execute("UPDATE incidents SET occurrences=occurrences+1,last_seen=?,result_json=? WHERE incident_id=?",
                           (now, encode(self._observe(incident["result"], now, result_sha, reference, redacted)), incident_id))
            else:
                incident_id = identifier("INC")
                db.execute("INSERT INTO incidents(incident_id,project_id,fingerprint,source,title,excerpt,status,"
                           "first_seen,last_seen,result_json) VALUES(?,?,?,?,?,?,?,?,?,?)",
                           (incident_id, project_id, key, source, title, excerpt[:16384], "OPEN", now, now,
                            encode(self._observe({}, now, result_sha, reference, redacted))))
            return self.public(self._get(db, incident_id))

    @staticmethod
    def _observe(result: dict, now: float, result_sha: str | None, reference: str | None, redacted: int) -> dict:
        # ponytail: bounded recent history (100 times, 20 SHAs/references) for baselines; widen if analysis needs it.
        return {**result, "seen_at": (result.get("seen_at", []) + [now])[-100:],
                "result_shas": list(dict.fromkeys(result.get("result_shas", []) + ([result_sha] if result_sha else [])))[-20:],
                "references": list(dict.fromkeys(result.get("references", []) + ([reference] if reference else [])))[-20:],
                "customer_data_redacted": result.get("customer_data_redacted", 0) + redacted}

    def public(self, incident: dict) -> dict:
        result = incident["result"]
        day = time.time() - 86400
        status, job_id = self.derived(incident)
        return {"schema_version": "1", "incident_id": incident["incident_id"], "project_id": incident["project_id"],
                "status": status, "source": incident["source"], "title": incident["title"], "excerpt": incident["excerpt"],
                "fingerprint": incident["fingerprint"], "occurrences": incident["occurrences"],
                "baseline": {"first_seen": incident["first_seen"], "last_seen": incident["last_seen"],
                             "last_24h": sum(1 for t in result.get("seen_at", []) if t >= day)},
                "result_shas": result.get("result_shas", []), "references": result.get("references", []),
                "customer_data_redacted": result.get("customer_data_redacted", 0),
                "plan_job_id": incident["plan_job_id"], "implementation_job_id": job_id}

    def derived(self, incident: dict) -> tuple[str, str | None]:
        """Incident progress follows its linked Jobs instead of a second, drifting state machine."""
        if not incident["plan_job_id"]:
            return incident["status"], None
        plan = self.store.job(incident["plan_job_id"])["result"].get("plan_result")
        job = self.store.implementation(plan["plan_id"], plan["plan_version"]) if plan else None
        if job is None:
            return "TRIAGED", None
        if job["status"] == "SUCCEEDED":
            return "FIX_PROPOSED", job["job_id"]
        if job["result"].get("error_code") in EVIDENCE_CODES:
            return "NEEDS_EVIDENCE", job["job_id"]
        return "IN_PROGRESS", job["job_id"]

    def ingest(self, request: IncidentIngestInput, principal: str) -> dict:
        self.project(request.project_id, principal, operate=True)
        return self.record(request.project_id, request.source, request.title, request.excerpt,
                           request.result_sha, request.reference)

    def triage(self, request: IncidentTriageInput, principal: str) -> dict:
        with closing(self.store.connect()) as db:
            incident = self._get(db, request.incident_id)
        project = self.project(incident["project_id"], principal, operate=True)
        if project.incidents is None:
            raise FactoryError("INVALID_STATE", "Register an incident regression command before triage")
        if incident["plan_job_id"]:
            return self.public(incident)
        policy = project.incidents
        objective = (f"Incident {incident['incident_id']}: {incident['title']}\n"
                     "Regression-first fix. First add or extend a regression test under "
                     f"{', '.join(policy.test_paths)} that fails on the current base because of this incident, then fix "
                     f"the code so it passes. Acceptance criteria must include the registered command "
                     f"{policy.regression_command_id}. Redacted evidence:\n{incident['excerpt'][:4000]}")
        payload = {"objective": objective, "base_sha": workspace.head(project), "config_digest": digest(project),
                   "incident_id": incident["incident_id"]}
        job = self.store.enqueue(project.project_id, principal, "plan", request.request_id, payload)
        with self.store.transaction() as db:
            db.execute("UPDATE incidents SET plan_job_id=COALESCE(plan_job_id,?),status='TRIAGED' WHERE incident_id=?",
                       (job["job_id"], incident["incident_id"]))
            return {**self.public(self._get(db, incident["incident_id"])), "job_id": job["job_id"]}

    def status(self, request: IncidentStatusInput, principal: str) -> dict:
        self.project(request.project_id, principal)
        with closing(self.store.connect()) as db:
            if request.incident_id:
                incident = self._get(db, request.incident_id)
                if incident["project_id"] != request.project_id:
                    raise FactoryError("NOT_AUTHORIZED", "Incident belongs to another project")
                return self.public(incident)
            rows = [row_data(r) for r in db.execute("SELECT * FROM incidents WHERE project_id=? ORDER BY last_seen DESC "
                                                    "LIMIT ?", (request.project_id, request.limit))]
        return {"schema_version": "1", "status": "OK", "incidents": [self.public(r) for r in rows]}

    def start_requirements(self, project: Project, plan: dict) -> dict | None:
        """Incident plans must gate on the regression command; returns the manifest entry for the Job."""
        origin = self.store.plan_job(plan["plan_id"])
        incident_id = origin["payload"].get("incident_id") if origin else None
        if not incident_id:
            return None
        if project.incidents is None:
            raise FactoryError("STALE_PLAN", "Incident policy was removed; create a new plan")
        command = project.incidents.regression_command_id
        criteria = {c for item in plan["result"]["acceptance_criteria"] for c in item["command_ids"]}
        if command not in criteria:
            raise FactoryError("INVALID_INPUT", "Incident plans must include the regression command in acceptance criteria")
        return {"incident_id": incident_id, "regression_command_id": command,
                "test_paths": project.incidents.test_paths}
