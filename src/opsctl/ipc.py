"""Authenticated, bounded JSON over local IPC; never unpickle client input."""

import ctypes
import hashlib
import json
import os
import socket
import stat
import struct
import threading
import time
from multiprocessing import AuthenticationError
from multiprocessing.connection import Client, Listener
from pathlib import Path
from typing import Callable

from opsctl.errors import FactoryError
from opsctl.models import INPUTS, OPERATOR_INPUTS, ClientSettings, Settings

MAX_MESSAGE = 65536


def address(config: Settings | ClientSettings) -> tuple[str, str]:
    if isinstance(config, ClientSettings):
        return config.endpoint, "AF_PIPE" if config.transport == "pipe" else "AF_UNIX"
    if os.name == "nt":
        token = hashlib.sha256(str(config.state_dir).encode()).hexdigest()[:20]
        return rf"\\.\pipe\software-factory-{token}", "AF_PIPE"
    return str(config.socket_path or (config.state_dir / "engine.sock")), "AF_UNIX"


def key_path(config: Settings | ClientSettings) -> Path:
    if isinstance(config, ClientSettings):
        if config.key_file is None:
            raise FactoryError("NOT_AUTHORIZED", "Unix clients do not use an IPC key")
        return config.key_file
    return config.state_dir / "ipc.key"


def initialize_key(config: Settings) -> bytes:
    config.state_dir.mkdir(parents=True, exist_ok=True)
    path = key_path(config)
    if path.is_symlink():
        raise FactoryError("NOT_AUTHORIZED", "IPC key cannot be a symlink")
    if not path.exists():
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(os.urandom(32))
    key = path.read_bytes()
    if len(key) != 32:
        raise FactoryError("NOT_AUTHORIZED", "Invalid IPC authentication key")
    return key


def peer_uid(fd: int) -> int:
    sock = socket.socket(fileno=fd)
    try:
        if hasattr(socket, "SO_PEERCRED"):
            return struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]
        libc = ctypes.CDLL(None, use_errno=True)
        uid, gid = ctypes.c_uint(), ctypes.c_uint()
        if libc.getpeereid(fd, ctypes.byref(uid), ctypes.byref(gid)) != 0:
            raise OSError(ctypes.get_errno(), "Cannot verify peer identity")
        return uid.value
    finally:
        sock.detach()


def call(config: Settings | ClientSettings, method: str, arguments: dict, timeout: float = 10) -> dict:
    endpoint, family = address(config)
    try:
        key = key_path(config).read_bytes() if family == "AF_PIPE" else None
        with Client(endpoint, family=family, authkey=key) as conn:
            data = json.dumps({"version": 1, "method": method, "arguments": arguments}).encode()
            if len(data) > MAX_MESSAGE:
                raise FactoryError("INVALID_INPUT", "IPC request exceeds its size limit")
            conn.send_bytes(data)
            if not conn.poll(timeout):
                raise FactoryError("ENGINE_UNAVAILABLE", "Engine did not respond in time", retryable=True)
            return json.loads(conn.recv_bytes(MAX_MESSAGE))
    except FactoryError:
        raise
    except (OSError, EOFError, ValueError, AuthenticationError) as exc:
        raise FactoryError("ENGINE_UNAVAILABLE", "Engine is unavailable or returned invalid data", retryable=True) from exc


