import hashlib
import json
import os
import re
import shutil
import sqlite3
import tarfile
import tempfile
import time
from contextlib import closing
from pathlib import Path, PurePosixPath
from uuid import uuid4

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from opsctl.errors import FactoryError
from opsctl.state import Store, row_data
from opsctl.workspace import SHA, git

MAGIC = b"SFMCP1\x00"


def backup_key(path: Path, *, create: bool = False) -> bytes:
    if path.is_symlink():
        raise FactoryError("NOT_AUTHORIZED", "Backup key cannot be a symlink")
    if create and not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(os.urandom(32))
    if path.stat().st_size != 32:
        raise FactoryError("INVALID_INPUT", "Backup key must contain 32 bytes")
    if os.name != "nt" and (path.stat().st_uid != os.geteuid() or path.stat().st_mode & 0o077):
        raise FactoryError("NOT_AUTHORIZED", "Backup key must be private to the engine user")
    return path.read_bytes()


def encrypt(source: Path, destination: Path, key: bytes) -> None:
    nonce = os.urandom(12)
    header = MAGIC + nonce
    cipher = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
    cipher.authenticate_additional_data(header)
    with source.open("rb") as src, os.fdopen(os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as dst:
        dst.write(header)
        while chunk := src.read(1_048_576):
            dst.write(cipher.update(chunk))
        dst.write(cipher.finalize())
        dst.write(cipher.tag)
        dst.flush()
        os.fsync(dst.fileno())


def decrypt(source: Path, destination: Path, key: bytes) -> None:
    size = source.stat().st_size
    if size < len(MAGIC) + 12 + 16:
        raise FactoryError("INVALID_BACKUP", "Backup is truncated")
    with source.open("rb") as src:
        header = src.read(len(MAGIC) + 12)
        if not header.startswith(MAGIC):
            raise FactoryError("INVALID_BACKUP", "Unsupported backup format")
        src.seek(-16, os.SEEK_END)
        tag = src.read(16)
        src.seek(len(header))
        cipher = Cipher(algorithms.AES(key), modes.GCM(header[len(MAGIC):], tag)).decryptor()
        cipher.authenticate_additional_data(header)
        remaining = size - len(header) - 16
        try:
            with destination.open("xb") as dst:
                while remaining:
                    chunk = src.read(min(1_048_576, remaining))
                    if not chunk:
                        raise FactoryError("INVALID_BACKUP", "Backup is truncated")
                    dst.write(cipher.update(chunk))
                    remaining -= len(chunk)
                dst.write(cipher.finalize())
        except InvalidTag as exc:
            raise FactoryError("INVALID_BACKUP", "Backup authentication failed") from exc


def checksum(path: Path) -> str:
    hashed = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1_048_576):
            hashed.update(chunk)
    return hashed.hexdigest()


