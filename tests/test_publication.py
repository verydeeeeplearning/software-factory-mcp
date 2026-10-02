import asyncio
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from opsctl.errors import FactoryError
from opsctl import config, worker
from opsctl.engine import Engine
from opsctl.state import Store
from opsctl.models import Command, GitHubConfig
from opsctl.publication import prepare_publish, scanner, publish
from opsctl.workspace import prepare, head, commit_result, git
from support import fixture, plan_result, save_config


class PublicationTests(unittest.TestCase):
    def publication_run(self, root, project):
        store = Store(root / "state" / "state.db")
        store.register(project)
        store.enqueue(project.project_id, "local-operator", "plan", "publication-fixture", {"objective": "Fixture"})
        return store, store.claim("test", 60, {project.project_id: 2})

    def test_lost_push_and_pr_response_are_observed_after_cancel_without_reposting(self):
        with tempfile.TemporaryDirectory(prefix="factory-remote-window-") as tmp:
            root = Path(tmp);project = fixture(root);base = head(project)
            project.allowed_remote = "https://github.com/fixture/example.git"
            project.github = GitHubConfig(owner="fixture", repository="example", app_id=1,
                installation_id=2, private_key_file=root / "absent.pem")
            project.publication_scanner = Command(id="scan", argv=[sys.executable, "-c", "pass"])
            source = prepare(project, root / "state", "RUN-source", base)
            (source / "example.py").write_text("def add(a,b):\n    return a+b\n")
            sha = commit_result(source, project.allowed_paths, project.forbidden_paths)
            store, run = self.publication_run(root, project)
            client = Mock()
            client.head.return_value = base
            branches, pushes = {}, []
            client.optional_head.side_effect = branches.get
            client.installation_token.return_value = "token-only-in-environment"
            pr = {"number": 7, "html_url": "https://github.com/fixture/example/pull/7"}
            def lost_push(path, *args, **kwargs):
                if "push" in args:
                    pushes.append(args)
                    branches[args[-1].split(":refs/heads/")[1]] = sha
                    raise FactoryError("GIT_ERROR", "Injected response loss after remote push")
                return git(path, *args, **kwargs)
            def lost_pr(*args, **kwargs):
                kwargs["before_create"]()
                current = store.job(run["job_id"])
                store.cancel(run["job_id"], current["version"], "Cancel during response loss")
                raise FactoryError("GITHUB_UNAVAILABLE", "Injected PR response loss", retryable=True)
            client.draft_pr.side_effect = lost_pr
            with patch("opsctl.publication.git", new=lost_push):
                with self.assertRaises(FactoryError):
                    publish(project, root / "state", run["job_id"], source, base, sha, "Evidence",
                        lambda: store.fence(run["job_id"], run["generation"]), client=client,
                        store=store, generation=run["generation"], run_id=run["run_id"])
            self.assertEqual(1, len(pushes))
            self.assertEqual(["DONE", "PENDING"], [op["status"] for op in store.external_operations(run["job_id"])])
            store.change(run["job_id"], "CANCELLED")
            store.finish_run(run["run_id"], {"error_code": "CANCELLED"})
            before = store.job(run["job_id"])
            with store.transaction() as db:
                db.execute("UPDATE operations SET updated_at=0 WHERE method='external:pr'")
            engine = Engine(config.settings(save_config(root, project)))
            observer = Mock()
            observer.find_pr.return_value = pr
            with patch("opsctl.engine.GitHub", return_value=observer):
                engine.poll_external()
            observer.draft_pr.assert_not_called()
            self.assertEqual("CANCELLED", store.job(run["job_id"])["status"])
            self.assertEqual(before["version"], store.job(run["job_id"])["version"])
            self.assertEqual(["DONE", "DONE"], [op["status"] for op in store.external_operations(run["job_id"])])
            self.assertEqual(7, store.publication(run["job_id"])["pr_number"])
            self.assertEqual("unknown", store.publication(run["job_id"])["ci"]["status"])

    def test_cached_start_is_fast_and_execution_rechecks_revocation(self):
        with tempfile.TemporaryDirectory(prefix="factory-approval-") as tmp:
            root = Path(tmp);project = fixture(root)
            project.allowed_remote = "https://github.com/fixture/example.git"
            git(project.repository, "remote", "add", "origin", project.allowed_remote)
            project.github = GitHubConfig(owner="fixture", repository="example", app_id=1, installation_id=2,
                private_key_file=root / "absent.pem", plan_approver_ids=[7])
            project.delegations = []
            engine = Engine(config.settings(save_config(root, project)))
            client = Mock()
            client.plan_issue.return_value = {"number": 1, "html_url": "https://github.com/fixture/example/issues/1"}
            engine.handle("factory_plan", {"project_id": "fixture", "objective": "Fix add", "request_id": "plan"})
            planning = engine.store.claim("test", 30, {"fixture": 2})
            with patch("opsctl.engine.GitHub", return_value=client), patch("opsctl.worker.execute", new=AsyncMock(return_value=(plan_result(), {"exit_code": 0}))):
                asyncio.run(engine.execute(planning))
            refs = engine.store.job(planning["job_id"])["result"]["plan_result"]
            request = {"plan_id": refs["plan_id"], "plan_version": 1, "idempotency_key": "start"}
            missing = engine.handle("factory_start", request)
            self.assertEqual("APPROVAL_REQUIRED", missing["error"]["code"])
            client.plan_approvals.return_value = [{"actor_id": 7, "expires_at": time.time() + 60,
                "source_ref": "https://github.com/fixture/example/issues/1#issuecomment-1"}]
            with patch("opsctl.engine.GitHub", return_value=client):
                engine.poll_approvals()
            with patch("opsctl.engine.GitHub", side_effect=AssertionError("Start must not wait on network")):
                accepted = engine.handle("factory_start", request)
            self.assertEqual("QUEUED", accepted["status"])
            client.plan_approvals.return_value = []
            coding = AsyncMock()
            with patch("opsctl.engine.GitHub", return_value=client), patch("opsctl.worker.execute", new=coding):
                asyncio.run(engine.execute(engine.store.claim("test", 30, {"fixture": 2})))
            coding.assert_not_called()
            self.assertEqual("BLOCKED", engine.store.job(accepted["job_id"])["status"])

    def test_trusted_publish_clone_and_required_scanner(self):
        with tempfile.TemporaryDirectory(prefix="factory-publish-") as tmp:
            root = Path(tmp);project = fixture(root);base = head(project)
            worktree = prepare(project, root / "state", "RUN-test", base)
            (worktree / "example.py").write_text("def add(a,b):\n    return a+b\n")
            sha = commit_result(worktree, project.allowed_paths, project.forbidden_paths)
            published = prepare_publish(project, root / "state", "JOB-test", worktree, base, sha)
            self.assertEqual(sha, git(published, "rev-parse", "HEAD"))
            self.assertNotEqual(worktree, published)
            with self.assertRaises(FactoryError) as error:
                scanner(project, published, base, sha)
            self.assertEqual("SCANNER_REQUIRED", error.exception.code)
            with self.assertRaises(FactoryError):
                prepare_publish(project, root / "state", "../escape", worktree, base, sha)

    def test_publisher_scans_before_token_and_never_places_token_in_git_arguments(self):
        with tempfile.TemporaryDirectory(prefix="factory-publish-") as tmp:
            root = Path(tmp);project = fixture(root);base = head(project)
            project.allowed_remote = "https://github.com/fixture/example.git"
            project.github = GitHubConfig(owner="fixture", repository="example", app_id=1,
                                         installation_id=2, private_key_file=root / "absent.pem")
            project.publication_scanner = Command(id="scan", argv=[sys.executable, "-c", "import sys;sys.exit(1)"])
            worktree = prepare(project, root / "state", "RUN-publish", base)
            (worktree / "example.py").write_text("def add(a,b):\n    return a+b\n")
            sha = commit_result(worktree, project.allowed_paths, project.forbidden_paths)
            store, run = self.publication_run(root, project)
            options = {"store": store, "generation": run["generation"], "run_id": run["run_id"]}
            client = Mock()
            client.head.return_value = base
            branches = {}
            client.optional_head.side_effect = branches.get
            client.installation_token.return_value = "test-token-only-in-environment"
            client.draft_pr.return_value = {"number": 7, "html_url": "https://github.com/fixture/example/pull/7"}
            client.ci.return_value = {"status": "pending", "result_sha": sha}
            with self.assertRaises(FactoryError):
                publish(project, root / "state", run["job_id"], worktree, base, sha, "Evidence", lambda: None, client=client, **options)
            client.installation_token.assert_not_called()
            project.publication_scanner = Command(id="scan", argv=[sys.executable, "-c", "pass"])
            blocked = store.change(run["job_id"], "BLOCKED", generation=run["generation"])
            store.finish_run(run["run_id"], {"error_code": "SECRET_DETECTED"})
            store.resume(run["job_id"], blocked["version"], "scanner-retry", "local-operator", 2)
            run = store.claim("test", 60, {project.project_id: 2})
            options = {"store": store, "generation": run["generation"], "run_id": run["run_id"]}
            pushes = []
            def controlled_git(path, *args, **kwargs):
                if "push" in args:
                    pushes.append((args, kwargs))
                    branches[args[-1].split(":refs/heads/")[1]] = sha
                    return ""
                return git(path, *args, **kwargs)
            with patch("opsctl.publication.git", new=controlled_git):
                result = publish(project, root / "state", run["job_id"], worktree, base, sha, "Evidence", lambda: None, client=client, **options)
            self.assertEqual("pending", result["ci"]["status"])
            args, kwargs = pushes[0]
            self.assertNotIn(client.installation_token.return_value, " ".join(args))
            self.assertEqual(client.installation_token.return_value, kwargs["env_extra"]["FACTORY_GITHUB_TOKEN"])

    def test_publication_retry_preserves_checkpoint_and_does_not_rerun_coding(self):
        with tempfile.TemporaryDirectory(prefix="factory-pipeline-") as tmp:
            root = Path(tmp);project = fixture(root)
            project.allowed_remote = "https://github.com/fixture/example.git"
            git(project.repository, "remote", "add", "origin", project.allowed_remote)
            project.github = GitHubConfig(owner="fixture", repository="example", app_id=1,
                                         installation_id=2, private_key_file=root / "absent.pem", required_checks=["tests"])
            engine = Engine(config.settings(save_config(root, project)))
            client = Mock()
            client.plan_issue.return_value = {"number": 1, "html_url": "https://github.com/fixture/example/issues/1"}
            engine.handle("factory_plan", {"project_id": "fixture", "objective": "Fix add", "request_id": "plan"})
            planning = engine.store.claim("test", 30, {"fixture": 2})
            with patch("opsctl.engine.GitHub", return_value=client), patch("opsctl.worker.execute", new=AsyncMock(return_value=(plan_result(), {"exit_code": 0}))):
                asyncio.run(engine.execute(planning))
            refs = engine.store.job(planning["job_id"])["result"]["plan_result"]
            started = engine.handle("factory_start", {"plan_id": refs["plan_id"], "plan_version": 1, "idempotency_key": "start"})
            coding_calls = []
            async def coding(profile, worktree, *args, **kwargs):
                coding_calls.append(worktree)
                (worktree / "example.py").write_text("def add(a,b):\n    return a+b\n")
                return worker.ImplementationResult(completed=True, summary="Fixed", known_limits=[]), {"exit_code": 0}
            with patch("opsctl.worker.execute", new=coding):
                asyncio.run(engine.execute(engine.store.claim("test", 30, {"fixture": 2})))
            checkpoint = engine.store.job(started["job_id"])["result"]["checkpoint_sha"]
            calls = []
            def publish_result(*args, **kwargs):
                calls.append(args[6])
                args[7]()
                if len(calls) == 1:
                    raise FactoryError("GITHUB_UNAVAILABLE", "Injected lost response", retryable=True)
                return {"result_sha": checkpoint, "pr_number": 7, "pr_url": "https://github.com/fixture/example/pull/7",
                        "ci": {"status": "pending", "result_sha": checkpoint}}
            with patch("opsctl.publication.publish", new=publish_result), patch("opsctl.worker.execute", new=coding):
                asyncio.run(engine.execute(engine.store.claim("test", 30, {"fixture": 2})))
                self.assertEqual("RETRY_WAIT", engine.store.job(started["job_id"])["status"])
                with engine.store.transaction() as db:
                    db.execute("UPDATE jobs SET retry_after=0 WHERE job_id=?", (started["job_id"],))
                asyncio.run(engine.execute(engine.store.claim("test", 30, {"fixture": 2})))
            final = engine.store.job(started["job_id"])
            self.assertEqual("SUCCEEDED", final["status"])
            self.assertEqual(1, len(coding_calls))
            self.assertEqual(3, len(final["runs"]))
            self.assertEqual("pending", engine.public_job(final)["publication"]["ci"]["status"])
            client.ci.return_value = {"status": "green", "result_sha": checkpoint}
            with engine.store.transaction() as db:
                db.execute("UPDATE publications SET updated_at=0 WHERE job_id=?", (started["job_id"],))
            with patch("opsctl.engine.GitHub", return_value=client):
                engine.poll_ci()
            self.assertEqual("green", engine.public_job(final)["publication"]["ci"]["status"])
            self.assertEqual(final["version"], engine.store.job(final["job_id"])["version"])
