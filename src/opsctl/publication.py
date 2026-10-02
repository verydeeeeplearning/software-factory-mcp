import asyncio
import os
import re
import shlex
import sys
import subprocess
from pathlib import Path
from typing import Callable

from opsctl.errors import FactoryError
from opsctl.github import GitHub
from opsctl.models import Project
from opsctl.state import Store
from opsctl import supervisor
from opsctl.worker import run_command
from opsctl.workspace import SHA, git, verify_commit, verify_checkout


def scanner(project: Project, repo: Path, base_sha: str, result_sha: str, fence: Callable[[], None] | None = None,
            *, run_dir: Path | None = None, on_start: Callable[[dict], None] | None = None) -> dict:
    command = project.publication_scanner
    if command is None:
        raise FactoryError("SCANNER_REQUIRED", "A registered secret scanner is required before publication")
    values = {"{repository}": str(repo), "{base_sha}": base_sha, "{result_sha}": result_sha}
    argv = command.argv.copy()
    for index, value in enumerate(argv):
        for key, replacement in values.items():
            value = value.replace(key, replacement)
        argv[index] = value
    def cancelled():
        if fence:
            fence()
        return False
    try:
        if run_dir:
            result = asyncio.run(supervisor.execute(supervisor.Request(kind="command", cwd=repo, run_dir=run_dir,
                timeout=command.timeout_seconds, argv=argv), "publication-scan", cancelled, on_start, recover=True))
        else:
            result = asyncio.run(run_command(argv, repo, command.timeout_seconds, cancelled))
    except OSError as exc:
        raise FactoryError("SCANNER_UNAVAILABLE", "Registered publication scanner is unavailable") from exc
    if result["error_code"]:
        raise FactoryError("SCANNER_UNAVAILABLE", "Registered publication scanner did not finish")
    if result["exit_code"]:
        raise FactoryError("SECRET_DETECTED", "The registered publication scanner did not pass")
    verify_checkout(repo, result_sha)
    return {"passed": True, "command_id": command.id, "base_sha": base_sha, "result_sha": result_sha}


def prepare_publish(project: Project, state_dir: Path, job_id: str, source: Path,
                    base_sha: str, result_sha: str) -> Path:
    if (not re.fullmatch(r"JOB-[A-Za-z0-9_.-]+", job_id)
            or not SHA.fullmatch(base_sha) or not SHA.fullmatch(result_sha)
            or not source.resolve().is_relative_to((state_dir / "workspaces").resolve())):
        raise FactoryError("NOT_AUTHORIZED", "Publication source is not an engine-owned verified checkpoint")
    private = state_dir / "publish" / job_id
    private.mkdir(parents=True, exist_ok=True)
    repo = private / "repo"
    if not repo.exists():
        git(private, "clone", "--no-hardlinks", "--no-checkout", "--", str(project.repository), str(repo))
    git(repo, "fetch", "--no-tags", "--", str(source), result_sha)
    git(repo, "checkout", "--detach", result_sha)
    verify_commit(repo, base_sha, result_sha, project.allowed_paths, project.forbidden_paths + project.read_only_paths)
    return repo


def credential_environment(private: Path, token: str) -> dict:
    if not token or any(c in token for c in "\r\n\x00"):
        raise FactoryError("AUTH_REQUIRED", "Invalid installation token")
    helper = private / "git-askpass.py"
    helper.write_text("import os,sys\nprint('x-access-token' if 'Username' in sys.argv[1] else os.environ['FACTORY_GITHUB_TOKEN'])\n", encoding="utf-8")
    if os.name == "nt":
        entry = private / "git-askpass.cmd"
        entry.write_text('@echo off\n"' + sys.executable + '" "' + str(helper) + '" %*\n', encoding="utf-8")
    else:
        entry = private / "git-askpass.sh"
        entry.write_text("#!/bin/sh\nexec " + shlex.quote(sys.executable) + " " + shlex.quote(str(helper)) + ' "$@"\n', encoding="utf-8")
        entry.chmod(0o700)
    return {"GIT_ASKPASS": str(entry), "FACTORY_GITHUB_TOKEN": token, "GIT_TERMINAL_PROMPT": "0"}


def publish(project: Project, state_dir: Path, job_id: str, source: Path, base_sha: str,
            result_sha: str, body: str, fence: Callable[[], None], *, client: GitHub | None = None,
            authorize: Callable[[], None] | None = None, store: Store, generation: int, run_id: str) -> dict:
    if project.github is None:
        raise FactoryError("GITHUB_NOT_CONFIGURED", "Project has no registered GitHub App")
    owner, repository = project.github.owner, project.github.repository
    remote = f"https://github.com/{owner}/{repository}.git"
    if project.allowed_remote not in {remote, f"git@github.com:{owner}/{repository}.git"}:
        raise FactoryError("NOT_AUTHORIZED", "Publication remote differs from registered repository")
    repo = prepare_publish(project, state_dir, job_id, source, base_sha, result_sha)
    scan = scanner(project, repo, base_sha, result_sha, fence,
                   run_dir=state_dir / "workspaces" / run_id, on_start=lambda value: store.process(run_id, value))
    fence()
    if authorize:
        authorize()
    owned_client = client is None
    client = client or GitHub(project.github)
    branch = "factory/" + job_id.lower() + "/" + result_sha[:12]
    intent = {"result_sha": result_sha, "base_sha": base_sha, "branch": branch, "remote": remote, "secret_scan": scan}
    try:
        if client.head(project.base_branch) != base_sha:
            raise FactoryError("STALE_PLAN", "Remote base changed; replan before publication")
        push = store.external_intent(job_id, generation, "push", intent)
        remote_sha = client.optional_head(branch)
        if remote_sha is not None and remote_sha != result_sha:
            raise FactoryError("EVIDENCE_MISMATCH", "Automation branch was changed; it will not be overwritten")
        if remote_sha is None:
            token = client.installation_token()
            env = credential_environment(repo.parent, token)
            fence()
            if authorize:
                authorize()
            try:
                git(repo, "-c", "credential.helper=", "push", "--", remote, f"{result_sha}:refs/heads/{branch}", env_extra=env)
            except (FactoryError, subprocess.TimeoutExpired) as exc:
                if client.optional_head(branch) != result_sha:
                    raise FactoryError("GITHUB_UNAVAILABLE", "Push result is uncertain; reconcile before retry", retryable=True) from exc
            if client.optional_head(branch) != result_sha:
                raise FactoryError("GITHUB_UNAVAILABLE", "Push result is not yet confirmed", retryable=True)
        store.external_observed(push["operation_id"], {"branch": branch, "result_sha": result_sha})
        fence()
        if authorize:
            authorize()
        operation = store.external_intent(job_id, generation, "pr", intent)
        def before_create():
            fence()
            if authorize:
                authorize()
        pr = client.draft_pr(job_id, result_sha, branch, project.base_branch, "Factory: " + job_id, body, before_create=before_create)
        observed = {"branch": branch, "result_sha": result_sha, "pr_number": pr["number"], "pr_url": pr["html_url"]}
        store.external_observed(operation["operation_id"], observed)
        return {**observed, "secret_scan": scan, "ci": client.ci(result_sha)}
    finally:
        if owned_client:
            client.close()
