import asyncio
import json
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import Callable, Literal
from uuid import uuid4

from pydantic import Field

from opsctl.errors import FactoryError
from opsctl.models import StrictModel, WorkerProfile

LOG_LIMIT = 262144


class ImplementationResult(StrictModel):
    completed: bool
    summary: str = Field(min_length=1, max_length=6000)
    known_limits: list[str]


class Finding(StrictModel):
    path: str = Field(max_length=400)
    severity: Literal["blocker", "major", "minor"]
    message: str = Field(min_length=1, max_length=2000)


class ReviewResult(StrictModel):
    verdict: Literal["approve", "changes_requested"]
    summary: str = Field(min_length=1, max_length=6000)
    findings: list[Finding] = Field(max_length=50)


def executable_prefix(executable: str) -> list[str]:
    found = shutil.which(executable)
    if not found:
        raise FactoryError("AUTH_REQUIRED", "Registered coding CLI is not installed")
    path = Path(found)
    if os.name == "nt" and path.suffix.lower() in {".cmd", ".ps1", ".bat"}:
        native_claude = path.parent / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
        if path.stem.lower() == "claude" and native_claude.is_file():
            return [str(native_claude)]
        package = {"codex": "@openai/codex/bin/codex.js", "claude": "@anthropic-ai/claude-code/cli.js"}.get(path.stem)
        script = path.parent / "node_modules" / package if package else None
        if script is None or not script.is_file():
            raise FactoryError("INVALID_INPUT", "Use a native executable or a supported official CLI launcher")
        return [shutil.which("node") or "node", str(script)]
    return [found]


def strict_schema(model: type[StrictModel]) -> dict:
    schema = model.model_json_schema()

    def visit(value):
        if isinstance(value, dict):
            if value.get("type") == "object" and "properties" in value:
                value["required"] = list(value["properties"])
                value["additionalProperties"] = False
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
    visit(schema)
    return schema


