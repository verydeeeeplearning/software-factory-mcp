import asyncio
import json
import os
import subprocess
import signal
import sys
import tempfile
import time
import unittest
from pathlib import Path

from opsctl import config, supervisor, workspace
from opsctl.errors import FactoryError
from opsctl.state import Store
from opsctl.ipc import call
from opsctl.models import Command
from opsctl.recovery import backup_key, checksum
from support import fixture, plan_result, save_config


class SupervisorTests(unittest.TestCase):
    def test_engine_restart_during_verification_reuses_worker_and_verifier_results(self):
        with tempfile.TemporaryDirectory(prefix="sf-engine-") as tmp:
            root = Path(tmp)
            project = fixture(root)
            coding_count, verification_count = root / "coding-count", root / "verification-count"
            verification = f"from pathlib import Path;import time;Path({str(verification_count)!r}).open('a').write('check\\n');time.sleep(3);from example import add;assert add(2,3)==5"
            project.test_commands = [Command(id="check", argv=[sys.executable, "-c", verification], timeout_seconds=10)]
            settings_file = save_config(root, project)
            archive_dir, key = root / "archives", root / "private.key"
            backup_key(key, create=True)
            settings_file.write_text(settings_file.read_text() + "backup_dir: " + json.dumps(str(archive_dir))
                + "\nbackup_key_file: " + json.dumps(str(key)) + "\n", encoding="utf-8")
            cfg = config.settings(settings_file)
            store = Store(cfg.state_dir / "state.db")
            store.register(project)
            planning = store.enqueue("fixture", "local-operator", "plan", "plan", {"objective": "fixture"})
            seed = store.claim("fixture-seed", 30, {"fixture": 2})
            refs = store.save_plan(seed["job_id"], seed["generation"], plan_result(), workspace.head(project), config.digest(project))
            store.change(planning["job_id"], "SUCCEEDED", generation=seed["generation"])
            store.finish_run(seed["run_id"], {"exit_code": 0})
            plan = store.plan(refs["plan_id"], 1)
            job = store.enqueue("fixture", "local-operator", "implement", "start", {
                "plan": plan["result"], "base_sha": plan["base_sha"], "config_digest": plan["config_digest"],
                "payload_digest": plan["payload_digest"]}, plan_id=plan["plan_id"], plan_version=1)
            script = root / "fixture-engine.py"
            script.write_text("""import asyncio,hashlib,os
from pathlib import Path
from opsctl import worker,supervisor,config
from opsctl.engine import Engine
async def fixture_worker(profile,cwd,prompt,model,cancelled,on_start,**kwargs):
    Path(CODING_COUNT).open('a').write('code\\n')
    (cwd/'example.py').write_text('def add(a,b):\\n    return a+b\\n')
    request=supervisor.Request(kind='worker',cwd=cwd,timeout=profile.max_wall_seconds,profile=profile,prompt=prompt,output_model=model.__name__)
    folder=supervisor.directory(cwd,'worker');folder.mkdir(parents=True)
    raw=request.model_dump_json().encode();(folder/'request.json').write_bytes(raw)
    digest=hashlib.sha256(raw).hexdigest()
    supervisor.write(folder/'identity.json',{'pid':os.getpid(),'birth':supervisor.fingerprint(os.getpid()),'run_id':cwd.parent.name,'request_digest':digest})
    value=worker.ImplementationResult(completed=True,summary='Fixture worker',known_limits=['Test-only injected worker'])
    supervisor.write(folder/'result.json',{'ok':True,'result':{'value':value.model_dump(mode='json'),'logs':{'exit_code':0}},'request_digest':digest})
    return value,{'exit_code':0}
worker.execute=fixture_worker
Engine(config.settings(Path(SETTINGS))).run()
""".replace("CODING_COUNT", repr(str(coding_count))).replace("SETTINGS", repr(str(settings_file))), encoding="utf-8")
            first = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            second = None
            try:
                deadline = time.monotonic() + 10
                while not verification_count.exists():
                    if first.poll() is not None or time.monotonic() >= deadline:
                        self.fail("Fixture engine did not begin verification")
                    time.sleep(0.05)
                doctor = call(cfg, "factory_doctor", {})
                before = store.job(job["job_id"])
                self.assertEqual("VERIFYING", before["status"])
                os.kill(doctor["engine_pid"], signal.SIGTERM if os.name == "nt" else signal.SIGKILL);first.wait(timeout=5)
                self.assertIsNone(supervisor.fingerprint(doctor["engine_pid"]))
                second = subprocess.Popen([sys.executable, "-m", "opsctl.cli", "--config", str(settings_file), "engine"],
                                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                deadline = time.monotonic() + 15
                while True:
                    after = store.job(job["job_id"])
                    if after["status"] == "SUCCEEDED":
                        break
                    if second.poll() is not None or time.monotonic() >= deadline:
                        self.fail("Restarted engine did not finish the verified checkpoint: " + after["status"])
                    time.sleep(0.1)
                self.assertEqual("code\n", coding_count.read_text())
                self.assertEqual("check\ncheck\n", verification_count.read_text())
                self.assertEqual(before["runs"][0]["run_id"], after["runs"][0]["run_id"])
                self.assertEqual(2, after["attempts"])
                self.assertGreater(after["generation"], before["generation"])
                self.assertEqual("BACKED_UP", call(cfg, "factory_doctor", {})["backup"]["status"])
                saved = store.runtime("backup")["last_success"]
                self.assertEqual(saved["sha256"], checksum(Path(saved["path"])))
                call(cfg, "operator_stop", {})
                second.wait(timeout=5)
                self.assertEqual(0, second.returncode)
            finally:
                for proc in (first, second):
                    if proc:
                        if proc.poll() is None:
                            proc.kill();proc.wait()
                        proc.stderr.close()
                for run in store.job(job["job_id"])["runs"]:
                    asyncio.run(supervisor.cancel(cfg.state_dir / "workspaces" / run["run_id"]))

    def test_observer_crash_reconnects_same_run_without_another_command_or_attempt(self):
        with tempfile.TemporaryDirectory(prefix="sf-super-") as tmp:
            root = Path(tmp)
            project = fixture(root)
            store = Store(root / "state" / "state.db")
            store.register(project)
            job = store.enqueue("fixture", "local-operator", "plan", "first", {"objective": "fixture"})
            run = store.claim("old-engine", 30, {"fixture": 2})
            worktree = workspace.prepare(project, root / "state", run["run_id"], workspace.head(project))
            counter = worktree / "count.txt"
            observer_id = root / "observer-pid"
            program = f"from pathlib import Path;import time;Path({str(counter)!r}).open('a').write('once\\n');time.sleep(2);print('finished')"
            request = supervisor.Request(kind="command", cwd=worktree, timeout=10, argv=[sys.executable, "-c", program])
            launcher = "import asyncio,os;from pathlib import Path;Path(" + repr(str(observer_id)) + ").write_text(str(os.getpid()));from opsctl.supervisor import Request,execute;" + \
                "asyncio.run(execute(Request.model_validate_json(" + repr(request.model_dump_json()) + "),'check',lambda:False))"
            observer = subprocess.Popen([sys.executable, "-c", launcher], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            folder = supervisor.directory(worktree, "check")
            try:
                deadline = time.monotonic() + 10
                while not counter.exists() or not (folder / "identity.json").is_file():
                    if observer.poll() is not None or time.monotonic() >= deadline:
                        self.fail("Supervisor did not start its command")
                    time.sleep(0.05)
                identity = supervisor.inspect(folder)
                store.process(run["run_id"], {**{key: identity[key] for key in ("pid", "birth", "run_id", "request_digest")},
                                              "kind": "supervisor", "stage": "check"})
                native_pid = int(observer_id.read_text())
                os.kill(native_pid, 15);observer.wait(timeout=5)
                self.assertIsNone(supervisor.fingerprint(native_pid))
                self.assertEqual("running", supervisor.inspect(folder)["state"])
                attached = store.reattach(job["job_id"], run["run_id"], "new-engine", run["version"], 30)
                self.assertEqual(run["run_id"], attached["run_id"])
                self.assertEqual(run["attempts"], attached["attempts"])
                self.assertGreater(attached["generation"], run["generation"])
                with self.assertRaises(FactoryError):
                    store.change(job["job_id"], "SUCCEEDED", generation=run["generation"])
                result = asyncio.run(supervisor.execute(request, "check", lambda: False, recover=True))
                self.assertEqual(0, result["exit_code"])
                self.assertEqual("finished", result["stdout"].strip())
                self.assertEqual("once\n", counter.read_text())
                self.assertEqual(1, len(store.job(job["job_id"])["runs"]))
                store.change(job["job_id"], "SUCCEEDED", generation=attached["generation"])
                store.finish_run(run["run_id"], {"exit_code": 0})
            finally:
                if observer.poll() is None:
                    observer.kill();observer.wait()
                observer.stderr.close()
                asyncio.run(supervisor.cancel(worktree.parent))

    def test_cancel_confirms_cleanup_and_pid_or_result_mismatch_never_replays(self):
        with tempfile.TemporaryDirectory(prefix="sf-cancel-") as tmp:
            worktree = Path(tmp) / "RUN-cancel" / "task"
            worktree.mkdir(parents=True)
            request = supervisor.Request(kind="command", cwd=worktree, timeout=20,
                                         argv=[sys.executable, "-c", "import time;time.sleep(20)"])
            async def cancel():
                started = []
                result = await supervisor.execute(request, "check", lambda: bool(started), lambda data: started.append(data))
                self.assertEqual("CANCELLED", result["error_code"])
                return started[0]
            identity = asyncio.run(cancel())
            self.assertIsNone(supervisor.fingerprint(identity["pid"]))
            folder = supervisor.directory(worktree, "check")
            original = supervisor.read(folder / "identity.json")
            supervisor.write(folder / "identity.json", {**original, "pid": os.getpid(), "birth": "another-process"})
            with self.assertRaises(FactoryError):
                supervisor.inspect(folder)
            supervisor.write(folder / "identity.json", original)
            outcome = supervisor.read(folder / "result.json")
            supervisor.write(folder / "result.json", {**outcome, "request_digest": "mismatch"})
            with self.assertRaises(FactoryError):
                asyncio.run(supervisor.execute(request, "check", lambda: False, recover=True))
