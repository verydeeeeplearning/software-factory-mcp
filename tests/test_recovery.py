import asyncio
import json
import tempfile
import time
import unittest
from uuid import uuid4
from pathlib import Path
from unittest.mock import AsyncMock, patch

from opsctl import config, worker
from opsctl.engine import Engine
from opsctl.errors import FactoryError
from opsctl.recovery import backup_key, checksum, create_backup, restore_backup
from opsctl.state import Store
from opsctl.workspace import git
from support import fixture, plan_result, save_config


class RecoveryTests(unittest.TestCase):
    def test_hourly_backup_and_owned_retention_survive_restart_and_failure(self):
        with tempfile.TemporaryDirectory(prefix="factory-schedule-") as tmp:
            root = Path(tmp);project = fixture(root)
            cfg = config.settings(save_config(root, project))
            cfg = type(cfg).model_validate({**cfg.model_dump(), "backup_dir": root / "archives", "backup_key_file": root / "private.key"})
            cfg.backup_dir.mkdir();backup_key(cfg.backup_key_file, create=True)
            engine = Engine(cfg)
            old = []
            for _ in range(2):
                path = cfg.backup_dir / ("factory-" + uuid4().hex + ".sfmcp")
                path.write_bytes(b"owned archive")
                old.append({"path": str(path), "sha256": checksum(path), "snapshot_started_at": time.time() - 8 * 86400})
            Path(old[1]["path"]).write_bytes(b"changed externally")
            unowned = cfg.backup_dir / ("factory-" + uuid4().hex + ".sfmcp")
            unowned.write_bytes(b"not recorded in the catalogue")
            engine.store.set_runtime("backup", {"archives": old})
            engine.backup_due()
            state = engine.store.runtime("backup")
            self.assertEqual("BACKED_UP", state["status"])
            self.assertFalse(Path(old[0]["path"]).exists())
            self.assertTrue(Path(old[1]["path"]).exists());self.assertTrue(unowned.exists())
            self.assertEqual(2, len(state["archives"]))
            last = state["last_success"]
            self.assertEqual(last["sha256"], checksum(Path(last["path"])))
            with patch("opsctl.recovery.create_backup", side_effect=AssertionError("Hourly schedule is durable")):
                Engine(cfg).backup_due()
            with patch("opsctl.engine.time.time", return_value=last["snapshot_started_at"] + 3601), patch(
                    "opsctl.recovery.create_backup", side_effect=FactoryError("DISK_FULL", "Injected failure")) as failed, patch(
                    "opsctl.recovery.prune_backups", side_effect=AssertionError("Failed backup cannot prune")):
                engine.backup_due()
                engine.backup_due()  # The failed attempt is not retried until the retry interval.
            self.assertEqual(1, failed.call_count)
            after = engine.store.runtime("backup")
            self.assertEqual("FAILED", after["status"])
            self.assertEqual("DISK_FULL", engine.backup_health()["error_code"])
            self.assertEqual(last, after["last_success"])
            self.assertTrue(Path(last["path"]).exists())

    def test_restore_reports_active_progress_loss_and_keeps_dispatch_paused(self):
        with tempfile.TemporaryDirectory(prefix="factory-loss-") as tmp:
            root = Path(tmp);project = fixture(root)
            engine = Engine(config.settings(save_config(root, project)))
            pending = engine.store.enqueue("fixture", "local-operator", "plan", "active", {"objective": "Fixture"})
            run = engine.store.claim("old", 30, {"fixture": 2})
            archive, key = root / "archives" / "active.sfmcp", root / "private.key"
            create_backup(engine.store, engine.config.state_dir, archive, key)
            destination = root / "restored"
            result = restore_backup(archive, destination, key)
            restored = Store(destination / "state.db")
            self.assertTrue(restored.dispatch_paused())
            self.assertIsNone(restored.claim("new", 30, {"fixture": 2}))
            self.assertEqual("BLOCKED", restored.job(pending["job_id"])["status"])
            self.assertEqual(run["run_id"], result["recovery"]["incomplete_runs"][0]["run_id"])
            self.assertFalse(result["recovery"]["uncheckpointed_progress_included"])
            self.assertEqual("RUNNING", engine.store.job(pending["job_id"])["status"])
            self.assertFalse(engine.store.dispatch_paused())

    def test_backup_key_registration_cannot_share_the_archive_directory(self):
        with tempfile.TemporaryDirectory(prefix="factory-key-") as tmp:
            root = Path(tmp);project = fixture(root)
            settings_file = save_config(root, project)
            settings_file.write_text(settings_file.read_text() + "backup_dir: archives\nbackup_key_file: archives/key\n", encoding="utf-8")
            with self.assertRaises(FactoryError) as error:
                config.settings(settings_file)
            self.assertEqual("INVALID_INPUT", error.exception.code)
            store = Store(root / "state" / "state.db")
            with self.assertRaises(FactoryError):
                create_backup(store, root / "state", root / "archives" / "backup.sfmcp", root / "archives" / "key")
            self.assertFalse((root / "archives" / "key").exists())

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
            backup, key = root / "backups" / "snapshot.sfmcp", root / "private.key"
            report = create_backup(engine.store, engine.config.state_dir, backup, key)
            self.assertTrue(report["encrypted"])
            self.assertEqual(1, report["commits"])
            self.assertNotIn(b"return a+b", backup.read_bytes())
            destination = root / "restored"
            report = restore_backup(backup, destination, key)
            restored = Store(destination / "state.db")
            self.assertTrue(restored.dispatch_paused())
            self.assertEqual("RECONCILIATION_REQUIRED", restored.runtime("restoration")["status"])
            self.assertIsNotNone(report["recovery"]["possible_loss_after"])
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
