from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Annotated, ClassVar, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_serializer,
    model_validator,
)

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
    # Fields added after release are omitted at their default so existing config digests stay valid.
    omit_defaults: ClassVar[frozenset[str]] = frozenset()

    @model_serializer(mode="wrap")
    def _omit_new_defaults(self, handler):
        data = handler(self)
        for name in self.omit_defaults:
            if name in data and getattr(self, name) == type(self).model_fields[name].get_default(call_default_factory=True):
                del data[name]
        return data


def relative_pattern(value: str) -> str:
    if (not value or "\\" in value or "\x00" in value or ":" in value
            or PurePosixPath(value).is_absolute() or ".." in value.split("/")):
        raise ValueError("Use a repository-relative POSIX path or glob without '..'")
    return value


class Command(StrictModel):
    omit_defaults = frozenset({"exclusive"})
    id: Identifier
    argv: list[str] = Field(min_length=1, max_length=64)
    timeout_seconds: int = Field(default=300, ge=1, le=7200)
    exclusive: bool = False  # Heavy or shared-resource commands never run in two Runs at once.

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


Role = Literal["operator", "engineering", "product", "infra-security"]
Risk = Literal["low", "medium", "high"]


def aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("Timestamps must include a timezone")
    return value


class QuorumRule(StrictModel):
    role: Role
    count: int = Field(default=1, ge=1, le=5)


class ApprovalPolicy(StrictModel):
    """An immutable, versioned Council rule: distinct people must fill every role slot."""
    version: int = Field(ge=1)
    rules: list[QuorumRule] = Field(min_length=1, max_length=5)
    expires_at: datetime
    risks: list[Risk] = Field(default_factory=lambda: ["low", "medium", "high"], min_length=1)

    @field_validator("expires_at")
    @classmethod
    def aware_expiry(cls, value: datetime) -> datetime:
        return aware(value)


def safe_branch(value: str) -> str:
    if value.startswith("-") or any(c in value for c in "\n\r\x00 ~^:?*[\\") or ".." in value:
        raise ValueError("Invalid Git branch")
    return value


class ReleaseEnvironment(StrictModel):
    """A deployment target: one registered protected workflow, a role quorum and post-deploy observation."""
    name: Identifier
    workflow: str = Field(pattern=r"^\.github/workflows/[A-Za-z0-9_.-]+\.ya?ml$")
    workflow_ref: str = Field(default="main", min_length=1, max_length=160)
    approval_policy: ApprovalPolicy
    enabled: bool = False  # Enabled only after the release-gate acceptance evidence exists.
    requires: Identifier | None = None
    observation_seconds: int = Field(default=600, ge=0, le=86400)
    health_command: Command | None = None
    request_ttl_seconds: int = Field(default=86400, ge=60, le=604800)
    dispatch_timeout_seconds: int = Field(default=600, ge=60, le=86400)

    @field_validator("workflow_ref")
    @classmethod
    def safe_ref(cls, value: str) -> str:
        return safe_branch(value)

    @model_validator(mode="after")
    def production_needs_two_roles(self):
        if self.name == "production":
            slots = sum(rule.count for rule in self.approval_policy.rules)
            if slots < 2 or len({rule.role for rule in self.approval_policy.rules}) < 2:
                raise ValueError("Production requires at least two approvers in two different roles")
        return self


class ReleaseConfig(StrictModel):
    environments: list[ReleaseEnvironment] = Field(min_length=1, max_length=10)

    @model_validator(mode="after")
    def known_prerequisites(self):
        names = [e.name for e in self.environments]
        if len(names) != len(set(names)) or any(e.requires and e.requires not in names for e in self.environments):
            raise ValueError("Environment names must be unique and prerequisites registered")
        return self


class IncidentConfig(StrictModel):
    """Regression-first policy: the registered command must fail on base with only the new tests applied."""
    regression_command_id: Identifier
    test_paths: list[str] = Field(min_length=1)

    @field_validator("test_paths")
    @classmethod
    def safe_paths(cls, values: list[str]) -> list[str]:
        return [relative_pattern(x) for x in values]


class WorkerPolicy(StrictModel):
    """A versioned worker behaviour (prompt preamble and model) that evaluation can compare and promote."""
    version: Identifier
    prompt_preamble: str = Field(default="", max_length=4000)
    model: str | None = Field(default=None, max_length=100)


class HoldoutCase(StrictModel):
    case_id: Identifier
    objective: str = Field(min_length=1, max_length=4000)
    base_sha: str = Field(pattern=r"^[0-9a-f]{40,64}$")
    allowed_paths: list[str] = Field(min_length=1)
    test_command_ids: list[Identifier] = Field(min_length=1)

    @field_validator("allowed_paths")
    @classmethod
    def safe_paths(cls, values: list[str]) -> list[str]:
        return [relative_pattern(x) for x in values]


