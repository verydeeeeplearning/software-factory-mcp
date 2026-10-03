"""Live coding acceptance on a synthetic repository: real CLI edit, controller commit, independent test.

This exercises the worker adapter, supervisor, private Git workspace, scope check, secret scan and
independent verification with a real model. It does not create Jobs, approvals, pushes or PRs. A quota or
sign-in failure is recorded as BLOCKED; nothing retries or switches provider.
"""

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path
from uuid import uuid4

from opsctl import workspace, worker
from opsctl.errors import FactoryError
from opsctl.evidence import redact, scan_commits
from opsctl.models import Command, Project, WorkerProfile


async def run(provider: str, root: Path) -> dict:
    repo = root / "source"
    repo.mkdir(parents=True)
    workspace.git(repo, "init", "--initial-branch=main")
    (repo / "example.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (repo / "check.py").write_text("from example import add\nassert add(2, 3) == 5\nprint('ok')\n", encoding="utf-8")
    workspace.git(repo, "add", "--all")
    workspace.git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@localhost", "commit", "-m", "fixture")
    profile = WorkerProfile(provider=provider, executable=provider, max_wall_seconds=600)
    project = Project(project_id="live-acceptance", repository=repo, allowed_paths=["example.py"],
                      read_only_paths=["check.py"], read_principals=["local-operator"],
                      test_commands=[Command(id="check", argv=[sys.executable, "check.py"])], worker=profile)
    base = workspace.head(project)
    run_id = "RUN-" + uuid4().hex
    tree = workspace.prepare(project, root / "state", run_id, base)
    prompt = ("Implement only this task: example.py's add() subtracts; make it return the sum. Edit only example.py. "
              "Do not edit check.py. Report completed=true only if the edit is done.\n" + json.dumps(
                  {"repository_context": workspace.context_snapshot(tree, ["*.py"], [])}))
    evidence = {"provider": provider, "base_sha": base, "run_id": run_id, "started_at": time.time()}
    try:
        result, logs = await worker.execute(profile, tree, prompt, worker.ImplementationResult, lambda: False,
                                            lambda identity: None)
        evidence.update(worker_exit_code=logs.get("exit_code"), wall_seconds=logs.get("wall_seconds"),
                        completed=result.completed, summary=redact(result.summary)[:500])
        sha = workspace.commit_result(tree, project.allowed_paths, project.read_only_paths)
        evidence["changed_paths"] = workspace.verify_commit(tree, base, sha, project.allowed_paths, project.read_only_paths)
        evidence["secret_scan"] = scan_commits(tree, base, sha)
        output = await worker.verify_command(project.test_commands[0].argv, tree, 60, "check", lambda: False,
                                             lambda identity: None)
        evidence.update(result_sha=sha, test_exit_code=output["exit_code"], test_error=output["error_code"])
        evidence["status"] = "PASS" if result.completed and sha != base and output["exit_code"] == 0 else "FAIL"
    except FactoryError as exc:
        evidence.update(status="BLOCKED" if exc.code in {"QUOTA_PAUSED", "AUTH_REQUIRED", "FORBIDDEN_ROUTE"} else "FAIL",
                        error_code=exc.code, error=redact(str(exc))[:300])
    evidence["finished_at"] = time.time()
    return evidence


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", choices=["claude", "codex"], required=True)
    parser.add_argument("--root", type=Path, required=True, help="New directory for the synthetic repository")
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    if args.root.exists():
        raise SystemExit("Root must not exist; acceptance never reuses or deletes earlier fixtures")
    evidence = asyncio.run(run(args.provider, args.root.resolve()))
    args.evidence.write_text(json.dumps(evidence, indent=2), encoding="utf-8")
    print(json.dumps({k: evidence.get(k) for k in ("status", "provider", "error_code", "changed_paths",
                                                     "test_exit_code", "wall_seconds")}, indent=2))


if __name__ == "__main__":
    main()
