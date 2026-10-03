import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

import yaml
from pydantic import ValidationError
from support import fixture, save_config

from opsctl import config
from opsctl.engine import Engine
from opsctl.errors import FactoryError
from opsctl.models import NotificationRecipient

FAKE_HERMES = r'''
import json, os, sys
home = os.environ["HERMES_HOME"]
with open(os.path.join(home, "exit-code"), encoding="utf-8") as f:
    code = int(f.read())
record = {"argv": sys.argv[1:], "stdin": sys.stdin.read(), "runtime": os.environ.get("HERMES_RUNTIME_DIR")}
with open(os.path.join(home, "sent.jsonl"), "a", encoding="utf-8") as f:
    f.write(json.dumps(record) + "\n")
sys.exit(code)
'''


class NotificationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="factory-notify-")
        self.root = Path(self.tmp.name)
        self.project = fixture(self.root)
        self.home = self.root / "hermes-home"
        self.home.mkdir()
        (self.home / "exit-code").write_text("0", encoding="utf-8")
        script = self.root / "fake_hermes.py"
        script.write_text(FAKE_HERMES, encoding="utf-8")
        if os.name == "nt":
            self.executable = self.root / "hermes.cmd"
            self.executable.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
        else:
            self.executable = self.root / "hermes"
            self.executable.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
            self.executable.chmod(0o755)

    def tearDown(self):
        self.tmp.cleanup()

    def recipient(self, **changes):
        data = {"recipient_id": "ops", "principal": "local-operator", "project_ids": ["fixture"],
                "executable": str(self.executable), "target": "telegram:-100123:17",
                "hermes_home": str(self.home), "hermes_runtime_dir": str(self.root / "runtime"), "max_attempts": 2}
        return {**data, **changes}

    def engine(self, *recipients):
        path = save_config(self.root, self.project)
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        data["notifications"] = list(recipients)
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        return Engine(config.settings(path))

    def sent(self):
        path = self.home / "sent.jsonl"
        return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def finish_plan_job(self, engine, key="plan", summary="Plan generated"):
        response = engine.handle("factory_plan", {"project_id": "fixture", "objective": "Fix add", "request_id": key})
        job = engine.store.claim("test", 30, {"fixture": 2})
        engine.store.change(job["job_id"], "SUCCEEDED", {"summary": summary}, generation=job["generation"])
        return response["job_id"]

    def test_registration_rejects_unsafe_or_unregistered_recipients(self):
        for bad in ({"target": "-x"}, {"target": "telegram chat"}, {"executable": "hermes"},
                    {"approved": True}, {"kinds": ["RUNNING"]}):
            with self.assertRaises(ValidationError):
                NotificationRecipient.model_validate(self.recipient(**bad))
        with self.assertRaises(FactoryError) as error:
            self.engine(self.recipient(principal="intruder"))
        self.assertEqual("NOT_AUTHORIZED", error.exception.code)
        with self.assertRaises(FactoryError) as error:
            self.engine(self.recipient(project_ids=["unknown"]))
        self.assertEqual("INVALID_INPUT", error.exception.code)

    def test_registered_recipient_receives_terminal_events_once_through_hermes_send(self):
        engine = self.engine(self.recipient())
        job_id = self.finish_plan_job(engine, summary="Plan generated with token ghp_" + "a" * 30)
        engine.deliver_notifications()
        engine.deliver_notifications()
        sent = self.sent()
        self.assertEqual(1, len(sent))  # QUEUED/RUNNING are not delivered; SUCCEEDED once only.
        argv = sent[0]["argv"]
        self.assertEqual(["send", "--to", "telegram:-100123:17"], argv[:3])
        self.assertIn("--quiet", argv)
        self.assertIn(job_id, sent[0]["stdin"])
        self.assertIn("event_id", sent[0]["stdin"])
        self.assertNotIn("ghp_", sent[0]["stdin"])
        self.assertEqual(str(self.root / "runtime"), sent[0]["runtime"])
        status = engine.handle("factory_status", {"project_id": "fixture", "job_id": job_id})
        delivered = [e for e in status["events"] if e["kind"] == "SUCCEEDED"][0]
        self.assertEqual([{"recipient_id": "ops", "status": "DELIVERED", "attempts": 1}], delivered["deliveries"])
        health = engine.handle("factory_doctor", {})["notifications"]
        self.assertEqual([{"recipient_id": "ops", "platform": "telegram", "delivered": 1, "pending": 0, "failed": 0}], health)

    def test_failed_delivery_retries_without_changing_or_rerunning_the_job(self):
        engine = self.engine(self.recipient())
        (self.home / "exit-code").write_text("1", encoding="utf-8")
        job_id = self.finish_plan_job(engine)
        before = engine.store.job(job_id)
        engine.deliver_notifications()
        engine.deliver_notifications()  # Backoff prevents an immediate second attempt.
        self.assertEqual(1, len(self.sent()))
        with engine.store.transaction() as db:
            db.execute("UPDATE deliveries SET next_attempt_at=0")
        engine.deliver_notifications()
        engine.deliver_notifications()
        self.assertEqual(2, len(self.sent()))
        after = engine.store.job(job_id)
        self.assertEqual((before["status"], before["version"], before["attempts"]),
                         (after["status"], after["version"], after["attempts"]))
        self.assertIsNone(engine.store.claim("test", 30, {"fixture": 2}))
        status = engine.handle("factory_status", {"project_id": "fixture", "job_id": job_id, "cursor": 0})
        failed = [e for e in status["events"] if e["kind"] == "SUCCEEDED"][0]
        self.assertEqual("FAILED", failed["deliveries"][0]["status"])  # Status cursor remains the fallback.

    def test_usage_errors_fail_without_retry_and_other_principals_are_not_notified(self):
        engine = self.engine(self.recipient())
        (self.home / "exit-code").write_text("2", encoding="utf-8")
        job_id = self.finish_plan_job(engine)
        with engine.store.transaction() as db:
            db.execute("INSERT INTO outbox(job_id,project_id,principal,kind,payload_json,created_at) "
                       "VALUES(?,?,?,?,?,?)", (job_id, "fixture", "someone-else", "FAILED", "{}", 0))
        engine.deliver_notifications()
        with engine.store.transaction() as db:
            db.execute("UPDATE deliveries SET next_attempt_at=0")
        engine.deliver_notifications()
        self.assertEqual(1, len(self.sent()))
        rows = engine.store.deliveries([e["event_id"] for e in engine.store.events("fixture", "local-operator", 0, 100)])
        self.assertEqual({"FAILED"}, {x["status"] for values in rows.values() for x in values})

    def test_later_registration_does_not_replay_history(self):
        engine = self.engine()
        self.finish_plan_job(engine)
        engine = self.engine(self.recipient())
        engine.deliver_notifications()
        self.assertEqual([], self.sent())
        self.finish_plan_job(engine, key="second")
        engine.deliver_notifications()
        self.assertEqual(1, len(self.sent()))


if __name__ == "__main__":
    unittest.main()
