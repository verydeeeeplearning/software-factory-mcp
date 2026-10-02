import hashlib
import json
import os
import re
import shutil
import sqlite3
import tarfile
import tempfile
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
    key = path.read_bytes()
    if len(key) != 32:
        raise FactoryError("INVALID_INPUT", "Backup key must contain 32 bytes")
    return key


def encrypt(source: Path, destination: Path, key: bytes) -> None:
    nonce = os.urandom(12)
    header = MAGIC + nonce
    cipher = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
    cipher.authenticate_additional_data(header)
    with source.open("rb") as src, destination.open("xb") as dst:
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


def create_backup(store: Store, state_dir: Path, destination: Path, key_file: Path) -> dict:
    if destination.exists():
        raise FactoryError("BACKUP_EXISTS", "Backup destination already exists")
    destination.parent.mkdir(parents=True, exist_ok=True)
    key = backup_key(key_file, create=True)
    with tempfile.TemporaryDirectory(prefix="backup-", dir=state_dir) as temporary:
        staging = Path(temporary)
        db_file = staging / "state.db"
        store.backup(db_file)
        snapshot = Store(db_file)
        with closing(snapshot.connect()) as db:
            artifacts = [row_data(r) for r in db.execute("SELECT * FROM artifacts")]
            jobs = [row_data(r) for r in db.execute("SELECT * FROM jobs")]
        manifest = {"schema_version": 1, "files": {"state.db": checksum(db_file)},
                    "commits": {}, "original_state_dir": str(state_dir.resolve())}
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
            pending.replace(destination)
        finally:
            if pending.exists():
                pending.unlink()
    return {"status": "BACKED_UP", "path": str(destination), "sha256": checksum(destination),
            "artifacts": len(artifacts), "commits": len(manifest["commits"]), "encrypted": True}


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
            db.commit()
        if destination.exists():
            destination.rmdir()  # It was verified empty; never overwrite another installation.
        restored.replace(destination)
    return {"status": "RESTORED", "state_dir": str(destination), "next_action":
            "Reconnect projects and credentials, inspect loss window, and reconcile before resuming"}
