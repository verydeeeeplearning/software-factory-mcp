import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from opsctl.models import Command, Delegation, PlanResult, Project, WorkerProfile
from opsctl.workspace import git


def fixture(root: Path) -> Project:
    repo = root / "source"
    repo.mkdir()
    git(repo, "init", "--initial-branch=main")
    (repo / "example.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (repo / "check.py").write_text("from example import add\nassert add(2, 3) == 5\n", encoding="utf-8")
    git(repo, "add", "--all")
    git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@localhost", "commit", "-m", "fixture")
    return Project(
        project_id="fixture", repository=repo, allowed_paths=["*.py"],
        read_only_paths=["check.py"],
        read_principals=["local-operator"],
        delegations=[Delegation(principal="local-operator", allowed_paths=["*.py"],
                                expires_at=datetime.now(timezone.utc) + timedelta(days=1))],
        test_commands=[Command(id="check", argv=[sys.executable, "check.py"])],
        worker=WorkerProfile(max_wall_seconds=30),
    )


def plan_result() -> PlanResult:
    return PlanResult(
        objective="Fix add", risk="low", questions=[],
        acceptance_criteria=[{"id": "AC-1", "description": "add returns a sum", "command_ids": ["check"]}],
        tasks=[{"task_id": "fix", "objective": "Fix add", "allowed_paths": ["*.py"],
                "dependencies": [], "test_command_ids": ["check"]}],
    )


def save_config(root: Path, project: Project) -> Path:
    project_file = root / "project.yaml"
    project_file.write_text(yaml.safe_dump(project.model_dump(mode="json")), encoding="utf-8")
    config = root / "settings.yaml"
    config.write_text(yaml.safe_dump({"schema_version": "1", "state_dir": str(root / "state"),
        "principal": "local-operator", "projects": [str(project_file)], "development": True,
        "poll_seconds": 0.1}), encoding="utf-8")
    return config
