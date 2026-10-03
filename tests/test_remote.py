import tempfile
import copy
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from opsctl.errors import FactoryError
from opsctl.github import GitHub
from opsctl.models import GitHubConfig


class RemoteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="factory-remote-")
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.path = Path(self.tmp.name) / "app.pem"
        self.path.write_bytes(key.private_bytes(serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        self.cfg = GitHubConfig(owner="fixture", repository="example", app_id=1,
            installation_id=2, private_key_file=self.path, required_checks=["tests"])

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def token():
        return {"token": "fake-installation-token", "expires_at":
                (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}

    def test_lost_pr_response_reconciles_existing_pr(self):
        sha = "a" * 40
        state = {"pr": None, "creates": 0}
        marker = GitHub.marker("pr", "JOB-one", sha)

        def handle(request):
            if "access_tokens" in request.url.path:
                return httpx.Response(201, json=self.token())
            if request.url.path.endswith("/pulls"):
                if request.method == "GET":
                    return httpx.Response(200, json=[state["pr"]] if state["pr"] else [])
                state["creates"] += 1
                state["pr"] = {"number": 7, "html_url": "https://github.com/fixture/example/pull/7",
                               "head": {"sha": sha}, "base": {"ref": "main"}, "body": marker}
                raise httpx.ReadTimeout("injected response loss")
            if "/git/ref/" in request.url.path:
                return httpx.Response(200, json={"object": {"sha": sha}})
            raise AssertionError(request.url.path)

        client = GitHub(self.cfg, transport=httpx.MockTransport(handle))
        try:
            with self.assertRaises(FactoryError):
                client.draft_pr("JOB-one", sha, "factory/job-one", "main", "Fix", "Evidence")
            result = client.draft_pr("JOB-one", sha, "factory/job-one", "main", "Fix", "Evidence")
            self.assertEqual(7, result["number"])
            self.assertEqual(1, state["creates"])
        finally:
            client.close()

    def test_ci_does_not_accept_other_sha_or_skipped_tests(self):
        sha = "a" * 40
        state = {"check_sha": "b" * 40, "conclusion": "success"}

        def handle(request):
            if "access_tokens" in request.url.path:
                return httpx.Response(201, json=self.token())
            return httpx.Response(200, json={"check_runs": [{"name": "tests", "head_sha": state["check_sha"],
                "status": "completed", "conclusion": state["conclusion"]}]})

        client = GitHub(self.cfg, transport=httpx.MockTransport(handle))
        try:
            self.assertEqual("pending", client.ci(sha)["status"])
            state["check_sha"] = sha
            state["conclusion"] = "skipped"
            self.assertEqual("failed", client.ci(sha)["status"])
            state["conclusion"] = "success"
            self.assertEqual("green", client.ci(sha)["status"])
        finally:
            client.close()

    def test_cancel_between_remote_reads_and_post_prevents_pr_creation(self):
        sha = "a" * 40
        writes = []
        def handle(request):
            if "access_tokens" in request.url.path:
                return httpx.Response(201, json=self.token())
            if request.method == "POST":
                writes.append(request.url.path)
                raise AssertionError("Cancelled intent must not POST")
            if request.url.path.endswith("/pulls"):
                return httpx.Response(200, json=[])
            return httpx.Response(200, json={"object": {"sha": sha}})
        client = GitHub(self.cfg, transport=httpx.MockTransport(handle))
        try:
            def cancelled():
                raise FactoryError("CANCELLED", "Cancelled after the branch read")
            with self.assertRaises(FactoryError) as error:
                client.draft_pr("JOB-one", sha, "factory/job-one", "main", "Fix", "Evidence", before_create=cancelled)
            self.assertEqual("CANCELLED", error.exception.code)
            self.assertEqual([], writes)
        finally:
            client.close()

    def test_plan_approval_is_bound_to_actor_digest_and_expiry(self):
        digest = "a" * 64
        now = datetime.now(timezone.utc).replace(microsecond=0)
        comment = {"user": {"id": 7, "type": "User"}, "body": f"/factory-approve {digest}",
                   "created_at": now.isoformat(), "updated_at": now.isoformat(), "html_url": "https://github.com/fixture/example/issues/1#issuecomment-1"}
        state = {"body": "Immutable plan\n\n" + GitHub.marker("plan", "PLAN-one", digest), "comment": comment}

        def handle(request):
            if "access_tokens" in request.url.path:
                return httpx.Response(201, json=self.token())
            if request.url.path.endswith("/comments"):
                return httpx.Response(200, json=[state["comment"]])
            return httpx.Response(200, json={"state": "open", "body": state["body"]})

        client = GitHub(self.cfg, transport=httpx.MockTransport(handle))
        try:
            def approved():
                return client.plan_approvals(1, "PLAN-one", digest, {7}, 60, now.timestamp() - 1000, "Immutable plan")
            self.assertEqual(7, approved()[0]["actor_id"])
            for changes in ({"user": {"id": 8, "type": "User"}}, {"user": {"id": 7, "type": "Bot"}},
                            {"updated_at": (now + timedelta(seconds=1)).isoformat()},
                            {"created_at": (now - timedelta(minutes=2)).isoformat(), "updated_at": (now - timedelta(minutes=2)).isoformat()}):
                state["comment"] = {**copy.deepcopy(comment), **changes}
                self.assertEqual([], approved())
            state["comment"] = comment
            state["body"] = GitHub.marker("plan", "PLAN-other", digest)
            self.assertEqual([], approved())
            state["body"] = "Altered plan\n\n" + GitHub.marker("plan", "PLAN-one", digest)
            self.assertEqual([], approved())
        finally:
            client.close()


    def test_expired_token_refreshes_once_and_errors_are_classified_without_leaking_it(self):
        state = {"tokens": 0, "status": 401}

        def handle(request):
            if "access_tokens" in request.url.path:
                state["tokens"] += 1
                return httpx.Response(201, json={**self.token(), "token": f"token-{state['tokens']}"})
            if request.headers["Authorization"] == "Bearer token-1":
                return httpx.Response(401)
            return httpx.Response(state["status"], json={"object": {"sha": "a" * 40}})

        client = GitHub(self.cfg, transport=httpx.MockTransport(handle))
        try:
            state["status"] = 200
            self.assertEqual("a" * 40, client.head("main"))
            self.assertEqual(2, state["tokens"])  # One refresh after the 401.
            for status, code, retryable in ((403, "NOT_AUTHORIZED", False), (429, "GITHUB_UNAVAILABLE", True),
                                            (502, "GITHUB_UNAVAILABLE", True)):
                state["status"] = status
                with self.assertRaises(FactoryError) as error:
                    client.head("main")
                self.assertEqual((code, retryable), (error.exception.code, error.exception.retryable))
                self.assertNotIn("token-", str(error.exception))
        finally:
            client.close()

    def test_release_token_dispatches_only_the_registered_workflow_and_parses_deployments(self):
        import json
        seen = []

        def handle(request):
            seen.append(request)
            if "access_tokens" in request.url.path:
                return httpx.Response(201, json=self.token())
            if request.url.path.endswith("/dispatches"):
                return httpx.Response(204)
            if request.url.path.endswith("/deployments"):
                return httpx.Response(200, json=[{"sha": "a" * 40, "created_at": "2026-10-03T00:00:00Z",
                                                  "payload": {"release_digest": "d"}}, {"sha": "b" * 40, "payload": "x"}])
            return httpx.Response(404)

        client = GitHub(self.cfg, transport=httpx.MockTransport(handle), purpose="release")
        try:
            client.dispatch_workflow(".github/workflows/deploy.yml", "main", {"release_id": "REL-1"})
            deployments = client.deployments("production")
        finally:
            client.close()
        permissions = json.loads(seen[0].content)["permissions"]
        self.assertEqual("write", permissions["actions"])
        self.assertNotIn("workflows", permissions)
        self.assertNotIn("pull_requests", permissions)
        self.assertEqual("read", permissions["contents"])
        self.assertEqual("/repos/fixture/example/actions/workflows/deploy.yml/dispatches", seen[1].url.path)
        self.assertEqual({"ref": "main", "inputs": {"release_id": "REL-1"}}, json.loads(seen[1].content))
        self.assertEqual("production", seen[2].url.params["environment"])
        self.assertEqual({"release_digest": "d"}, deployments[0]["payload"])
        self.assertEqual(({}, float("inf")), (deployments[1]["payload"], deployments[1]["created_at"]))
