from datetime import datetime, timezone
from fnmatch import fnmatchcase

from opsctl.config import digest
from opsctl.errors import FactoryError
from opsctl.models import Project


def matches(path: str, patterns: list[str]) -> bool:
    return any(fnmatchcase(path, pattern) or (pattern.endswith("/**") and path == pattern[:-3])
               for pattern in patterns)


def authorize(project: Project, principal: str) -> None:
    if principal not in project.read_principals:
        raise FactoryError("NOT_AUTHORIZED", "Principal cannot access this project")


def validate_plan(project: Project, plan: dict) -> None:
    if plan["config_digest"] != digest(project):
        raise FactoryError("STALE_PLAN", "Project configuration changed; create a new plan")
    result = plan["result"]
    if result["questions"]:
        raise FactoryError("APPROVAL_REQUIRED", "Resolve the plan's open questions before starting")
    commands = {c.id for c in project.test_commands}
    for task in result["tasks"]:
        if not set(task["test_command_ids"]) <= commands:
            raise FactoryError("INVALID_INPUT", "Plan includes an unregistered test command")
        for pattern in task["allowed_paths"]:
            # Glob containment is not safely inferred; broadening requires a new registered policy.
            if pattern not in project.allowed_paths:
                raise FactoryError("APPROVAL_REQUIRED", "Task scope is outside the registered project scope")
    for criterion in result["acceptance_criteria"]:
        if not set(criterion["command_ids"]) <= commands:
            raise FactoryError("INVALID_INPUT", "Criterion includes an unregistered test command")
    executed = {name for task in result["tasks"] for name in task["test_command_ids"]}
    required = {name for item in result["acceptance_criteria"] for name in item["command_ids"]}
    if not required <= executed:
        raise FactoryError("INVALID_INPUT", "Plan does not execute all acceptance-criterion commands")


def delegated(project: Project, principal: str, plan: dict) -> bool:
    if plan["result"]["risk"] != "low":
        return False
    paths = {p for task in plan["result"]["tasks"] for p in task["allowed_paths"]}
    now = datetime.now(timezone.utc)
    return any(
        d.principal == principal and d.expires_at > now
        and paths <= set(d.allowed_paths)
        and project.worker.max_wall_seconds <= d.max_wall_seconds
        for d in project.delegations
    )
