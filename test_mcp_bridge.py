import json
import os
from pathlib import Path
import queue
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parent
CORE = ROOT / "reuse_tool.py"
BRIDGE = ROOT / "mcp_bridge.py"
SANDBOX = ROOT / ".synthetic"


class BridgeTests(unittest.TestCase):
    profile = "synthetic"

    def setUp(self):
        sandbox = ROOT / (".local" if self.profile == "local" else ".synthetic")
        sandbox.mkdir(exist_ok=True)
        temp = TemporaryDirectory(prefix="bridge-test-", dir=sandbox)
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.source = base / "source"
        self.archive = base / "archive"
        for role, path in (("source", self.source), ("archive", self.archive)):
            args = [sys.executable, "-I", "-B", str(CORE), "init", role, str(path)]
            if self.profile == "local":
                args += ["--profile", "local"]
            r = subprocess.run(args,
                               capture_output=True, text=True, timeout=15)
            self.assertEqual(r.returncode, 0, r.stderr)
        self.content = self.source / "inbox" if self.profile == "local" else self.source
        (self.content / "src").mkdir()
        (self.content / "tests").mkdir()
        (self.content / "src" / "sample.py").write_text("# synthetic fixture\n", encoding="utf8")
        (self.content / "tests" / "test_sample.py").write_text("# fixture, never executed\n", encoding="utf8")
        (self.content / "LICENSE.txt").write_text("Synthetic license.\n", encoding="utf8")
        manifest = {"module": "sample", "origin": "synthetic-demo", "license": "LicenseRef-Synthetic",
                    "dependencies": [{"name": "demo-parser", "version": "1.0.0", "source": "synthetic", "license": "MIT"}],
                    "files": [{"path": "src/sample.py", "role": "module"},
                              {"path": "tests/test_sample.py", "role": "test"},
                              {"path": "LICENSE.txt", "role": "license"}]}
        (self.source / "reuse-module.json").write_text(json.dumps(manifest), encoding="utf8")
        self.child = None

    def start(self, caps, *, short_timeout=False, module="sample"):
        command = [sys.executable, "-I", "-B", str(BRIDGE), "--enable-" + self.profile,
                   str(self.source), str(self.archive)] + ([module] if self.profile == "local" else [])
        if short_timeout:
            bootstrap = ("import importlib.util,sys; s=importlib.util.spec_from_file_location('bridge',sys.argv[1]);"
                         "m=importlib.util.module_from_spec(s);s.loader.exec_module(m);m.CONSENT_TIMEOUT=0.2;"
                         "p=sys.argv[4];root=m.LOCAL_SANDBOX if p=='local' else m.SANDBOX;"
                         "m.main(m.safe_path(sys.argv[2],root),m.safe_path(sys.argv[3],root),p,sys.argv[5] if p=='local' else None)")
            command = [sys.executable, "-I", "-B", "-c", bootstrap, str(BRIDGE), str(self.source), str(self.archive), self.profile, module]
        self.child = subprocess.Popen(command, stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf8", bufsize=1)
        self.addCleanup(self.stop)
        self.messages = queue.Queue()
        def read():
            for line in self.child.stdout:
                self.messages.put(json.loads(line))
        threading.Thread(target=read, daemon=True).start()
        self.send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                   "params": {"protocolVersion": "2025-11-25", "capabilities": caps, "clientInfo": {"name": "fixture", "version": "1"}}})
        self.assertEqual(self.receive()["result"]["protocolVersion"], "2025-11-25")

    def stop(self):
        if self.child and self.child.poll() is None:
            self.child.stdin.close()
            try:
                self.child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.child.kill()
                self.child.wait(timeout=3)
        if self.child:
            self.child.stdout.close()
            self.child.stderr.close()

    def send(self, value):
        self.child.stdin.write(json.dumps(value) + "\n")
        self.child.stdin.flush()

    def receive(self):
        return self.messages.get(timeout=20)

    def propose(self, args=None):
        self.send({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                   "params": {"name": "propose", "arguments": args or {}}})
        return self.receive()

    def reply(self, prompt, action="accept", name="sample", approve=True):
        self.send({"jsonrpc": "2.0", "id": prompt["id"],
                   "result": {"action": action, "content": {"module": name, "approve": approve}}})
        return self.receive()

    def empty_archive(self):
        return sorted(p.name for p in self.archive.iterdir())

    def test_explicit_form_approval_saves_exact_preview(self):
        self.start({"elicitation": {"form": {}}})
        prompt = self.propose()
        self.assertEqual(prompt["method"], "elicitation/create")
        message = prompt["params"]["message"]
        for name in ("sample", "src/sample.py", "tests/test_sample.py", "sha256", "revision"):
            self.assertIn(name, message)
        self.assertNotIn("fixture, never executed", message)
        result = self.reply(prompt)
        self.assertNotIn("isError", result["result"])
        saved = json.loads(result["result"]["content"][0]["text"])
        self.assertEqual(saved["status"], "saved")
        self.assertTrue(saved["created"])
        self.assertTrue((self.archive / "sample" / saved["revision"]).is_dir())
        second = self.propose()
        self.assertEqual(second["method"], "elicitation/create")
        second_result = self.reply(second)
        self.assertNotIn("isError", second_result["result"], second_result)
        repeated = json.loads(second_result["result"]["content"][0]["text"])
        self.assertEqual(repeated["revision"], saved["revision"])
        self.assertFalse(repeated["created"])

    def test_client_without_form_is_rejected(self):
        self.start({"elicitation": {"url": {}}})
        before = self.empty_archive()
        self.assertTrue(self.propose()["result"]["isError"])
        self.assertEqual(self.empty_archive(), before)

    def test_model_tool_argument_cannot_approve_or_set_path(self):
        self.start({"elicitation": {}})
        before = self.empty_archive()
        self.assertTrue(self.propose({"approved": True, "path": "anything"})["result"]["isError"])
        self.assertEqual(self.empty_archive(), before)

    def test_decline_wrong_name_or_unchecked_do_not_save(self):
        for action, name, approve in [("decline", "sample", True), ("cancel", "sample", True),
                                       ("accept", "other", True), ("accept", "sample", False)]:
            with self.subTest(action=action, name=name, approve=approve):
                if self.child:
                    self.stop()
                self.start({"elicitation": {"form": {}}})
                before = self.empty_archive()
                prompt = self.propose()
                self.assertTrue(self.reply(prompt, action, name, approve)["result"]["isError"])
                self.assertEqual(self.empty_archive(), before)

    def test_changing_source_after_prompt_fails_closed(self):
        self.start({"elicitation": {"form": {}}})
        before = self.empty_archive()
        prompt = self.propose()
        (self.content / "src" / "sample.py").write_text("# modified synthetic source\n", encoding="utf8")
        self.assertTrue(self.reply(prompt)["result"]["isError"])
        self.assertEqual(self.empty_archive(), before)

    def test_wrong_response_id_fails_closed(self):
        self.start({"elicitation": {"form": {}}})
        before = self.empty_archive()
        self.propose()
        self.send({"jsonrpc": "2.0", "id": "wrong", "result": {"action": "accept", "content": {"module": "sample", "approve": True}}})
        self.assertTrue(self.receive()["result"]["isError"])
        self.assertEqual(self.empty_archive(), before)

    def test_missing_response_times_out_without_saving(self):
        self.start({"elicitation": {"form": {}}}, short_timeout=True)
        before = self.empty_archive()
        self.propose()
        self.assertTrue(self.receive()["result"]["isError"])
        self.assertEqual(self.empty_archive(), before)

    def test_ping_and_notifications_do_not_consume_approval(self):
        self.start({"elicitation": {"form": {}}})
        prompt = self.propose()
        self.send({"jsonrpc": "2.0", "method": "notifications/progress", "params": {"progress": 1}})
        self.send({"jsonrpc": "2.0", "id": 4, "method": "ping"})
        self.assertEqual(self.receive(), {"jsonrpc": "2.0", "id": 4, "result": {}})
        self.assertEqual(json.loads(self.reply(prompt)["result"]["content"][0]["text"])["status"], "saved")

    def test_cancellation_notification_stops_pending_request(self):
        self.start({"elicitation": {"form": {}}})
        before = self.empty_archive()
        self.propose()
        self.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 2}})
        self.assertTrue(self.receive()["result"]["isError"])
        self.assertEqual(self.empty_archive(), before)

    def test_notifications_do_not_extend_deadline(self):
        self.start({"elicitation": {"form": {}}}, short_timeout=True)
        before = self.empty_archive()
        self.propose()
        time.sleep(0.12)
        self.send({"jsonrpc": "2.0", "id": 4, "method": "ping"})
        self.assertEqual(self.receive()["id"], 4)
        self.assertTrue(self.receive()["result"]["isError"])
        self.assertEqual(self.empty_archive(), before)

    def test_recursively_nested_input_fails_closed(self):
        self.start({"elicitation": {"form": {}}})
        before = self.empty_archive()
        self.propose()
        self.child.stdin.write("[" * 2000 + "]" * 2000 + "\n")
        self.child.stdin.flush()
        self.assertTrue(self.receive()["result"]["isError"])
        self.assertEqual(self.empty_archive(), before)

    def test_oversized_input_fails_closed(self):
        self.start({"elicitation": {"form": {}}})
        before = self.empty_archive()
        self.propose()
        self.child.stdin.write("x" * (256 * 1024 + 1))
        self.child.stdin.flush()
        self.assertTrue(self.receive()["result"]["isError"])
        self.assertEqual(self.empty_archive(), before)

    def test_eof_before_approval_fails_closed(self):
        self.start({"elicitation": {"form": {}}})
        before = self.empty_archive()
        self.propose()
        self.child.stdin.close()
        self.assertTrue(self.receive()["result"]["isError"])
        self.assertEqual(self.empty_archive(), before)
        self.assertEqual(self.child.wait(timeout=3), 0)

    def test_rejects_outside_sandbox(self):
        p = subprocess.run([sys.executable, "-I", "-B", str(BRIDGE), "--enable-synthetic",
                            str(ROOT), str(self.archive)], input="", capture_output=True, text=True, timeout=5)
        self.assertEqual(p.returncode, 2)
        self.assertEqual(p.stdout, "")


class LocalBridgeTests(BridgeTests):
    profile = "local"

    def test_operator_module_must_match_manifest(self):
        self.start({"elicitation": {"form": {}}}, module="different")
        before = self.empty_archive()
        self.assertTrue(self.propose()["result"]["isError"])
        self.assertEqual(self.empty_archive(), before)


if __name__ == "__main__":
    unittest.main()
