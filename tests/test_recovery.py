import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from opsctl import config, worker
from opsctl.engine import Engine
from opsctl.errors import FactoryError
from opsctl.recovery import create_backup, restore_backup
from opsctl.state import Store
from opsctl.workspace import git
from support import fixture, plan_result, save_config


class RecoveryTests(unittest.TestCase):
    def test_encrypted_backup_restores_database_artifact_and_unpushed_commit(self):
        with tempfile.TemporaryDirectory(prefix="factory-backup-") as tmp:
            root = Path(tmp)
            project = fixture(root)
            engine = Engine(config.settings(save_config(root, project)))
            engine.handle("factory_plan", {"project_id": "fixture", "objective": "Fix", "request_id": "first"})
            run = engine.store.claim("test", 30, {"fixture": 2})
            with patch("opsctl.worker.execute", new=AsyncMock(return_value=(plan_result(), {"exit_code": 0}))):
                asyncio.run(engine.execute(run))
            refs = engine.store.job(run["job_id"])["result"]["plan_result"]
            job = engine.handle("factory_start", {"plan_id": refs["plan_id"], "plan_version": 1, "idempotency_key": "start"})

            async def code(profile, worktree, *args, **kwargs):
                (worktree / "example.py").write_text("def add(a,b):\n    return a+b\n")
                return worker.ImplementationResult(completed=True, summary="fixed", known_limits=[]), {"exit_code": 0}
            run = engine.store.claim("test", 30, {"fixture": 2})
            with patch("opsctl.worker.execute", new=code):
                asyncio.run(engine.execute(run))
            backup, key = root / "snapshot.sfmcp", root / "private.key"
            report = create_backup(engine.store, engine.config.state_dir, backup, key)
            self.assertTrue(report["encrypted"])
            self.assertEqual(1, report["commits"])
            self.assertNotIn(b"return a+b", backup.read_bytes())
            destination = root / "restored"
            restore_backup(backup, destination, key)
            restored = Store(destination / "state.db")
            result = restored.job(job["job_id"])["result"]
            self.assertEqual(result["checkpoint_sha"], git(Path(result["checkpoint_repository"]), "rev-parse", "HEAD"))
            self.assertTrue(restored.artifacts(job["job_id"]))
            with self.assertRaises(FactoryError):
                restore_backup(backup, destination, key)
            tampered = root / "tampered.sfmcp"
            data = bytearray(backup.read_bytes());data[25] ^= 1;tampered.write_bytes(data)
            with self.assertRaises(FactoryError) as error:
                restore_backup(tampered, root / "bad", key)
            self.assertEqual("INVALID_BACKUP", error.exception.code)
            self.assertFalse((root / "bad").exists())
