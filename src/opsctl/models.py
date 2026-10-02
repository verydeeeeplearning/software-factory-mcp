from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")]
RequestKey = Annotated[str, Field(min_length=1, max_length=160)]
Status = Literal[
    "QUEUED", "RUNNING", "VERIFYING", "SUCCEEDED", "RETRY_WAIT",
    "QUOTA_PAUSED", "BLOCKED", "QUARANTINED", "CANCEL_REQUESTED",
    "CANCELLED", "FAILED",
]
TERMINAL = {"SUCCEEDED", "CANCELLED", "FAILED"}


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


def relative_pattern(value: str) -> str:
    if (not value or "\\" in value or "\x00" in value or ":" in value
            or PurePosixPath(value).is_absolute() or ".." in value.split("/")):
        raise ValueError("Use a repository-relative POSIX path or glob without '..'")
    return value


class Command(StrictModel):
    id: Identifier
    argv: list[str] = Field(min_length=1, max_length=64)
    timeout_seconds: int = Field(default=300, ge=1, le=7200)

    @field_validator("argv")
    @classmethod
    def safe_argv(cls, values: list[str]) -> list[str]:
        if any(not x or "\x00" in x or len(x) > 4096 for x in values):
            raise ValueError("Invalid command argument")
        return values


class Delegation(StrictModel):
    principal: Identifier
    allowed_paths: list[str] = Field(default_factory=list)
    expires_at: datetime
    max_wall_seconds: int = Field(default=1200, ge=30, le=7200)

    @field_validator("allowed_paths")
    @classmethod
    def safe_paths(cls, values: list[str]) -> list[str]:
        return [relative_pattern(x) for x in values]

    @field_validator("expires_at")
    @classmethod
    def aware_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("expires_at must include a timezone")
        return value


class WorkerProfile(StrictModel):
    provider: Literal["codex", "claude"] = "codex"
    executable: str = "codex"
    model: str | None = None
    max_wall_seconds: int = Field(default=1200, ge=10, le=7200)
    max_attempts: int = Field(default=2, ge=1, le=5)
    mode: Literal["native-development", "container"] = "native-development"
    container_image: str | None = None

    @model_validator(mode="after")
    def container_requires_image(self):
        if self.mode == "container" and not self.container_image:
            raise ValueError("container_image is required")
        return self


class GitHubConfig(StrictModel):
    owner: Identifier
    repository: Identifier
    app_id: int = Field(ge=1)
    installation_id: int = Field(ge=1)
    private_key_file: Path
    required_checks: list[str] = Field(default_factory=list)
    plan_approver_ids: list[Annotated[int, Field(ge=1)]] = Field(default_factory=list)
    approval_ttl_seconds: int = Field(default=3600, ge=60, le=86400)


class Project(StrictModel):
    schema_version: Literal["1"] = "1"
    project_id: Identifier
    repository: Path
    base_branch: str = Field(default="main", min_length=1, max_length=160)
    allowed_remote: str | None = None
    allowed_paths: list[str] = Field(min_length=1)
    forbidden_paths: list[str] = Field(default_factory=lambda: [".github/**", ".env*", "deploy/**"])
    read_only_paths: list[str] = Field(default_factory=lambda: ["AGENTS.md", "TESTING.md"])
    read_principals: list[Identifier] = Field(min_length=1)
    delegations: list[Delegation] = Field(default_factory=list)
    test_commands: list[Command] = Field(min_length=1)
    publication_scanner: Command | None = None
    worker: WorkerProfile = Field(default_factory=WorkerProfile)
    github: GitHubConfig | None = None

    @model_validator(mode="after")
    def registered_contract(self):
        names = [command.id for command in self.test_commands]
        if len(names) != len(set(names)):
            raise ValueError("Registered test command IDs must be unique")
        if self.github:
            repo = f"{self.github.owner}/{self.github.repository}"
            if self.allowed_remote not in {f"https://github.com/{repo}.git", f"git@github.com:{repo}.git"}:
                raise ValueError("GitHub registration requires its matching allowed_remote")
        return self

    @field_validator("allowed_paths", "forbidden_paths", "read_only_paths")
    @classmethod
    def safe_paths(cls, values: list[str]) -> list[str]:
        return [relative_pattern(x) for x in values]

    @field_validator("base_branch")
    @classmethod
    def safe_ref(cls, value: str) -> str:
        if value.startswith("-") or any(c in value for c in "\n\r\x00 ~^:?*[\\") or ".." in value:
            raise ValueError("Invalid Git branch")
        return value

    @field_validator("allowed_remote")
    @classmethod
    def remote_without_credentials(cls, value: str | None) -> str | None:
        if value and ("\n" in value or "\x00" in value or value.startswith("-")
                      or ("@" in value and not value.startswith("git@github.com:"))):
            raise ValueError("Remote must not contain credentials")
        return value


