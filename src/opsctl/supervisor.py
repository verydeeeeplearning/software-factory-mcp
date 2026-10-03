"""Per-stage controller process: durable output and cancellation survive engine restart."""
import argparse
import asyncio
import ctypes
import errno
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Literal
from uuid import uuid4

from pydantic import Field, model_validator

from opsctl.errors import FactoryError
from opsctl.models import PlanResult, StrictModel, WorkerProfile


class Request(StrictModel):
    kind: Literal["worker", "command"]
    cwd: Path
    run_dir: Path | None = None
    timeout: float = Field(ge=0.1, le=7200)
    argv: list[str] = Field(default_factory=list)
    profile: WorkerProfile | None = None
    prompt: str = Field(default="", max_length=1_000_000)
    output_model: Literal["PlanResult", "ImplementationResult", "ReviewResult"] = "ImplementationResult"
    planning: bool = False

    @model_validator(mode="after")
    def valid_kind(self):
        if self.run_dir is not None and (not self.run_dir.is_absolute() or not self.run_dir.name.startswith("RUN-")
                or not self.cwd.resolve().is_relative_to(self.run_dir.resolve().parent.parent)):
            raise ValueError("Stage cwd must stay inside controller state")
        if self.kind == "worker" and (self.profile is None or self.argv):
            raise ValueError("Worker request requires a profile, not command arguments")
        if self.kind == "command" and (not self.argv or self.profile is not None):
            raise ValueError("Command request requires command arguments")
        if any(not value or "\x00" in value or len(value) > 100_000 for value in self.argv):
            raise ValueError("Invalid command argument")
        return self