def environment() -> dict[str, str]:
    if any(os.environ.get(k) for k in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY")):
        raise FactoryError("FORBIDDEN_ROUTE", "LLM API key environment is not permitted")
    allowed = {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "USERPROFILE", "HOME",
               "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "TMPDIR", "CODEX_HOME", "LANG", "LC_ALL"}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    env.update(PYTHONIOENCODING="utf-8", NO_COLOR="1", GIT_TERMINAL_PROMPT="0")
    return env


async def terminate(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    if os.name == "nt":
        helper = await asyncio.create_subprocess_exec(
            "taskkill", "/PID", str(proc.pid), "/T", "/F",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        await helper.wait()
    else:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(proc.wait(), 3)
            return
        except asyncio.TimeoutError:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    await proc.wait()


def windows_job(pid: int):
    import win32api
    import win32con
    import win32job
    handle = win32job.CreateJobObject(None, "software-factory-" + uuid4().hex)
    try:
        info = win32job.QueryInformationJobObject(handle, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(handle, win32job.JobObjectExtendedLimitInformation, info)
        process = win32api.OpenProcess(win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, pid)
        try:
            win32job.AssignProcessToJobObject(handle, process)
        finally:
            process.Close()
        return handle
    except BaseException:
        handle.Close()
        raise


async def run_command(argv: list[str], cwd: Path, timeout: float, cancelled: Callable[[], bool],
                      *, stdin: str | None = None, on_start: Callable[[dict], None] | None = None,
                      env: dict | None = None) -> dict:
    if cancelled():
        raise FactoryError("CANCELLED", "Run was cancelled before process launch")
    options = {"start_new_session": True} if os.name != "nt" else {
        "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
    proc = await asyncio.create_subprocess_exec(
        *argv, cwd=cwd, env=env or environment(), stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, **options,
    )
    job_handle = None
    if os.name == "nt":
        try:
            job_handle = windows_job(proc.pid)
        except Exception as exc:
            await terminate(proc)
            raise FactoryError("PROCESS_ISOLATION_FAILED", "Cannot supervise the worker process tree") from exc
    async def drain(stream):
        data = bytearray()
        while chunk := await stream.read(8192):
            room = LOG_LIMIT - len(data)
            if room > 0:
                data.extend(chunk[:room])
        return data.decode("utf-8", errors="replace")

    stdout_task = asyncio.create_task(drain(proc.stdout))
    stderr_task = asyncio.create_task(drain(proc.stderr))
    started = time.monotonic()
    error = None
    try:
        if on_start:
            on_start({"pid": proc.pid, "started_at": time.time(), "kind": "native"})
        if stdin is not None:
            proc.stdin.write(stdin.encode())
            try:
                await asyncio.wait_for(proc.stdin.drain(), timeout)
            except asyncio.TimeoutError:
                error = "TIMEOUT"
                await terminate(proc)
        proc.stdin.close()
        while proc.returncode is None:
            if cancelled():
                error = "CANCELLED"
                await terminate(proc)
                break
            if time.monotonic() - started > timeout:
                error = "TIMEOUT"
                await terminate(proc)
                break
            try:
                await asyncio.wait_for(proc.wait(), 0.2)
            except asyncio.TimeoutError:
                pass
    except BaseException:
        await terminate(proc)
        if job_handle:
            job_handle.Close()
        elif os.name != "nt":
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        await asyncio.gather(stdout_task, stderr_task, return_exceptions=True)
        raise
    if job_handle:
        job_handle.Close()
    elif os.name != "nt":
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        stdout, stderr = await asyncio.wait_for(asyncio.gather(stdout_task, stderr_task), 5)
    except asyncio.TimeoutError as exc:
        if os.name != "nt":
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        raise FactoryError("PROCESS_ISOLATION_FAILED", "A child process retained worker output handles") from exc
    return {"exit_code": proc.returncode, "stdout": stdout, "stderr": stderr,
            "wall_seconds": time.monotonic() - started, "error_code": error}


def classify(result: dict) -> str:
    if result["error_code"]:
        return result["error_code"]
    text = (result["stdout"] + "\n" + result["stderr"]).lower()
    if any(x in text for x in ["usage limit", "quota exceeded", "rate limit reached", "weekly limit"]):
        return "QUOTA_PAUSED"
    if any(x in text for x in ["not logged in", "authentication failed", "login required", "unauthorized"]):
        return "AUTH_REQUIRED"
    return "WORKER_FAILED" if result["exit_code"] else "OK"


def diagnose(run_dir: Path, code: str, result: dict) -> None:
    """Keep a redacted, bounded tail of a failed CLI run for the operator; never fed back to a model."""
    from opsctl.evidence import redact
    tail = lambda text: redact(text[-4000:])
    (run_dir / "worker-diagnostic.json").write_text(json.dumps({
        "error_code": code, "exit_code": result["exit_code"], "wall_seconds": result.get("wall_seconds"),
        "stdout_tail": tail(result["stdout"]), "stderr_tail": tail(result["stderr"])}, indent=2), encoding="utf-8")


async def execute_direct(profile: WorkerProfile, worktree: Path, prompt: str,
                  output_model: type[StrictModel], cancelled: Callable[[], bool],
                  on_start: Callable[[dict], None], *, planning: bool = False) -> tuple[StrictModel, dict]:
    if profile.mode != "native-development":
        raise FactoryError("SANDBOX_UNAVAILABLE", "Container profile must pass its platform acceptance before execution")
    run_dir = worktree.parent
    schema_file, output_file = run_dir / "response.schema.json", run_dir / "response.json"
    schema_file.write_text(json.dumps(strict_schema(output_model)), encoding="utf-8")
    if profile.provider == "claude":
        prefix = executable_prefix(profile.executable)
        auth = await run_command(prefix + ["auth", "status", "--json"], worktree, 15, cancelled)
        try:
            auth_data = json.loads(auth["stdout"])
        except ValueError as exc:
            raise FactoryError("AUTH_REQUIRED", "Cannot verify Claude subscription authentication") from exc
        if auth_data.get("authMethod") != "claude.ai" or not auth_data.get("loggedIn"):
            raise FactoryError("FORBIDDEN_ROUTE", "Official Claude subscription sign-in is required")
        tools = "Read,Glob,Grep" if planning else "Read,Glob,Grep,Edit,Write"
        allowed = "Read(./**),Glob,Grep" if planning else "Read(./**),Glob,Grep,Edit(./**),Write(./**)"
        args = prefix + ["-p", "--output-format", "json", "--json-schema", json.dumps(strict_schema(output_model)),
            "--restricted", "--safe-mode", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
            "--permission-mode", "dontAsk", "--permission-prompts", "none",
            "--tools", tools, "--allowedTools", allowed, "--no-session-persistence"]
        if profile.model:
            args += ["--model", profile.model]
        result = await run_command(args, worktree, profile.max_wall_seconds, cancelled,
                                   stdin=prompt, on_start=on_start)
        code = classify(result)
        if code != "OK":
            diagnose(run_dir, code, result)
            raise FactoryError(code, "Claude Code did not complete successfully", retryable=code in {"TIMEOUT", "WORKER_FAILED"})
        try:
            response = json.loads(result["stdout"])
            if response.get("is_error"):
                raise FactoryError("WORKER_FAILED", "Claude Code reported an execution error")
            model = output_model.model_validate(response["structured_output"])
        except (ValueError, KeyError, TypeError) as exc:
            raise FactoryError("INVALID_WORKER_OUTPUT", "Claude output does not match the registered schema") from exc
        return model, result
    # Pass path-bearing tables as one TOML value: dotted -c keys can misparse dots in paths.
    workspace_key = json.dumps(worktree.as_posix())
    git_key = json.dumps((run_dir / "repo" / ".git").as_posix())
    permission_table = ('permissions={"factory-run"={extends=":workspace",workspace_roots={' + workspace_key + '=true},'
        'filesystem={":minimal"="read",' + ('":root"="read",' if os.name == "nt" else '')
        + '":workspace_roots"={"."="' + ("read" if planning else "write") + '"},'
        + workspace_key + '="' + ("read" if planning else "write")
        + '",' + git_key + '="read"},network={enabled=false}}}')
    args = executable_prefix(profile.executable) + [
        "exec", "--json", "--ignore-user-config",
        "-c", 'projects={' + workspace_key + '={trust_level="trusted"}}',
        "-c", 'default_permissions="factory-run"',
        "-c", permission_table,
        "-c", 'approval_policy="never"',
        "--cd", str(worktree), "--output-schema", str(schema_file), "--output-last-message", str(output_file),
    ]
    if profile.model:
        args += ["--model", profile.model]
    args += ["-"]
    child_env = environment()
    child_env["CODEX_PERMISSION_PROFILE"] = ":read-only" if planning else ":workspace"
    result = await run_command(args, worktree, profile.max_wall_seconds, cancelled,
                               stdin=prompt, on_start=on_start, env=child_env)
    code = classify(result)
    if code != "OK":
        diagnose(run_dir, code, result)
        raise FactoryError(code, "Coding CLI did not complete successfully", retryable=code in {"TIMEOUT", "WORKER_FAILED"})
    if not output_file.is_file() or output_file.stat().st_size > 2_000_000:
        raise FactoryError("INVALID_WORKER_OUTPUT", "CLI result file is missing or too large")
    try:
        model = output_model.model_validate_json(output_file.read_bytes())
    except ValueError as exc:
        raise FactoryError("INVALID_WORKER_OUTPUT", "CLI output does not match the registered result schema") from exc
    return model, result


async def execute(profile: WorkerProfile, worktree: Path, prompt: str,
                  output_model: type[StrictModel], cancelled: Callable[[], bool],
                  on_start: Callable[[dict], None], *, planning: bool = False, recover: bool = False,
                  stage: str = "worker"):
    from opsctl.supervisor import Request
    from opsctl.supervisor import execute as supervised
    request = Request(kind="worker", cwd=worktree, timeout=profile.max_wall_seconds, profile=profile,
                      prompt=prompt, output_model=output_model.__name__, planning=planning)
    result = await supervised(request, stage, cancelled, on_start, recover=recover)
    return output_model.model_validate(result["value"]), result["logs"]


async def verify_command(argv: list[str], worktree: Path, timeout: float, command_id: str,
                         cancelled: Callable[[], bool], on_start: Callable[[dict], None], *, recover=False,
                         stage: str = "verify-"):
    from opsctl.supervisor import Request
    from opsctl.supervisor import execute as supervised
    return await supervised(Request(kind="command", cwd=worktree, timeout=timeout, argv=argv),
                            stage + command_id, cancelled, on_start, recover=recover)
