"""Create an isolated, synthetic repository for real local Hermes/Codex acceptance."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from opsctl.cli import register
from opsctl.models import Command, Delegation, Project, WorkerProfile
from opsctl.workspace import git


def create(root: Path) -> Path:
    repo = root / "demo-source"
    if repo.exists():
        raise SystemExit("Demo already exists; preserve its evidence and use a new directory")
    repo.mkdir(parents=True)
    git(repo, "init", "--initial-branch=main")
    (repo / "example.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (repo / "check.py").write_text("from example import add\nassert add(2, 3) == 5\n", encoding="utf-8")
    git(repo, "add", "--all")
    git(repo, "-c", "user.name=Factory Demo", "-c", "user.email=demo@localhost", "commit", "-m", "Synthetic regression fixture")
    profile = Project(project_id="demo", repository=repo.resolve(), allowed_paths=["*.py"],
        read_only_paths=["check.py"],
        read_principals=["local-operator"],
        delegations=[Delegation(principal="local-operator", allowed_paths=["*.py"],
            expires_at=datetime.now(timezone.utc) + timedelta(days=1), max_wall_seconds=180)],
        test_commands=[Command(id="check", argv=[sys.executable, "check.py"], timeout_seconds=30)],
        worker=WorkerProfile(max_wall_seconds=180))
    project_file = root / "demo.yaml"
    project_file.write_text(yaml.safe_dump(profile.model_dump(mode="json"), sort_keys=False), encoding="utf-8")
    register(root / "settings.yaml", project_file)
    print("Registered synthetic demo; restart engine before querying it.")
    return project_file


if __name__ == "__main__":
    create(Path(".factory").resolve())
