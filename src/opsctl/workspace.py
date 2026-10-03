import os
import re
import subprocess
from pathlib import Path

from opsctl.errors import FactoryError
from opsctl.models import Project
from opsctl.policy import matches

SHA = re.compile(r"^[0-9a-f]{40,64}$")


def git(path: Path, *args: str, timeout: float = 60, env_extra: dict | None = None) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")
    env.update(env_extra or {})
    command = ["git", "-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false",
               "-c", "protocol.ext.allow=never", "-c", "diff.external=", "-C", str(path), *args]
    result = subprocess.run(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    if result.returncode:
        raise FactoryError("GIT_ERROR", f"Git operation failed: {args[0]}")
    try:
        return result.stdout.decode("utf-8").strip("\r\n")
    except UnicodeDecodeError as exc:
        raise FactoryError("INVALID_INPUT", "Repository metadata must use UTF-8") from exc


def head(project: Project) -> str:
    if not project.repository.is_dir():
        raise FactoryError("NOT_FOUND", "Registered repository is unavailable")
    sha = git(project.repository, "rev-parse", f"refs/heads/{project.base_branch}^{{commit}}")
    if not SHA.fullmatch(sha):
        raise FactoryError("GIT_ERROR", "Invalid repository commit")
    if project.allowed_remote:
        remote = git(project.repository, "remote", "get-url", "origin")
        if remote != project.allowed_remote:
            raise FactoryError("NOT_AUTHORIZED", "Repository remote differs from registered policy")
    return sha


def prepare(project: Project, state_dir: Path, run_id: str, base_sha: str, source: Path | None = None) -> Path:
    if not SHA.fullmatch(base_sha):
        raise FactoryError("INVALID_INPUT", "Invalid base commit")
    run = state_dir / "workspaces" / run_id
    repo, worktree = run / "repo", run / "task"
    source = source or project.repository
    if source != project.repository and not source.resolve().is_relative_to((state_dir / "workspaces").resolve()):
        raise FactoryError("NOT_AUTHORIZED", "Checkpoint repository is outside the engine's workspaces")
    run.mkdir(parents=True, exist_ok=False)
    git(run, "clone", "--no-hardlinks", "--no-checkout", "--", str(source), str(repo))
    git(repo, "worktree", "add", "--detach", str(worktree), base_sha)
    return worktree


def changed_paths(worktree: Path, base_sha: str, result_sha: str) -> list[str]:
    raw = git(worktree, "diff", "--no-ext-diff", "--no-textconv", "--name-only", "-z", base_sha, result_sha, "--")
    return [p for p in raw.split("\x00") if p]


def diff(worktree: Path, base_sha: str, result_sha: str, max_bytes: int = 200_000) -> dict:
    text = git(worktree, "diff", "--no-ext-diff", "--no-textconv", base_sha, result_sha, "--")
    data = text.encode("utf-8")
    return {"patch": data[:max_bytes].decode("utf-8", errors="ignore"), "truncated": len(data) > max_bytes}


def overlay_tests(repo: Path, tree: Path, base_sha: str, result_sha: str, patterns: list[str]) -> list[str]:
    """Check out base in a second worktree and apply only the result's added/modified test files."""
    if not (SHA.fullmatch(base_sha) and SHA.fullmatch(result_sha)):
        raise FactoryError("INVALID_INPUT", "Invalid reproduction commit")
    if not tree.exists():
        git(repo, "worktree", "add", "--detach", str(tree), base_sha)
    git(tree, "checkout", "--force", "--detach", base_sha)
    raw = git(tree, "diff", "--no-ext-diff", "--no-textconv", "--name-only", "-z", "--diff-filter=AMR",
              base_sha, result_sha, "--")
    paths = [p for p in raw.split("\x00") if p and matches(p, patterns)]
    if paths:
        git(tree, "checkout", result_sha, "--", *paths)
    return paths


def validate_paths(paths: list[str], allowed: list[str], forbidden: list[str]) -> None:
    for path in paths:
        if (".." in path.split("/") or path.startswith("/") or "\\" in path or "\x00" in path
                or not matches(path, allowed) or matches(path, forbidden)):
            raise FactoryError("SCOPE_VIOLATION", "Commit changed a path outside the approved scope")


def commit_result(worktree: Path, allowed: list[str], forbidden: list[str]) -> str:
    status = git(worktree, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    if status:
        paths = []
        records = iter(status.split("\x00"))
        for item in records:
            if not item:
                continue
            paths.append(item[3:])
            if item[:1] in {"R", "C"} or item[1:2] in {"R", "C"}:
                paths.append(next(records))
        validate_paths(paths, allowed, forbidden)
        git(worktree, "add", "--all", "--")
        git(worktree, "-c", "user.name=Software Factory", "-c", "user.email=factory@localhost",
            "commit", "-m", "Implement approved factory task")
    sha = git(worktree, "rev-parse", "HEAD")
    if not SHA.fullmatch(sha):
        raise FactoryError("GIT_ERROR", "Worker did not produce a valid commit")
    return sha


def verify_commit(worktree: Path, base_sha: str, result_sha: str, allowed: list[str], forbidden: list[str]) -> list[str]:
    git(worktree, "merge-base", "--is-ancestor", base_sha, result_sha)
    paths = changed_paths(worktree, base_sha, result_sha)
    validate_paths(paths, allowed, forbidden)
    return paths


def verify_checkout(worktree: Path, result_sha: str) -> None:
    if (git(worktree, "rev-parse", "HEAD") != result_sha
            or git(worktree, "status", "--porcelain=v1", "--untracked-files=no")):
        raise FactoryError("EVIDENCE_MISMATCH", "Verification changed the committed checkout")


def context_snapshot(worktree: Path, allowed: list[str], forbidden: list[str], max_bytes: int = 262144) -> dict:
    """Provide verified, scoped context even if a native CLI cannot shell-read on this platform."""
    sha = git(worktree, "rev-parse", "HEAD")
    paths = [p for p in git(worktree, "ls-tree", "-r", "--name-only", "-z", sha).split("\x00")
             if p and matches(p, allowed) and not matches(p, forbidden)]
    from opsctl.evidence import SECRET_PATTERNS
    snapshots, total = [], 0
    for path in paths:
        content = git(worktree, "show", f"{sha}:{path}")
        if any(pattern.search(content) for pattern in SECRET_PATTERNS):
            raise FactoryError("SECRET_DETECTED", "Remove credential material from scoped model context")
        size = len(content.encode())
        if total + size > max_bytes:
            break
        snapshots.append({"path": path, "content": content})
        total += size
    return {"base_sha": sha, "files": snapshots, "paths": paths,
            "complete": len(snapshots) == len(paths)}
