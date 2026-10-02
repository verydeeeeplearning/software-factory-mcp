import hashlib
import json
import re
from pathlib import Path

from opsctl.errors import FactoryError
from opsctl.state import Store, identifier
from opsctl.workspace import git

SECRET_PATTERNS = (
    re.compile(r"\b(?:sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    re.compile(r"(?i)\b(?:Bearer|Basic)\s+[A-Za-z0-9+/_=.-]{16,}"),
    re.compile(r'(?i)(?:api[_-]?key|access[_-]?token|client[_-]?secret|password)\s*[:=]\s*[\"\']?[^\s\"\']{12,}'),
)


def redact(value: str) -> str:
    value = re.sub(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----[\s\S]*?"
                   r"-----END (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----", "[REDACTED PRIVATE KEY]", value)
    for pattern in SECRET_PATTERNS:
        value = pattern.sub("[REDACTED]", value)
    return value


def scan_commits(worktree: Path, base_sha: str, result_sha: str) -> dict:
    # ponytail: built-in known-credential rules; require the registered scanner before remote publication.
    commits = git(worktree, "rev-list", f"{base_sha}..{result_sha}").splitlines()
    for sha in commits:
        patch = git(worktree, "show", "--format=", "--no-ext-diff", "--no-textconv", sha, "--")
        if any(pattern.search(patch) for pattern in SECRET_PATTERNS):
            raise FactoryError("SECRET_DETECTED", "Credential pattern found in introduced commit history")
    return {"passed": True, "scanner": "built-in-known-credentials", "commits_scanned": len(commits),
            "publication_gate": "registered_scanner_required"}


class Artifacts:
    def __init__(self, state_dir: Path, store: Store):
        self.root = state_dir / "artifacts"
        self.root.mkdir(parents=True, exist_ok=True)
        self.store = store

    def write(self, job_id: str, kind: str, data: str | dict, run_id: str | None = None) -> str:
        text = json.dumps(data, ensure_ascii=False, indent=2) if isinstance(data, dict) else data
        encoded = redact(text).encode("utf-8")
        if len(encoded) > 2_000_000:
            raise FactoryError("ARTIFACT_TOO_LARGE", "Artifact exceeds its size limit")
        directory = self.root / job_id
        directory.mkdir(exist_ok=True)
        name = identifier("FILE") + ".txt"
        path = directory / name
        path.write_bytes(encoded)
        checksum = hashlib.sha256(encoded).hexdigest()
        return self.store.artifact(job_id, str(path.relative_to(self.root)), checksum, len(encoded), kind, run_id)

    def read(self, job_id: str, artifact_id: str, cursor: int) -> dict:
        artifact = next((a for a in self.store.artifacts(job_id) if a["artifact_id"] == artifact_id), None)
        if artifact is None:
            raise FactoryError("NOT_FOUND", "Artifact was not found")
        path = self.root / artifact["relative_path"]
        if path.is_symlink() or not path.resolve().is_relative_to(self.root.resolve()):
            raise FactoryError("NOT_AUTHORIZED", "Artifact path escapes its storage root")
        content = path.read_bytes()
        if len(content) != artifact["size"] or hashlib.sha256(content).hexdigest() != artifact["checksum"]:
            raise FactoryError("EVIDENCE_MISMATCH", "Artifact checksum or length changed")
        # Character pagination avoids splitting a UTF-8 sequence at a byte boundary.
        text = content.decode("utf-8")
        chunk = text[cursor:cursor + 16000]
        return {"artifact_id": artifact_id, "text": chunk,
                "next_cursor": cursor + len(chunk) if cursor + len(chunk) < len(text) else None,
                "checksum": artifact["checksum"]}
