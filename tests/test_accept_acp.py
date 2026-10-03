import importlib.util
import unittest
from pathlib import Path

from test_bridge import DOCTOR, TOKEN, FakeEngine, RunningBridge

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "accept_acp_bridge.py"


def load_script():
    spec = importlib.util.spec_from_file_location("accept_acp_bridge", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BridgeAcceptanceScriptTests(unittest.TestCase):
    def setUp(self):
        self.script = load_script()

    def test_acceptance_passes_with_the_right_token(self):
        with RunningBridge(FakeEngine()) as bridge:
            evidence = self.script.accept(bridge.url, TOKEN)

        self.assertTrue(evidence["passed"])
        self.assertEqual(7, len(evidence["tools"]))
        self.assertEqual(DOCTOR["status"], evidence["doctor_status"])
        self.assertEqual({"missing": 401, "wrong": 401}, evidence["rejected"])
        self.assertNotIn(TOKEN, repr(evidence))

    def test_acceptance_fails_when_the_token_is_not_accepted(self):
        with RunningBridge(FakeEngine()) as bridge:
            evidence = self.script.accept(bridge.url, "z" * 40)

        self.assertFalse(evidence["passed"])
        self.assertIn("tools", evidence["failures"][0])

    def test_unreachable_bridge_is_recorded_as_a_failure(self):
        from test_bridge import free_port
        evidence = self.script.accept(f"http://127.0.0.1:{free_port()}/mcp", TOKEN)

        self.assertFalse(evidence["passed"])
        self.assertTrue(evidence["failures"])
        self.assertNotIn(TOKEN, repr(evidence))

    def test_acceptance_fails_when_the_engine_reports_an_error(self):
        failing = FakeEngine({"schema_version": "1", "status": "ERROR", "summary": "down",
                              "error": {"code": "ENGINE_UNAVAILABLE", "retryable": True}})
        with RunningBridge(failing) as bridge:
            evidence = self.script.accept(bridge.url, TOKEN)

        self.assertFalse(evidence["passed"])
        self.assertEqual("ERROR", evidence["doctor_status"])


if __name__ == "__main__":
    unittest.main()
