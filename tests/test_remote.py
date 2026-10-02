import tempfile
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
                               "head": {"sha": sha}, "body": marker}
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