def create_backup(store: Store | Path, state_dir: Path, destination: Path, key_file: Path) -> dict:
    # Accept a database path so a pre-upgrade snapshot keeps its original, unmigrated schema.
    database = store.path if isinstance(store, Store) else store
    if destination.exists():
        raise FactoryError("BACKUP_EXISTS", "Backup destination already exists")
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if key_file.resolve().is_relative_to(destination.parent.resolve()):
        raise FactoryError("NOT_AUTHORIZED", "Keep the backup key outside the archive directory")
    key = backup_key(key_file, create=True)
    with tempfile.TemporaryDirectory(prefix="backup-", dir=state_dir) as temporary:
        staging = Path(temporary)
        db_file = staging / "state.db"
        snapshot_started_at = time.time()
        with closing(sqlite3.connect(database, timeout=5)) as source, closing(sqlite3.connect(db_file)) as target:
            source.backup(target)
        snapshot_completed_at = time.time()
        with closing(sqlite3.connect(db_file)) as db:
            db.row_factory = sqlite3.Row
            artifacts = [row_data(r) for r in db.execute("SELECT * FROM artifacts")]
            jobs = [row_data(r) for r in db.execute("SELECT * FROM jobs")]
            incomplete = [dict(r) for r in db.execute("SELECT run_id,job_id,task_id,started_at FROM runs WHERE ended_at IS NULL")]
        manifest = {"schema_version": 1, "files": {"state.db": checksum(db_file)},
                    "commits": {}, "original_state_dir": str(state_dir.resolve()),
                    "snapshot_started_at": snapshot_started_at, "snapshot_completed_at": snapshot_completed_at,
                    "incomplete_runs": incomplete, "uncheckpointed_progress_included": False}
        archive = staging / "contents.tar"
        with tarfile.open(archive, "w") as tar:
            tar.add(db_file, arcname="state.db", recursive=False)
            for artifact in artifacts:
                path = state_dir / "artifacts" / artifact["relative_path"]
                if (path.is_symlink() or not path.resolve().is_relative_to((state_dir / "artifacts").resolve())
                        or not path.is_file() or checksum(path) != artifact["checksum"]):
                    raise FactoryError("EVIDENCE_MISMATCH", "An artifact cannot be backed up consistently")
                name = "artifacts/" + artifact["relative_path"].replace("\\", "/")
                manifest["files"][name] = artifact["checksum"]
                tar.add(path, arcname=name, recursive=False)
            for job in jobs:
                sha = job["result"].get("checkpoint_sha")
                repo = job["result"].get("checkpoint_repository")
                if sha and repo:
                    repo_path = Path(repo)
                    if not SHA.fullmatch(sha) or not repo_path.resolve().is_relative_to((state_dir / "workspaces").resolve()):
                        raise FactoryError("INVALID_BACKUP", "Checkpoint is outside engine storage")
                    if git(repo_path, "rev-parse", "HEAD") != sha:
                        raise FactoryError("EVIDENCE_MISMATCH", "Checkpoint HEAD differs from the snapshot")
                    bundle = staging / (job["job_id"] + ".bundle")
                    git(repo_path, "bundle", "create", str(bundle), "HEAD")
                    name = "commits/" + bundle.name
                    manifest["files"][name] = checksum(bundle)
                    manifest["commits"][job["job_id"]] = {"sha": sha, "bundle": name}
                    tar.add(bundle, arcname=name, recursive=False)
            metadata = staging / "manifest.json"
            metadata.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            tar.add(metadata, arcname="manifest.json", recursive=False)
        pending = destination.with_name(destination.name + ".pending-" + uuid4().hex)
        try:
            encrypt(archive, pending, key)
            os.link(pending, destination)  # Atomically publish without overwriting another backup.
        finally:
            if pending.exists():
                pending.unlink()
    return {"status": "BACKED_UP", "path": str(destination), "sha256": checksum(destination),
            "artifacts": len(artifacts), "commits": len(manifest["commits"]), "encrypted": True,
            "snapshot_started_at": snapshot_started_at, "snapshot_completed_at": snapshot_completed_at,
            "completed_at": time.time(), "incomplete_runs": len(incomplete), "uncheckpointed_progress_included": False}


def prune_backups(directory: Path, archives: list[dict], now: float) -> tuple[list[dict], list[str]]:
    """Only remove recorded, unchanged archives older than seven days, retaining the newest one."""
    if directory.is_symlink() or directory.resolve() != directory.absolute():
        raise FactoryError("NOT_AUTHORIZED", "Backup directory cannot be redirected")
    latest = max((item["snapshot_started_at"] for item in archives), default=0)
    kept, removed = [], []
    for item in archives:
        path = Path(item["path"])
        if (item["snapshot_started_at"] >= now - 7 * 86400 or item["snapshot_started_at"] == latest
                or path.parent != directory or not re.fullmatch(r"factory-[0-9a-f]{32}\.sfmcp", path.name)
                or not path.is_file() or path.is_symlink() or checksum(path) != item["sha256"]):
            kept.append(item)
            continue
        path.unlink()
        removed.append(path.name)
    return kept, removed


