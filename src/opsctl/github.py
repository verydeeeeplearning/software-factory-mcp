"""Controller-only GitHub App authentication and idempotent shared records."""
import time
from datetime import datetime, timezone
from typing import Callable
from urllib.parse import quote

import httpx
import jwt

from opsctl.errors import FactoryError
from opsctl.models import GitHubConfig
from opsctl.workspace import SHA

PERMISSIONS = {
    "development": {"contents": "write", "issues": "write", "pull_requests": "write", "checks": "read", "actions": "read"},
    # Release tokens can dispatch the registered workflow but cannot write code or workflow files.
    "release": {"contents": "read", "issues": "write", "checks": "read", "actions": "write", "deployments": "read"},
}


class GitHub:
    def __init__(self, config: GitHubConfig, *, transport: httpx.BaseTransport | None = None,
                 purpose: str = "development"):
        self.config = config
        self.permissions = PERMISSIONS[purpose]
        self.http = httpx.Client(base_url="https://api.github.com", timeout=20, transport=transport,
            follow_redirects=False, headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2026-03-10"})
        self.token: str | None = None
        self.token_until = 0.0

    def close(self):
        self.http.close()

    @property
    def repository_path(self) -> str:
        return f"/repos/{self.config.owner}/{self.config.repository}"

    def installation_token(self, *, refresh: bool = False) -> str:
        if self.token and self.token_until > time.time() + 60 and not refresh:
            return self.token
        path = self.config.private_key_file
        if path.is_symlink() or not path.is_file():
            raise FactoryError("AUTH_REQUIRED", "GitHub App key is unavailable")
        now = int(time.time())
        try:
            signed = jwt.encode({"iat": now - 60, "exp": now + 540, "iss": str(self.config.app_id)},
                                path.read_bytes(), algorithm="RS256")
            response = self.http.post(f"/app/installations/{self.config.installation_id}/access_tokens",
                headers={"Authorization": f"Bearer {signed}"},
                json={"repositories": [self.config.repository], "permissions": self.permissions})
        except (OSError, ValueError, jwt.PyJWTError, httpx.HTTPError) as exc:
            raise FactoryError("AUTH_REQUIRED", "GitHub App authentication failed") from exc
        self._check(response)
        data = response.json()
        if not isinstance(data.get("token"), str):
            raise FactoryError("AUTH_REQUIRED", "GitHub did not return an installation token")
        from datetime import datetime
        self.token = data["token"]
        self.token_until = datetime.fromisoformat(data["expires_at"].replace("Z", "+00:00")).timestamp()
        return self.token

    @staticmethod
    def _check(response: httpx.Response) -> None:
        if response.status_code in (401, 403):
            raise FactoryError("NOT_AUTHORIZED", "GitHub denied the controller's request")
        if response.status_code == 429 or response.status_code >= 500:
            raise FactoryError("GITHUB_UNAVAILABLE", "GitHub is temporarily unavailable", retryable=True)
        if not 200 <= response.status_code < 300:
            raise FactoryError("GITHUB_ERROR", f"GitHub returned HTTP {response.status_code}")

    def request(self, method: str, path: str, *, params=None, data=None, refresh: bool = False,
                allow_missing: bool = False, before_send: Callable[[], None] | None = None):
        try:
            token = self.installation_token(refresh=refresh)
            if before_send:
                before_send()
            response = self.http.request(method, path, params=params, json=data,
                headers={"Authorization": f"Bearer {token}"})
        except httpx.HTTPError as exc:
            raise FactoryError("GITHUB_UNAVAILABLE", "GitHub response is uncertain; reconcile before retry", retryable=True) from exc
        if response.status_code == 401 and not refresh:
            return self.request(method, path, params=params, data=data, refresh=True, allow_missing=allow_missing, before_send=before_send)
        if method == "GET" and allow_missing and response.status_code == 404:
            return None
        self._check(response)
        return response.json() if response.content else None

    def list_pages(self, path: str, *, params: dict | None = None) -> list[dict]:
        result = []
        for page in range(1, 101):
            items = self.request("GET", path, params={**(params or {}), "per_page": 100, "page": page})
            if not isinstance(items, list):
                raise FactoryError("GITHUB_ERROR", "GitHub returned an unexpected collection")
            result.extend(items)
            if len(items) < 100:
                return result
        raise FactoryError("GITHUB_ERROR", "GitHub collection exceeds its reconciliation limit")

    def head(self, branch: str) -> str:
        data = self.request("GET", f"{self.repository_path}/git/ref/heads/{quote(branch, safe='')}")
        sha = data.get("object", {}).get("sha", "")
        if not SHA.fullmatch(sha):
            raise FactoryError("GITHUB_ERROR", "GitHub returned an invalid commit")
        return sha

    def optional_head(self, branch: str) -> str | None:
        data = self.request("GET", f"{self.repository_path}/git/ref/heads/{quote(branch, safe='')}", allow_missing=True)
        if data is None:
            return None
        sha = data.get("object", {}).get("sha", "")
        if not SHA.fullmatch(sha):
            raise FactoryError("GITHUB_ERROR", "GitHub returned an invalid commit")
        return sha

    @staticmethod
    def marker(kind: str, identity: str, digest: str) -> str:
        return f"<!-- software-factory:{kind}:{identity}:{digest} -->"

    def plan_issue(self, plan_id: str, digest: str, title: str, body: str) -> dict:
        return self.shared_issue("plan", plan_id, digest, title, body)

    def shared_issue(self, kind: str, identity: str, digest: str, title: str, body: str) -> dict:
        marker = self.marker(kind, identity, digest)
        for issue in self.list_pages(f"{self.repository_path}/issues", params={"state": "all"}):
            if marker in (issue.get("body") or "") and "pull_request" not in issue:
                if issue["body"] != body + "\n\n" + marker:
                    raise FactoryError("EVIDENCE_MISMATCH", "Shared plan content was changed")
                return issue
        return self.request("POST", f"{self.repository_path}/issues", data={"title": title[:200], "body": body + "\n\n" + marker})

    def plan_decisions(self, *args) -> list[dict]:
        return self.decisions("plan", *args)

    def decisions(self, kind: str, issue_number: int, identity: str, digest: str,
                  allowed_actor_ids: set[int], ttl_seconds: int, not_before: float,
                  expected_body: str) -> list[dict]:
        """Approve/reject commands by allowed human actors, bound to the exact digest and unedited."""
        issue = self.request("GET", f"{self.repository_path}/issues/{issue_number}")
        if (issue.get("state") != "open"
                or issue.get("body") != expected_body + "\n\n" + self.marker(kind, identity, digest)):
            return []
        decisions = []
        now = datetime.now(timezone.utc).timestamp()
        commands = {f"/factory-approve {digest}": "approve", f"/factory-reject {digest}": "reject"}
        for comment in self.list_pages(f"{self.repository_path}/issues/{issue_number}/comments"):
            user = comment.get("user") or {}
            actor_id = user.get("id")
            decision = commands.get((comment.get("body") or "").strip())
            if user.get("type") == "User" and actor_id in allowed_actor_ids and decision:
                try:
                    created = datetime.fromisoformat(comment["created_at"].replace("Z", "+00:00")).timestamp()
                    updated = datetime.fromisoformat(comment["updated_at"].replace("Z", "+00:00")).timestamp()
                except (KeyError, ValueError, TypeError):
                    continue
                # Edits cannot create a fresh decision with an old actor/timestamp.
                if created == updated and not_before <= created <= now < created + ttl_seconds:
                    decisions.append({"actor_id": actor_id, "decision": decision, "decided_at": created,
                                      "expires_at": created + ttl_seconds, "source_ref": comment["html_url"]})
        return decisions

    def plan_approvals(self, *args) -> list[dict]:
        return [d for d in self.plan_decisions(*args) if d["decision"] == "approve"]

    def draft_pr(self, job_id: str, result_sha: str, branch: str, base: str, title: str, body: str,
                 before_create: Callable[[], None] | None = None) -> dict:
        if not branch.startswith("factory/") or not SHA.fullmatch(result_sha):
            raise FactoryError("NOT_AUTHORIZED", "Only verified automation branches can be published")
        found = self.find_pr(job_id, result_sha, branch, base)
        if found:
            return found
        marker = self.marker("pr", job_id, result_sha)
        if self.head(branch) != result_sha:
            raise FactoryError("EVIDENCE_MISMATCH", "Remote branch does not match the verified result")
        return self.request("POST", f"{self.repository_path}/pulls", data={
            "head": branch, "base": base, "title": title[:200], "body": body + "\n\n" + marker, "draft": True}, before_send=before_create)

    def find_pr(self, job_id: str, result_sha: str, branch: str, base: str) -> dict | None:
        marker = self.marker("pr", job_id, result_sha)
        existing = self.list_pages(f"{self.repository_path}/pulls", params={"state": "all", "head": f"{self.config.owner}:{branch}"})
        matches = []
        for pr in existing:
            if marker in (pr.get("body") or "") and pr.get("head", {}).get("sha") == result_sha:
                if (pr.get("base", {}).get("ref") != base or type(pr.get("number")) is not int
                        or pr.get("html_url") != f"https://github.com/{self.config.owner}/{self.config.repository}/pull/{pr['number']}"):
                    raise FactoryError("EVIDENCE_MISMATCH", "PR target differs from the registered intent")
                matches.append(pr)
        if len(matches) > 1:
            raise FactoryError("EVIDENCE_MISMATCH", "Multiple PRs match one publication intent")
        return matches[0] if matches else None

    @staticmethod
    def _workflow_file(workflow: str) -> str:
        return quote(workflow.rsplit("/", 1)[-1], safe="")

    def dispatch_workflow(self, workflow: str, ref: str, inputs: dict[str, str],
                          before_send: Callable[[], None] | None = None) -> None:
        self.request("POST", f"{self.repository_path}/actions/workflows/{self._workflow_file(workflow)}/dispatches",
                     data={"ref": ref, "inputs": inputs}, before_send=before_send)

    def workflow_runs(self, workflow: str, ref: str) -> list[dict]:
        data = self.request("GET", f"{self.repository_path}/actions/workflows/{self._workflow_file(workflow)}/runs",
                            params={"event": "workflow_dispatch", "branch": ref, "per_page": 100})
        return [{key: run.get(key) for key in ("id", "display_title", "path", "head_branch", "event", "status",
                                                "conclusion", "html_url")} for run in data.get("workflow_runs", [])]

    def deployments(self, environment: str) -> list[dict]:
        result = []
        for item in self.list_pages(f"{self.repository_path}/deployments", params={"environment": environment}):
            try:
                created = datetime.fromisoformat(item["created_at"].replace("Z", "+00:00")).timestamp()
            except (KeyError, ValueError, TypeError, AttributeError):
                created = float("inf")  # Unknown time is treated as new, so it is checked.
            payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
            result.append({"sha": item.get("sha"), "created_at": created, "payload": payload})
        return result

    def ci(self, result_sha: str) -> dict:
        if not SHA.fullmatch(result_sha):
            raise FactoryError("INVALID_INPUT", "Invalid CI commit")
        required = set(self.config.required_checks)
        if not required:
            return {"status": "unknown", "reason": "No required checks are registered", "result_sha": result_sha}
        checks = {}
        for page in range(1, 101):
            response = self.request("GET", f"{self.repository_path}/commits/{result_sha}/check-runs",
                                    params={"per_page": 100, "page": page, "filter": "latest"})
            runs = response.get("check_runs", [])
            for run in runs:
                if run.get("head_sha") == result_sha:
                    checks[run["name"]] = run
            if len(runs) < 100:
                break
        missing = required - checks.keys()
        failed = [name for name in required & checks.keys() if checks[name].get("status") == "completed"
                  and checks[name].get("conclusion") != "success"]
        pending = [name for name in required & checks.keys() if checks[name].get("status") != "completed"]
        return {"status": "failed" if failed else "pending" if missing or pending else "green",
                "result_sha": result_sha, "missing": sorted(missing), "failed": failed,
                "checks": [{"name": n, "url": checks[n].get("html_url"), "conclusion": checks[n].get("conclusion")}
                           for n in sorted(required & checks.keys())]}