class EvaluationConfig(StrictModel):
    holdout: list[HoldoutCase] = Field(min_length=1, max_length=20)
    canary_fraction: float = Field(default=0.2, gt=0, le=1)
    canary_jobs: int = Field(default=5, ge=1, le=50)
    max_regression: float = Field(default=0.0, ge=0, le=1)


class AutonomyPolicy(StrictModel):
    # Level 0 ends at a verified Draft PR. Higher levels (such as automatic merge) need their own ADR first.
    level: Literal[0] = 0
    human_merge_required: bool = False  # The repository's own rules reserve merging for people.


class Project(StrictModel):
    omit_defaults = frozenset({"operate_principals", "contract_paths", "approval_policy", "reviewer", "release",
                               "incidents", "evaluation", "autonomy"})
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
    operate_principals: list[Identifier] | None = None  # None: every reader may also plan/start/cancel.
    contract_paths: list[str] = Field(default_factory=list)  # Shared contracts are edited by one Run at a time.
    approval_policy: ApprovalPolicy | None = None
    reviewer: WorkerProfile | None = None
    release: ReleaseConfig | None = None
    incidents: IncidentConfig | None = None
    evaluation: EvaluationConfig | None = None
    autonomy: AutonomyPolicy = Field(default_factory=AutonomyPolicy)

    @model_validator(mode="after")
    def registered_contract(self):
        names = [command.id for command in self.test_commands]
        if len(names) != len(set(names)):
            raise ValueError("Registered test command IDs must be unique")
        if self.operate_principals is not None and not set(self.operate_principals) <= set(self.read_principals):
            raise ValueError("Operating principals must also be readers")
        if self.reviewer and self.reviewer.provider == self.worker.provider:
            raise ValueError("The final reviewer must use a different provider than the implementer")
        if self.release and not self.github:
            raise ValueError("Releases require the registered GitHub repository")
        if self.incidents and self.incidents.regression_command_id not in names:
            raise ValueError("The incident regression command must be a registered test command")
        if self.evaluation and any(not set(c.test_command_ids) <= set(names) for c in self.evaluation.holdout):
            raise ValueError("Holdout cases must use registered test commands")
        if self.github:
            repo = f"{self.github.owner}/{self.github.repository}"
            if self.allowed_remote not in {f"https://github.com/{repo}.git", f"git@github.com:{repo}.git"}:
                raise ValueError("GitHub registration requires its matching allowed_remote")
        return self

    @field_validator("allowed_paths", "forbidden_paths", "read_only_paths", "contract_paths")
    @classmethod
    def safe_paths(cls, values: list[str]) -> list[str]:
        return [relative_pattern(x) for x in values]

    @field_validator("base_branch")
    @classmethod
    def safe_ref(cls, value: str) -> str:
        return safe_branch(value)

    @field_validator("allowed_remote")
    @classmethod
    def remote_without_credentials(cls, value: str | None) -> str | None:
        if value and ("\n" in value or "\x00" in value or value.startswith("-")
                      or ("@" in value and not value.startswith("git@github.com:"))):
            raise ValueError("Remote must not contain credentials")
        return value


NOTIFY_KINDS = ("SUCCEEDED", "FAILED", "BLOCKED", "QUARANTINED", "QUOTA_PAUSED", "CANCELLED", "RETRY_WAIT")