class IPCServer:
    def __init__(self, config: Settings, handler: Callable[[str, dict, dict], dict]):
        self.config, self.handler = config, handler
        self.stop = threading.Event()
        self.endpoint, self.family = address(config)
        self.key = initialize_key(config) if self.family == "AF_PIPE" else None
        self.listener: Listener | None = None
        # ponytail: 16 simultaneous IPC readers; increase only after measured demand.
        self.slots = threading.BoundedSemaphore(16)

    def start(self) -> None:
        if self.family == "AF_UNIX":
            path = Path(self.endpoint)
            if len(str(path).encode()) > 100:
                raise FactoryError("INVALID_INPUT", "Unix socket path is too long")
            if path.is_symlink():
                raise FactoryError("NOT_AUTHORIZED", "Socket path cannot be a symlink")
            if path.exists():
                metadata = path.stat()
                if not stat.S_ISSOCK(metadata.st_mode) or metadata.st_uid != os.geteuid():
                    raise FactoryError("CONFIG_CONFLICT", "Socket path is occupied by another object")
                path.unlink()  # Engine lifetime lock is already held before this call.
        self.listener = Listener(self.endpoint, family=self.family, authkey=self.key)
        if self.family == "AF_UNIX":
            if self.config.socket_gid is not None:
                os.chown(self.endpoint, -1, self.config.socket_gid)
            Path(self.endpoint).chmod(0o660)
        threading.Thread(target=self._accept, daemon=True, name="factory-ipc").start()

    def _accept(self) -> None:
        while not self.stop.is_set():
            try:
                conn = self.listener.accept()
                if self.slots.acquire(blocking=False):
                    threading.Thread(target=self._bounded_serve, args=(conn,), daemon=True).start()
                else:
                    conn.close()
            except (OSError, EOFError, AuthenticationError):
                if self.stop.is_set():
                    return

    def _bounded_serve(self, conn):
        try:
            self._serve(conn)
        finally:
            self.slots.release()

    def _serve(self, conn) -> None:
        with conn:
            try:
                uid = None
                if self.family == "AF_UNIX":
                    uid = peer_uid(conn.fileno())
                    bound = {u for p in self.config.principals for u in p.peer_uids}
                    if uid not in {os.geteuid(), *self.config.allowed_peer_uids, *bound}:
                        raise FactoryError("NOT_AUTHORIZED", "IPC peer UID is not allowed")
                if not conn.poll(5):
                    return
                request = json.loads(conn.recv_bytes(MAX_MESSAGE))
                if (not isinstance(request, dict) or set(request) != {"version", "method", "arguments"}
                        or type(request["version"]) is not int or request["version"] != 1
                        or not isinstance(request["method"], str) or not isinstance(request["arguments"], dict)):
                    raise FactoryError("INVALID_INPUT", "Invalid IPC envelope")
                owner = uid is None or uid == os.geteuid()  # Pipe clients hold the engine's development key.
                if (not owner and request["method"] not in INPUTS and request["method"] not in OPERATOR_INPUTS
                        and request["method"] != "operator_pause"):
                    raise FactoryError("NOT_AUTHORIZED", "Operator controls require the engine's OS identity")
                # The engine maps this OS-verified caller to a principal; arguments never name one.
                response = self.handler(request["method"], request["arguments"],
                                        {"engine_owner": True} if owner else {"uid": uid})
            except FactoryError as exc:
                response = exc.result()
            except (OSError, ValueError, TypeError):
                response = FactoryError("INVALID_INPUT", "Invalid IPC request").result()
            except Exception:
                response = FactoryError("INTERNAL_ERROR", "Engine request failed").result()
            data = json.dumps(response, ensure_ascii=False).encode()
            if len(data) > MAX_MESSAGE:
                data = json.dumps(FactoryError("RESPONSE_TOO_LARGE", "Use pagination to retrieve this result").result()).encode()
            try:
                conn.send_bytes(data)
            except (OSError, EOFError):
                pass  # Durable enqueue is not rolled back when a client disconnects.

    def close(self) -> None:
        self.stop.set()
        if self.listener:
            self.listener.close()
        # Let in-flight requests (for example the stop request itself) send their responses before exit.
        deadline, held = time.monotonic() + 5, 0
        while held < 16 and self.slots.acquire(timeout=max(0, deadline - time.monotonic())):
            held += 1
        for _ in range(held):
            self.slots.release()


class EngineLock:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.file = path.open("a+b")
        if self.file.tell() == 0:
            self.file.write(b"0")
            self.file.flush()
        self.file.seek(0)

    def __enter__(self):
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.file.close()
            raise FactoryError("ENGINE_ALREADY_RUNNING", "Another engine owns this state directory") from exc
        return self

    def __exit__(self, *args):
        if os.name == "nt":
            import msvcrt
            self.file.seek(0)
            msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(self.file, fcntl.LOCK_UN)
        self.file.close()