def fingerprint(pid: int) -> str | None:
    """Kernel birth identity; None proves exit, errors do not prove exit."""
    if type(pid) is not int or pid <= 0:
        raise FactoryError("PROCESS_IDENTITY_UNAVAILABLE", "Invalid process identity")
    try:
        if os.name == "nt":
            from ctypes import wintypes

            import win32api
            import win32process
            try:
                handle = win32api.OpenProcess(0x1000, False, pid)
            except Exception as exc:
                if exc.args[0] in (87, 1168):
                    return None
                raise
            try:
                if win32process.GetExitCodeProcess(handle) != 259:
                    return None
                kernel = ctypes.WinDLL("kernel32", use_last_error=True)
                filetime = wintypes.FILETIME
                kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(filetime)] * 4
                kernel.GetProcessTimes.restype = wintypes.BOOL
                times = [filetime() for _ in range(4)]
                if not kernel.GetProcessTimes(int(handle), *[ctypes.byref(value) for value in times]):
                    raise OSError(ctypes.get_last_error(), "Cannot read process birth time")
                return "windows:" + str((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime)
            finally:
                handle.Close()
        if sys.platform == "darwin":
            # Layout and PROC_PIDTBSDINFO are from Apple's public proc_info.h.
            class BSDInfo(ctypes.Structure):
                _fields_ = [("prefix", ctypes.c_uint32 * 12), ("comm", ctypes.c_char * 16),
                            ("name", ctypes.c_char * 32), ("tail", ctypes.c_uint32 * 6),
                            ("start_sec", ctypes.c_uint64), ("start_usec", ctypes.c_uint64)]
            lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
            lib.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
            info = BSDInfo()
            size = lib.proc_pidinfo(pid, 3, 0, ctypes.byref(info), ctypes.sizeof(info))
            if size == 0 and ctypes.get_errno() == errno.ESRCH:
                return None
            if size != ctypes.sizeof(info):
                raise OSError(ctypes.get_errno(), "Cannot read process identity")
            if info.prefix[1] == 5:  # SZOMB
                return None
            return f"darwin:{info.start_sec}:{info.start_usec}"
        data = Path(f"/proc/{pid}/stat").read_text()
        fields = data[data.rfind(")") + 2:].split()
        if fields[0] == "Z":
            return None
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        return f"linux:{boot}:{fields[19]}"
    except FileNotFoundError:
        return None
    except Exception as exc:
        raise FactoryError("PROCESS_IDENTITY_UNAVAILABLE", "Cannot verify the recorded process") from exc


def write(path: Path, value: dict) -> None:
    temporary = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        temporary.write_bytes(json.dumps(value, ensure_ascii=False).encode())
        temporary.replace(path)
    finally:
        if temporary.exists():
            temporary.unlink()


def read(path: Path, limit: int = 8_000_000) -> dict:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise FactoryError("SUPERVISOR_UNCERTAIN", "Supervisor record is missing or invalid")
    try:
        value = json.loads(path.read_bytes())
        if not isinstance(value, dict):
            raise ValueError("Record must be an object")
        return value
    except (ValueError, OSError) as exc:
        raise FactoryError("SUPERVISOR_UNCERTAIN", "Supervisor record cannot be verified") from exc


def directory(cwd: Path, stage: str, run_dir: Path | None = None) -> Path:
    owner = run_dir or cwd.parent
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", stage) or not owner.name.startswith("RUN-"):
        raise FactoryError("INVALID_INPUT", "Invalid controller stage")
    return owner / "supervisors" / stage


def inspect(stage: Path) -> dict:
    try:
        Request.model_validate(read(stage / "request.json", 2_000_000))
    except ValueError as exc:
        raise FactoryError("SUPERVISOR_UNCERTAIN", "Supervisor request is invalid") from exc
    digest = hashlib.sha256((stage / "request.json").read_bytes()).hexdigest()
    if (stage / "launch-failed.json").is_file():
        return {"state": "exited", "request_digest": digest, "launch_failed": True}
    metadata = read(stage / "identity.json", 65536)
    if (metadata.get("request_digest") != digest or metadata.get("run_id") != stage.parent.parent.name
            or type(metadata.get("pid")) is not int or not isinstance(metadata.get("birth"), str)):
        raise FactoryError("SUPERVISOR_UNCERTAIN", "Supervisor receipt does not match its request")
    current = fingerprint(metadata["pid"])
    if current is not None and current != metadata.get("birth"):
        raise FactoryError("SUPERVISOR_UNCERTAIN", "Recorded PID belongs to a different process")
    outcome = read(stage / "result.json") if (stage / "result.json").is_file() else None
    if outcome is not None and outcome.get("request_digest") != digest:
        raise FactoryError("SUPERVISOR_UNCERTAIN", "Supervisor result does not match its request")
    if outcome is not None and (type(outcome.get("ok")) is not bool
            or not isinstance(outcome.get("result") if outcome["ok"] else outcome.get("error"), dict)):
        raise FactoryError("SUPERVISOR_UNCERTAIN", "Supervisor result is invalid")
    return {**metadata, "state": "running" if current else "exited", "outcome": outcome}


async def wait(stage: Path, cancelled: Callable[[], bool], on_start: Callable[[dict], None] | None = None) -> dict:
    request = Request.model_validate(read(stage / "request.json", 2_000_000))
    deadline = time.monotonic() + request.timeout + 30
    startup_deadline = time.monotonic() + 5
    reported = False
    while True:
        if cancelled():
            (stage / "cancel").touch(exist_ok=True)
        try:
            status = inspect(stage)
        except FactoryError:
            if not (stage / "identity.json").exists() and time.monotonic() < startup_deadline:
                await asyncio.sleep(0.1)
                continue
            raise
        if on_start and not reported and "pid" in status:
            on_start({key: status[key] for key in ("pid", "birth", "run_id", "request_digest")}
                     | {"kind": "supervisor", "stage": stage.name})
            reported = True
        if status["state"] == "exited":
            outcome = status.get("outcome")
            if outcome is None:
                raise FactoryError("SUPERVISOR_UNCERTAIN", "Supervisor exited without a verified result")
            if not outcome["ok"]:
                error = outcome["error"]
                raise FactoryError(error["code"], error["message"], retryable=error["retryable"])
            return outcome["result"]
        if time.monotonic() >= deadline:
            (stage / "cancel").touch(exist_ok=True)
            raise FactoryError("SUPERVISOR_UNCERTAIN", "Supervisor cleanup is not confirmed")
        await asyncio.sleep(0.1)


async def execute(request: Request, stage: str, cancelled: Callable[[], bool],
                  on_start: Callable[[dict], None] | None = None, *, recover=False) -> dict:
    folder = directory(request.cwd, stage, request.run_dir)
    file = folder / "request.json"
    content = request.model_dump_json().encode()
    if file.exists():
        previous = Request.model_validate(read(file, 2_000_000))
        comparable = ("kind", "cwd", "run_dir", "profile", "argv", "timeout", "output_model", "planning")
        if any(getattr(previous, key) != getattr(request, key) for key in comparable) or (not recover and previous.prompt != request.prompt):
            raise FactoryError("SUPERVISOR_UNCERTAIN", "Existing stage request differs")
        return await wait(folder, cancelled, on_start)
    if cancelled():
        raise FactoryError("CANCELLED", "Stage cancelled before launch")
    folder.mkdir(parents=True, exist_ok=False, mode=0o700)
    file.write_bytes(content)
    from opsctl.worker import environment
    options = {"start_new_session": True} if os.name != "nt" else {
        "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
    try:
        proc = await asyncio.create_subprocess_exec(sys.executable, "-m", "opsctl.supervisor", "--request", str(file),
            cwd=Path(__file__).resolve().parent.parent, env=environment(), stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL, **options)
    except (OSError, FactoryError) as exc:
        write(folder / "launch-failed.json", {"confirmed": True})
        if isinstance(exc, FactoryError):
            raise
        raise FactoryError("SUPERVISOR_UNAVAILABLE", "Cannot launch the stage supervisor")
    try:
        return await wait(folder, cancelled, on_start)
    finally:
        if proc.returncode is not None:
            await proc.wait()


def stages(run_dir: Path) -> list[Path]:
    root = run_dir / "supervisors"
    return sorted(path for path in root.iterdir() if (path / "request.json").is_file()) if root.is_dir() else []


async def cancel(run_dir: Path) -> bool:
    folders = stages(run_dir)
    for folder in folders:
        (folder / "cancel").touch(exist_ok=True)
    deadline = time.monotonic() + 10
    while True:
        try:
            statuses = [inspect(folder) for folder in folders]
            if any(status["state"] == "exited" and not status.get("outcome") and not status.get("launch_failed") for status in statuses):
                return False
            running = any(status["state"] == "running" for status in statuses)
        except FactoryError:
            return False
        if not running:
            return True
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(0.1)


async def run(file: Path):
    from opsctl.worker import (
        ImplementationResult,
        ReviewResult,
        execute_direct,
        run_command,
    )
    request = Request.model_validate(read(file, 2_000_000))
    folder = file.parent
    if folder != directory(request.cwd, folder.name, request.run_dir).resolve():
        raise FactoryError("INVALID_INPUT", "Supervisor request is outside its run")
    digest = hashlib.sha256(file.read_bytes()).hexdigest()
    identity = {"pid": os.getpid(), "birth": fingerprint(os.getpid()),
                "run_id": folder.parent.parent.name, "request_digest": digest}
    write(folder / "identity.json", identity)
    def started(child):
        write(folder / "child.json", {"pid": child["pid"], "birth": fingerprint(child["pid"])})
    cancelled = lambda: (folder / "cancel").exists()
    try:
        if request.kind == "command":
            result = await run_command(request.argv, request.cwd, request.timeout, cancelled, on_start=started)
        else:
            model = {"PlanResult": PlanResult, "ReviewResult": ReviewResult}.get(request.output_model, ImplementationResult)
            value, logs = await execute_direct(request.profile, request.cwd, request.prompt, model,
                                               cancelled, started, planning=request.planning)
            result = {"value": value.model_dump(mode="json"), "logs": logs}
        outcome = {"ok": True, "result": result}
    except FactoryError as exc:
        outcome = {"ok": False, "error": {"code": exc.code, "message": str(exc), "retryable": exc.retryable}}
    except Exception as exc:
        outcome = {"ok": False, "error": {"code": "SUPERVISOR_FAILED",
            "message": "Stage execution failed (" + type(exc).__name__ + ")", "retryable": False}}
    write(folder / "result.json", {**outcome, "request_digest": digest})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--request", type=Path, required=True)
    args = parser.parse_args()
    from opsctl.worker import windows_job
    handle = windows_job(os.getpid()) if os.name == "nt" else None
    try:
        asyncio.run(run(args.request.resolve()))
    finally:
        if handle:
            handle.Close()  # Own job contains the supervisor and all children from birth.


if __name__ == "__main__":
    main()
