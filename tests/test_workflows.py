"""工作流的安全约定：标准库没有 YAML 解析器，按行检查。"""

import re
import unittest

from packager.tool import ROOT, Prebuilt, load_tool, tool_ids

WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
SCRIPTS = sorted((ROOT / ".github" / "scripts").glob("*.sh"))


def text(name):
    return (ROOT / ".github" / "workflows" / name).read_text("utf-8")


def jobs(content):
    """{任务名: 内容}"""
    body = content.split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([a-z]+):\n", body, flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


class WorkflowTest(unittest.TestCase):
    def test_third_party_actions_are_pinned_to_a_commit(self):
        for path in WORKFLOWS:
            for use in re.findall(r"uses:\s*(\S+)", path.read_text("utf-8")):
                with self.subTest(path.name, use=use):
                    self.assertRegex(use, r"^(\./\.github/workflows/[a-z]+\.yml|[\w.-]+/[\w.-]+@[0-9a-f]{40})$")

    def test_nothing_is_granted_by_default(self):
        for path in WORKFLOWS:
            with self.subTest(path.name):
                self.assertIn("\npermissions: {}\n", path.read_text("utf-8"))

    def test_a_failure_before_a_pipe_is_not_lost(self):
        for path in WORKFLOWS:
            with self.subTest(path.name):
                self.assertIn("\ndefaults:\n  run:\n    shell: bash\n", path.read_text("utf-8"))

    def test_only_publishing_jobs_can_write(self):
        writers = {(path.name, name) for path in WORKFLOWS for name, body in jobs(path.read_text("utf-8")).items()
                   if re.search(r": write\b", body)}
        self.assertEqual({("release.yml", "publish"), ("release.yml", "index")}, writers)
        for path in WORKFLOWS:
            self.assertEqual({"contents"}, set(re.findall(r"^\s+([a-z-]+): (?:read|write)$", path.read_text("utf-8"), re.M)))

    def test_no_secret_is_needed(self):
        for path in WORKFLOWS + SCRIPTS:
            self.assertNotIn("secrets.", path.read_text("utf-8"))

    def test_expressions_never_reach_the_shell_directly(self):
        # 在 run 里展开表达式等于把输入当脚本执行；一律经环境变量传
        for path in WORKFLOWS:
            for match in re.finditer(r"^( *)(?:- )?run: (.*(?:\n\1  +.*)*)", path.read_text("utf-8"), re.M):
                with self.subTest(path.name, run=match.group(2)):
                    self.assertNotIn("${{", match.group(2))

    def test_pull_requests_cannot_publish(self):
        for path in WORKFLOWS:
            self.assertNotIn("pull_request_target", path.read_text("utf-8"))
        self.assertNotIn("pull_request", text("release.yml"))
        for name in ("publish", "index"):
            self.assertIn("github.ref == 'refs/heads/main'", jobs(text("release.yml"))[name])

    def test_credentials_are_only_kept_where_git_pushes(self):
        for path in WORKFLOWS:
            for name, body in jobs(path.read_text("utf-8")).items():
                if "actions/checkout@" in body and (path.name, name) != ("release.yml", "index"):
                    with self.subTest(path.name, job=name):
                        self.assertIn("persist-credentials: false", body)

    def test_only_verified_packages_are_published(self):
        package, release = jobs(text("package.yml")), jobs(text("release.yml"))
        self.assertIn("ubuntu-24.04-arm", package["smoke"])
        self.assertLess(package["smoke"].index("packager smoke"), package["smoke"].index("name: verified-"))
        self.assertIn("name: verified-", release["publish"])
        self.assertNotIn("name: built-", release["publish"])

    def test_the_schedule_only_takes_stable_releases(self):
        self.assertIn("schedule:", text("release.yml"))
        self.assertIn("${{ inputs.channel || 'stable' }}", text("release.yml"))

    def test_the_manual_choices_list_every_tool(self):
        options = re.search(r"options: \[all, ([^\]]+)\]", text("release.yml")).group(1)
        self.assertEqual([i for i in tool_ids() if not isinstance(load_tool(i), Prebuilt)], sorted(options.split(", ")))

    def test_scripts_stop_at_the_first_error(self):
        for path in SCRIPTS:
            self.assertIn("set -euo pipefail", path.read_text("utf-8"))


if __name__ == "__main__":
    unittest.main()
