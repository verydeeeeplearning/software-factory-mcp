from datetime import datetime, timezone
from fnmatch import fnmatchcase

from opsctl.config import digest
from opsctl.errors import FactoryError
from opsctl.models import Project


def matches(path: str, patterns: list[str]) -> bool:
    return any(fnmatchcase(path, pattern) or (pattern.endswith("/**") and path == pattern[:-3])
               for pattern in patterns)


def authorize(project: Project, principal: str, *, operate: bool = False) -> None:
    if principal not in project.read_principals:
        raise FactoryError("NOT_AUTHORIZED", "Principal cannot access this project")
    if operate and project.operate_principals is not None and principal not in project.operate_principals:
        raise FactoryError("NOT_AUTHORIZED", "Principal can read but not operate this project")


def _static_prefix(pattern: str) -> str:
    for index, char in enumerate(pattern):
        if char in "*?[":
            return pattern[:index]
    return pattern


def overlaps(left: list[str], right: list[str]) -> bool:
    """Conservative glob intersection: unsure cases count as overlapping and therefore serialize."""
    for a in left:
        for b in right:
            pa, pb = _static_prefix(a), _static_prefix(b)
            if pa.startswith(pb) or pb.startswith(pa) or matches(a, [b]) or matches(b, [a]):
                return True
    return False


def scope(project: Project, task: dict | None, command_ids: set[str]) -> list[dict]:
    """Locks a Run holds: edited paths, the shared-contract lock, and exclusive verification resources."""
    items = []
    if task:
        items += [{"kind": "path", "project": project.project_id, "pattern": p} for p in task["allowed_paths"]]
        if project.contract_paths and overlaps(task["allowed_paths"], project.contract_paths):
            items.append({"kind": "contract", "project": project.project_id})
    items += [{"kind": "resource", "key": f"{project.project_id}:{c.id}"}
              for c in project.test_commands if c.exclusive and c.id in command_ids]
    return items


def conflicts(left: list[dict], right: list[dict]) -> bool:
    for a in left:
        for b in right:
            if a["kind"] != b["kind"]:
                continue
            if a["kind"] == "resource" and a["key"] == b["key"]:
                return True
            if a["kind"] == "contract" and a["project"] == b["project"]:
                return True
            if a["kind"] == "path" and a["project"] == b["project"] and overlaps([a["pattern"]], [b["pattern"]]):
                return True
    return False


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