class Settings(StrictModel):
    schema_version: Literal["1"] = "1"
    state_dir: Path
    principal: Identifier
    projects: list[Path] = Field(default_factory=list)
    development: bool = False
    socket_path: Path | None = None
    socket_gid: int | None = Field(default=None, ge=0)
    allowed_peer_uids: list[int] = Field(default_factory=list)
    poll_seconds: float = Field(default=1, ge=0.05, le=60)
    backup_dir: Path | None = None
    backup_key_file: Path | None = None

    @model_validator(mode="after")
    def backup_registration(self):
        if (self.backup_dir is None) != (self.backup_key_file is None):
            raise ValueError("Backup directory and key file must be registered together")
        return self


class ClientSettings(StrictModel):
    schema_version: Literal["1"] = "1"
    transport: Literal["unix", "pipe"]
    endpoint: str = Field(min_length=1, max_length=240)
    key_file: Path | None = None

    @model_validator(mode="after")
    def local_endpoint(self):
        if "\x00" in self.endpoint or "\n" in self.endpoint or "\r" in self.endpoint:
            raise ValueError("Invalid local endpoint")
        if self.transport == "pipe":
            import re
            if not re.fullmatch(r"\\\\\.\\pipe\\software-factory-[0-9a-f]{20}", self.endpoint) or self.key_file is None:
                raise ValueError("A local factory pipe and development key file are required")
        elif not self.endpoint.startswith("/") or len(self.endpoint.encode()) > 100 or self.key_file is not None:
            raise ValueError("Unix clients use an absolute socket path and OS peer identity")
        return self


class Criterion(StrictModel):
    id: Identifier
    description: str = Field(min_length=1, max_length=2000)
    command_ids: list[Identifier] = Field(min_length=1)


class PlannedTask(StrictModel):
    task_id: Identifier
    objective: str = Field(min_length=1, max_length=12000)
    allowed_paths: list[str] = Field(min_length=1)
    dependencies: list[Identifier] = Field(default_factory=list)
    test_command_ids: list[Identifier] = Field(min_length=1)

    @field_validator("allowed_paths")
    @classmethod
    def safe_paths(cls, values: list[str]) -> list[str]:
        return [relative_pattern(x) for x in values]


class PlanResult(StrictModel):
    objective: str = Field(min_length=1, max_length=12000)
    risk: Literal["low", "medium", "high"]
    acceptance_criteria: list[Criterion] = Field(min_length=1)
    tasks: list[PlannedTask] = Field(min_length=1, max_length=30)
    questions: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def valid_dependencies(self):
        ids = [t.task_id for t in self.tasks]
        if len(ids) != len(set(ids)):
            raise ValueError("Task IDs must be unique")
        done: set[str] = set()
        pending = list(self.tasks)
        while pending:
            ready = [t for t in pending if set(t.dependencies) <= done]
            if not ready:
                raise ValueError("Unknown or cyclic task dependencies")
            done.update(t.task_id for t in ready)
            pending = [t for t in pending if t not in ready]
        return self


class DoctorInput(StrictModel):
    project_id: Identifier | None = None


class PlanInput(StrictModel):
    project_id: Identifier
    objective: str = Field(min_length=1, max_length=12000)
    request_id: RequestKey


class StartInput(StrictModel):
    plan_id: Identifier
    plan_version: int = Field(ge=1)
    idempotency_key: RequestKey


class StatusInput(StrictModel):
    project_id: Identifier
    job_id: Identifier | None = None
    cursor: int = Field(default=0, ge=0)
    limit: int = Field(default=20, ge=1, le=100)


class EvidenceInput(StrictModel):
    job_id: Identifier
    artifact_id: Identifier | None = None
    cursor: int = Field(default=0, ge=0)


class CancelInput(StrictModel):
    job_id: Identifier
    reason: str = Field(min_length=1, max_length=1000)
    expected_version: int = Field(ge=1)


class ResumeInput(StrictModel):
    job_id: Identifier
    expected_version: int = Field(ge=1)
    idempotency_key: RequestKey


INPUTS = {
    "factory_doctor": DoctorInput, "factory_plan": PlanInput,
    "factory_start": StartInput, "factory_status": StatusInput,
    "factory_evidence": EvidenceInput, "factory_cancel": CancelInput,
    "factory_resume": ResumeInput,
}
