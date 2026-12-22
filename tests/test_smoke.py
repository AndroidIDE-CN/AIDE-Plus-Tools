import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from packager import archives, smoke
from packager.archives import Entry
from packager.errors import PackagerError

from . import fixtures

SERVER = Path(__file__).with_name("fake_server.py").read_bytes()


class SmokeTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.archive = self.base / "demo.zip"
        archives.write_zip(self.archive, "demo", [
            Entry("server.py", SERVER, True),
            Entry("aide-component.json", b'{"version": "1.2.0", "upstream": {"commit": "%s"}}' % fixtures.COMMIT.encode())])
        (self.base / "sample").mkdir()
        (self.base / "sample" / "main.txt").write_text("first\npoint.\n", encoding="utf-8")

    def run_step(self, **step):
        smoke.run(fixtures.tool(directory=self.base, smoke=({"title": "step", **step},)), self.archive, log=lambda _: None)

    def command(self, code, **step):
        self.run_step(type="command", run=[sys.executable, "-I", "-c", code], **step)

    def lsp(self, fault="", **step):
        self.run_step(**{"type": "lsp", "run": [sys.executable, "-I", "{root}/server.py", fault], "project": "sample",
                         "open": "main.txt", "language": "plaintext", "capabilities": ["completionProvider"],
                         "diagnostic": "undeclared", "completion": {"after": "point.", "label": "width"}, **step})

    def test_commands(self):
        self.command("import os; print('version', os.environ['WANTED'])", env={"WANTED": "{version}"}, expect=["version {version}"])
        self.command("open('made', 'w').close()", project="sample", exists=["{project}/made", "{project}/main.txt"])
        self.command("import pathlib; assert pathlib.Path('x.json').read_text() == pathlib.Path.cwd().name", project="sample",
                     write={"x.json": "project0"})

    def test_failing_commands(self):
        for code, step in (("raise SystemExit(1)", {}), ("print('a')", {"expect": ["b"]}), ("pass", {"exists": ["{project}/missing"]})):
            with self.subTest(code), self.assertRaises(PackagerError):
                self.command(code, **step)
        with self.assertRaises(PackagerError):
            self.run_step(type="command", run=["{root}/does-not-exist"])

    def test_any_one_of_the_alternatives_is_enough(self):
        expect = [["version {version}", "version 1.0.0+g{commit}"]]
        for printed in ("1.2.0", "1.0.0+g" + fixtures.COMMIT[:7], "1.0.0+g" + fixtures.COMMIT[:9]):
            with self.subTest(printed):
                self.command(f"print('version {printed}')", expect=expect)
        for printed in ("1.0.0", "1.1.0", "1.0.0+gfffffff"):
            with self.subTest(printed), self.assertRaises(PackagerError):
                self.command(f"print('version {printed}')", expect=expect)

    def test_the_sample_itself_is_not_changed(self):
        self.command("open('main.txt', 'w').close()", project="sample")
        self.assertEqual("first\npoint.\n", (self.base / "sample" / "main.txt").read_text("utf-8"))

    def test_tokens_do_not_reach_the_packaged_program(self):
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "secret", "ACTIONS_RUNTIME_TOKEN": "secret", "LD_PRELOAD": ""}):
            self.command("import os; assert 'secret' not in os.environ.values() and 'LD_PRELOAD' not in os.environ")

    def test_language_server(self):
        self.lsp()

    def test_a_server_that_compiles_on_request(self):
        self.lsp("lazy", prime="textDocument/documentSymbol")
        with mock.patch("packager.smoke.LSP_TIMEOUT", 1), self.assertRaises(PackagerError) as caught:
            self.lsp("lazy")
        self.assertIn("publishDiagnostics", str(caught.exception))

    def test_failing_language_servers(self):
        with mock.patch("packager.smoke.LSP_TIMEOUT", 3):
            for fault, text in (("capability", "completionProvider"), ("crash", "退出了"), ("completion", "width"), ("exit", "退出码 5")):
                with self.subTest(fault), self.assertRaises(PackagerError) as caught:
                    self.lsp(fault)
                self.assertIn(text, str(caught.exception))

    def test_a_silent_language_server_times_out(self):
        client = smoke.LspClient([sys.executable, "-I", "-c", "import time; time.sleep(60)"], self.base, dict(os.environ))
        try:
            with self.assertRaises(PackagerError) as caught:
                client.request("initialize", {}, timeout=0.5)
            self.assertIn("超时", str(caught.exception))
        finally:
            client.kill()

    def test_an_empty_first_report_is_not_enough(self):
        client = smoke.LspClient([sys.executable, "-I", "-c", "import time; time.sleep(60)"], self.base, dict(os.environ))
        self.addCleanup(client.kill)
        client.notifications.append({"method": "x", "params": {"n": 1}})
        self.assertEqual({"n": 1}, client.wait_notification("x", lambda p: p["n"] == 1, 0.2))
        with self.assertRaises(PackagerError):
            client.wait_notification("x", lambda p: p["n"] == 2, 0.2)

    @unittest.skipIf(os.name == "nt", "Windows 没有可执行位")
    def test_extraction_keeps_the_executable_bit(self):
        smoke.extract(self.archive, self.base / "out")
        self.assertTrue((self.base / "out/demo/server.py").stat().st_mode & stat.S_IXUSR)
        self.assertFalse((self.base / "out/demo/aide-component.json").stat().st_mode & stat.S_IXUSR)


if __name__ == "__main__":
    unittest.main()
