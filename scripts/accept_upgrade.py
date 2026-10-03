"""Local upgrade acceptance: counts before/after, pre-upgrade archive restore, evidence JSON.

Run only while the engine is stopped. The script never deletes state; restore goes to a new directory.
"""

import argparse
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from opsctl import config
from opsctl.install import upgrade
from opsctl.recovery import restore_backup

TABLES = ("projects", "plans", "jobs", "tasks", "runs", "operations", "approvals", "outbox", "artifacts", "publications")


def counts(database: Path) -> dict:
    with closing(sqlite3.connect(f"file:{database.as_posix()}?mode=ro", uri=True)) as db:
        return {"schema": db.execute("PRAGMA user_version").fetchone()[0],
                **{table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in TABLES},
                "integrity": db.execute("PRAGMA integrity_check").fetchone()[0]}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    settings = config.settings(args.config)
    database = settings.state_dir / "state.db"
    before = counts(database)
    started = time.time()
    result = upgrade(args.config)
    after = counts(database)
    evidence = {"started_at": started, "before": before, "upgrade": result, "after": after,
                "counts_preserved": {t: before[t] == after[t] for t in TABLES}}
    if result.get("backup"):
        target = settings.state_dir.parent / f"upgrade-restore-{uuid4().hex}"
        restored = restore_backup(Path(result["backup"]["path"]), target, settings.backup_key_file)
        evidence["pre_upgrade_restore"] = {"state_dir": restored["state_dir"], "dispatch_paused": restored["dispatch_paused"],
                                           "counts": counts(Path(restored["state_dir"]) / "state.db")}
        evidence["pre_upgrade_restore"]["matches_before"] = all(
            evidence["pre_upgrade_restore"]["counts"][t] == before[t] for t in ("schema", *TABLES))
    args.evidence.write_text(json.dumps(evidence, indent=2), encoding="utf-8")
    print(json.dumps({k: evidence[k] for k in ("counts_preserved",)} | {
        "status": result["status"], "from": before["schema"], "to": after["schema"],
        "restore_matches": evidence.get("pre_upgrade_restore", {}).get("matches_before")}, indent=2))


if __name__ == "__main__":
    main()