class NotificationRecipient(StrictModel):
    """Operator-registered destination; tools and models cannot add recipients."""
    recipient_id: Identifier
    principal: Identifier
    project_ids: list[Identifier] = Field(min_length=1)
    transport: Literal["hermes-send"] = "hermes-send"
    executable: Path
    target: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,30}(:[A-Za-z0-9_@.+#-]{1,128}){0,2}$")
    hermes_home: Path | None = None
    hermes_runtime_dir: Path | None = None
    kinds: list[Literal[NOTIFY_KINDS]] = Field(default_factory=lambda: list(NOTIFY_KINDS), min_length=1)
    timeout_seconds: int = Field(default=30, ge=1, le=300)
    max_attempts: int = Field(default=6, ge=1, le=20)

    @field_validator("executable", "hermes_home", "hermes_runtime_dir")
    @classmethod
    def absolute(cls, value: Path | None) -> Path | None:
        if value is not None and not value.is_absolute():
            raise ValueError("Notification paths must be absolute")
        return value


class PrincipalBinding(StrictModel):
    """Maps OS peer and GitHub numeric identities to one principal; chat text never selects it."""
    principal_id: Identifier
    roles: list[Role] = Field(min_length=1)
    peer_uids: list[Annotated[int, Field(ge=0)]] = Field(default_factory=list)
    github_ids: list[Annotated[int, Field(ge=1)]] = Field(default_factory=list)
    emergency_stop: bool = False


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
    notifications: list[NotificationRecipient] = Field(default_factory=list, max_length=20)
    principals: list[PrincipalBinding] = Field(default_factory=list, max_length=50)
    worker_slots: int = Field(default=1, ge=1, le=4)

    @model_validator(mode="after")
    def backup_registration(self):
        if (self.backup_dir is None) != (self.backup_key_file is None):
            raise ValueError("Backup directory and key file must be registered together")
        names = [r.recipient_id for r in self.notifications]
        if len(names) != len(set(names)):
            raise ValueError("Notification recipient IDs must be unique")
        for values in ([p.principal_id for p in self.principals], [u for p in self.principals for u in p.peer_uids],
                       [g for p in self.principals for g in p.github_ids]):
            if len(values) != len(set(values)):
                raise ValueError("Principal IDs, peer UIDs and GitHub IDs must each map to one principal")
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
    risk: Risk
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


class ReleaseRequestInput(StrictModel):
    job_id: Identifier
    environment: Identifier
    artifact_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    idempotency_key: RequestKey


class ReleaseStatusInput(StrictModel):
    project_id: Identifier
    release_id: Identifier | None = None
    limit: int = Field(default=20, ge=1, le=100)


INPUTS = {
    "factory_doctor": DoctorInput, "factory_plan": PlanInput,
    "factory_start": StartInput, "factory_status": StatusInput,
    "factory_evidence": EvidenceInput, "factory_cancel": CancelInput,
    "factory_resume": ResumeInput,
}

class ReleaseResolveInput(StrictModel):
    release_id: Identifier
    note: str = Field(min_length=1, max_length=500)


class IncidentIngestInput(StrictModel):
    project_id: Identifier
    source: Literal["ci", "log", "trace"]
    title: str = Field(min_length=1, max_length=300)
    excerpt: str = Field(min_length=1, max_length=16384)
    result_sha: str | None = Field(default=None, pattern=r"^[0-9a-f]{40,64}$")
    reference: str | None = Field(default=None, max_length=500, pattern=r"^https://[^\s]+$")


class IncidentTriageInput(StrictModel):
    incident_id: Identifier
    request_id: RequestKey


class IncidentStatusInput(StrictModel):
    project_id: Identifier
    incident_id: Identifier | None = None
    limit: int = Field(default=20, ge=1, le=100)


class EvaluationRecordInput(StrictModel):
    job_id: Identifier
    kind: Literal["human_fix", "ui_acceptance", "review_finding"]
    changed_paths: list[str] = Field(default_factory=list, max_length=100)
    lines_changed: int | None = Field(default=None, ge=0, le=1_000_000)
    accepted: bool | None = None
    review_minutes: float | None = Field(default=None, ge=0, le=10_000)
    note: str = Field(default="", max_length=500)

    @field_validator("changed_paths")
    @classmethod
    def safe_paths(cls, values: list[str]) -> list[str]:
        return [relative_pattern(x) for x in values]


class EvaluationProposeInput(StrictModel):
    project_id: Identifier
    policy: WorkerPolicy


class EvaluationReplayInput(StrictModel):
    candidate_id: Identifier
    request_id: RequestKey


class EvaluationPromoteInput(StrictModel):
    candidate_id: Identifier
    action: Literal["canary", "activate"]


class EvaluationStatusInput(StrictModel):
    project_id: Identifier
    candidate_id: Identifier | None = None


class EvaluationReportInput(StrictModel):
    project_id: Identifier


# Operator methods reachable over IPC by OS-verified principals; not exposed as Hermes MCP tools.
OPERATOR_INPUTS = {"release_request": ReleaseRequestInput, "release_status": ReleaseStatusInput,
                   "release_resolve": ReleaseResolveInput,
                   "incident_ingest": IncidentIngestInput, "incident_triage": IncidentTriageInput,
                   "incident_status": IncidentStatusInput, "evaluation_record": EvaluationRecordInput,
                   "evaluation_propose": EvaluationProposeInput, "evaluation_replay": EvaluationReplayInput,
                   "evaluation_promote": EvaluationPromoteInput, "evaluation_status": EvaluationStatusInput,
                   "evaluation_report": EvaluationReportInput}
# Changing which worker policy is active needs a human operator identity, not only project operate rights.
OPERATOR_ROLE_METHODS = {"evaluation_promote", "release_resolve"}