def restore_backup(source: Path, destination: Path, key_file: Path) -> dict:
    if destination.exists() and any(destination.iterdir()):
        raise FactoryError("RESTORE_CONFLICT", "Restore requires an empty destination; existing state was not changed")
    destination.parent.mkdir(parents=True, exist_ok=True)
    key = backup_key(key_file)
    with tempfile.TemporaryDirectory(prefix="restore-", dir=destination.parent) as temporary:
        staging = Path(temporary)
        decrypted = staging / "contents.tar"
        decrypt(source, decrypted, key)  # Verify authentication before processing archive entries.
        restored = staging / "state"
        restored.mkdir()
        seen, total = set(), 0
        with tarfile.open(decrypted, "r:") as tar:
            for member in tar:
                name = PurePosixPath(member.name)
                if (member.name in seen or not member.isfile() or name.is_absolute()
                        or ".." in name.parts or "\\" in member.name or ":" in member.name
                        or not (member.name in {"state.db", "manifest.json"}
                                or member.name.startswith(("artifacts/", "commits/")))):
                    raise FactoryError("INVALID_BACKUP", "Archive includes an unsafe or duplicate entry")
                seen.add(member.name)
                total += member.size
                if total > 64 * 1024**3:
                    raise FactoryError("INVALID_BACKUP", "Backup exceeds the supported restore size")
                path = restored.joinpath(*name.parts)
                path.parent.mkdir(parents=True, exist_ok=True)
                with tar.extractfile(member) as src, path.open("xb") as dst:
                    shutil.copyfileobj(src, dst, 1_048_576)
        manifest = json.loads((restored / "manifest.json").read_text(encoding="utf-8"))
        if manifest.get("schema_version") != 1 or set(manifest["files"]) != seen - {"manifest.json"}:
            raise FactoryError("INVALID_BACKUP", "Backup manifest does not match its files")
        for name, expected in manifest["files"].items():
            if checksum(restored / name) != expected:
                raise FactoryError("EVIDENCE_MISMATCH", "Backup content checksum failed")
        with closing(sqlite3.connect(restored / "state.db")) as db:
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise FactoryError("INVALID_BACKUP", "Restored database integrity check failed")
            for job_id, commit in manifest["commits"].items():
                if (not re.fullmatch(r"JOB-[A-Za-z0-9_.-]+", job_id)
                        or not SHA.fullmatch(commit.get("sha", ""))
                        or commit.get("bundle") not in manifest["files"]
                        or not commit["bundle"].startswith("commits/")):
                    raise FactoryError("INVALID_BACKUP", "Invalid checkpoint manifest")
                private = restored / "workspaces" / ("restored-" + job_id)
                private.mkdir(parents=True)
                git(private, "clone", "--", str(restored / commit["bundle"]), str(private / "repo"))
                sha = git(private / "repo", "rev-parse", "HEAD")
                if sha != commit["sha"]:
                    raise FactoryError("EVIDENCE_MISMATCH", "Restored commit differs from its recorded result")
                row = db.execute("SELECT result_json FROM jobs WHERE job_id=?", (job_id,)).fetchone()
                result = json.loads(row[0])
                result["checkpoint_repository"] = str(destination / "workspaces" / private.name / "repo")
                db.execute("UPDATE jobs SET result_json=? WHERE job_id=?", (json.dumps(result), job_id))
            db.execute("UPDATE jobs SET status='BLOCKED',version=version+1 WHERE status IN ('RUNNING','VERIFYING','CANCEL_REQUESTED')")
            restore_record = {"status": "RECONCILIATION_REQUIRED", "restored_at": time.time(),
                "possible_loss_after": manifest.get("snapshot_started_at"),
                "snapshot_completed_at": manifest.get("snapshot_completed_at"),
                "incomplete_runs": manifest.get("incomplete_runs", []), "uncheckpointed_progress_included": False}
            for key, value in (("dispatch_paused", True), ("restoration", restore_record)):
                db.execute("INSERT INTO runtime_control VALUES(?,?,?) ON CONFLICT(key) DO UPDATE "
                           "SET value_json=excluded.value_json,updated_at=excluded.updated_at",
                           (key, json.dumps(value), time.time()))
            db.commit()
        if destination.exists():
            destination.rmdir()  # It was verified empty; never overwrite another installation.
        restored.replace(destination)
    return {"status": "RESTORED", "state_dir": str(destination), "dispatch_paused": True,
            "recovery": restore_record, "next_action":
            "Reconnect projects and credentials, compare remote results and loss window, then explicitly unpause"}
