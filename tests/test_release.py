"""上游版本、发布计划、index.json、配置文件。"""

import json
import os
import unittest
from unittest import mock

from packager import index, net, plan, runtime, upstream
from packager.errors import NotFound, PackagerError
from packager.tool import Prebuilt, load_runtime, load_tool, repository, tool_ids

from . import fixtures
from .fixtures import own_release, upstream_item


class UpstreamTest(unittest.TestCase):
    def test_lists_only_what_can_be_packaged(self):
        items = [upstream_item("1.2.0"), upstream_item("1.10.0"), upstream_item("1.11.0", draft=True),
                 upstream_item("1.12.0", assets=[]), {**upstream_item("2.0.0"), "tag_name": "nightly"},
                 upstream_item("1.3.2026113007", prerelease=True)]
        items[-1]["assets"][0]["digest"] = None
        releases = upstream.parse(fixtures.tool(), items)
        self.assertEqual(["1.10.0", "1.3.2026113007", "1.2.0"], [r.version for r in releases])
        self.assertEqual(["stable", "preview", "stable"], [r.channel for r in releases])
        self.assertEqual("", releases[1].sha256)
        unfinished = upstream_item("3.0.0")
        unfinished["assets"][0]["state"] = "starter"
        self.assertEqual([], upstream.parse(fixtures.tool(), [unfinished]))

    def test_stable_releases_pushed_off_the_first_page_are_still_found(self):
        answers = {
            "repos/example/demo/releases?per_page=100": [upstream_item("1.3.1", prerelease=True)],
            "repos/example/demo/releases/latest": upstream_item("1.2.0"),
            "repos/example/demo/releases/tags/v1.0.0": upstream_item("1.0.0"),
        }

        def api(path):
            if path not in answers:
                raise NotFound(path)
            return answers[path]

        with mock.patch("packager.net.api", api):
            self.assertEqual(["1.3.1", "1.2.0"], [r.version for r in upstream.releases(fixtures.tool())])
            self.assertEqual("1.0.0", upstream.find(fixtures.tool(), "1.0.0").version)
            with self.assertRaises(PackagerError):
                upstream.find(fixtures.tool(), "9.9.9")
            del answers["repos/example/demo/releases/latest"]
            self.assertEqual(["1.3.1"], [r.version for r in upstream.releases(fixtures.tool())])

    def release(self, version="1.2.0", **changes):
        return upstream.parse(fixtures.tool(**changes), [upstream_item(version)])[0]

    def test_every_known_checksum_has_to_agree(self):
        digest = "a" * 64
        self.assertEqual(digest, upstream.expected_sha256(fixtures.tool(known={}), self.release()))
        self.assertEqual(digest, upstream.expected_sha256(fixtures.tool(known={"1.2.0": digest}), self.release()))
        with self.assertRaises(PackagerError):
            upstream.expected_sha256(fixtures.tool(known={"1.2.0": "b" * 64}), self.release())

    def test_a_checksum_file_is_required_when_configured(self):
        tool = fixtures.tool(known={}, checksums="SHA256SUMS")
        item = upstream_item("1.2.0")
        with self.assertRaises(PackagerError):
            upstream.expected_sha256(tool, upstream.parse(tool, [item])[0])
        item["assets"].append({"name": "SHA256SUMS", "browser_download_url": "https://example.org/SHA256SUMS", "size": 1})
        release = upstream.parse(tool, [item])[0]
        for text, good in ((f"{'a' * 64}  demo-1.2.0.tar.gz\n{'b' * 64}  other\n", True), (f"{'a' * 64} *demo-1.2.0.tar.gz", True),
                           (f"{'b' * 64}  demo-1.2.0.tar.gz", False), (f"{'a' * 64}  other", False)):
            with mock.patch("packager.net.get", lambda url, text=text: text.encode()):
                if good:
                    self.assertEqual("a" * 64, upstream.expected_sha256(tool, release))
                else:
                    with self.assertRaises(PackagerError):
                        upstream.expected_sha256(tool, release)

    def test_without_any_checksum_nothing_is_packaged(self):
        item = upstream_item("1.2.0")
        item["assets"][0]["digest"] = ""
        tool = fixtures.tool(known={})
        with self.assertRaises(PackagerError):
            upstream.expected_sha256(tool, upstream.parse(tool, [item])[0])


class PlanTest(unittest.TestCase):
    def setUp(self):
        self.tool = fixtures.tool()
        self.upstream = upstream.parse(self.tool, [
            upstream_item("1.2.0"), upstream_item("1.1.0"), upstream_item("1.3.2026113007", prerelease=True)])

    def plan(self, own=(), **options):
        return plan.plan(self.tool, self.upstream, list(own), **options)

    def test_packages_the_newest_stable_release_once(self):
        self.assertEqual(("1.2.0", 1, "stable"), self.plan())
        self.assertEqual(("1.2.0", 1, "stable"), self.plan([own_release("demo-1.1.0-3"), own_release("other-1.2.0-1")]))
        self.assertEqual(("1.2.0", 2, "stable"), self.plan([own_release("demo-1.2.0-1")]))
        self.assertIsNone(self.plan([own_release("demo-1.2.0")]))

    def test_an_unfinished_draft_does_not_count_as_published(self):
        self.assertEqual(("1.2.0", 1, "stable"), self.plan([own_release("demo-1.2.0-1", draft=True)]))

    def test_first_official_release_sorts_after_all_historical_revisions(self):
        own = [own_release("demo-1.2.0-1"), own_release("demo-1.2.0-12"), own_release("demo-1.2.0-2")]
        self.assertEqual(("1.2.0", 13, "stable"), self.plan(own, force=True))

    def test_previews_need_the_preview_channel(self):
        self.assertEqual(("1.3.2026113007", 1, "preview"), self.plan(channel="preview"))
        self.assertEqual(("1.3.2026113007", 1, "preview"), self.plan(channel="preview", version="1.3.2026113007"))
        for options in ({"version": "1.3.2026113007"}, {"version": "1.2.0", "channel": "preview"}, {"version": "9.9.9"},
                        {"version": "$(id)"}, {"channel": "nightly"}):
            with self.subTest(options), self.assertRaises(PackagerError):
                self.plan(**options)

    def test_a_withdrawn_release_does_not_bring_back_an_older_one(self):
        self.assertIsNone(self.plan([own_release("demo-1.4.0-1")]))
        self.assertEqual(("1.2.0", 1, "stable"), self.plan([own_release("demo-1.3.2026113007-1", prerelease=True)]),
                         "更新的预发布不妨碍发稳定版")
        self.assertEqual(("1.1.0", 1, "stable"), self.plan([own_release("demo-1.4.0-1")], version="1.1.0"))

    def test_nothing_upstream_means_nothing_to_do(self):
        self.assertIsNone(plan.plan(self.tool, [], []))

    def test_matrix(self):
        with mock.patch("packager.upstream.releases", lambda tool, version: self.upstream):
            self.assertEqual([{"tool": "demo", "version": "1.2.0", "revision": 1, "channel": "stable", "tag": "demo-1.2.0"}],
                             plan.matrix([self.tool], [], "stable", "", False))
            self.assertEqual([{"tool": "demo", "version": "1.2.0", "revision": 2, "channel": "stable", "tag": "demo-1.2.0"}],
                             plan.matrix([self.tool], [own_release("demo-1.2.0-1")], "stable", "", False))
            self.assertEqual([], plan.matrix([self.tool], [own_release("demo-1.2.0")], "stable", "", False))

    def test_rebuilding_an_official_tag_keeps_its_legacy_compatibility_revision(self):
        own = [own_release("demo-1.2.0-1"), own_release("demo-1.2.0")]
        self.assertEqual(("1.2.0", 2, "stable"), self.plan(own, force=True))


class IndexTest(unittest.TestCase):
    def setUp(self):
        self.tool = fixtures.tool()
        self.metadata = {}

    def release(self, version, revision=1, prerelease=False, changes=(), official=False):
        tag = f"demo-{version}" if official else f"demo-{version}-{revision}"
        base = f"https://github.com/{repository()}/releases/download/{tag}/"
        asset = f"{tag}-android-arm64.zip"
        described = {
            "schema": 1, "id": "demo", "name": "Demo", "version": version, "revision": revision,
            "channel": "preview" if prerelease else "stable", "abi": "arm64-v8a", "minApi": 26, "entry": "program",
            "libraries": "lib", "launch": "cwd:.", "requiresGlibc": "2.34", "upstream": {}, "runtime": [], "license": "MIT",
            "licenses": [], "payload": {"files": 1, "bytes": 1}, "tag": tag, "asset": asset, "sha256": "c" * 64, "size": 10,
            "expandedSize": 20}
        described.update(changes)
        self.metadata[f"{base}{tag}.json"] = json.dumps(described).encode()
        release = own_release(tag, prerelease)
        release["assets"] = [
            {"name": asset, "size": 10, "digest": "sha256:" + "c" * 64, "browser_download_url": base + asset},
            {"name": f"{tag}.json", "size": 1, "browser_download_url": f"{base}{tag}.json"}]
        return release

    def build(self, releases):
        return index.build([self.tool], releases, self.metadata.__getitem__)

    def test_lists_published_releases_newest_first(self):
        content = self.build([self.release("1.2.0"), self.release("1.10.0"), self.release("1.2.0", 11),
                              self.release("1.2.0", 2), self.release("1.11.2026113007", prerelease=True),
                              own_release("runtime-glibc-2.44"), {**self.release("1.12.0"), "draft": True}])
        parsed = json.loads(content)
        self.assertEqual(1, parsed["schema"])
        component, = parsed["components"]
        self.assertEqual(("demo", "Demo", "MIT"), (component["id"], component["name"], component["license"]))
        self.assertEqual(["1.11.2026113007-1", "1.10.0-1", "1.2.0-11", "1.2.0-2", "1.2.0-1"],
                         [f"{r['version']}-{r['revision']}" for r in component["releases"]])
        first = component["releases"][0]
        self.assertEqual("preview", first["channel"])
        self.assertEqual("2026-12-01T00:00:00Z", first["publishedAt"])
        for key in ("url", "sha256", "size", "expandedSize", "abi", "minApi", "entry", "upstream", "licenses", "payload"):
            self.assertIn(key, first)

    def test_the_result_does_not_depend_on_the_order(self):
        releases = [self.release("1.2.0"), self.release("1.10.0"), self.release("1.2.0", 2)]
        self.assertEqual(self.build(releases), self.build(releases[::-1]))

    def test_official_tag_keeps_a_positive_revision_for_old_clients(self):
        content = json.loads(self.build([self.release("1.2.0", 1), self.release("1.2.0", 2),
                                         self.release("1.2.0", 3, official=True)]))
        entries = content["components"][0]["releases"]
        self.assertEqual([("demo-1.2.0", 3), ("demo-1.2.0-2", 2), ("demo-1.2.0-1", 1)],
                         [(entry["tag"], entry["revision"]) for entry in entries])

    def test_official_release_must_sort_after_legacy_for_old_readers(self):
        for revision in (0, 1, 2, 1000000):
            with self.subTest(revision), self.assertRaises(PackagerError):
                self.build([self.release("1.2.0", 2), self.release("1.2.0", revision, official=True)])

    def test_tools_without_releases_are_left_out(self):
        self.assertEqual({"schema": 1, "components": []}, json.loads(self.build([])))

    def test_contradictions_stop_the_update(self):
        for changes in ({"sha256": "d" * 64}, {"size": 11}, {"id": "other"}, {"version": "1.2.1"}, {"revision": 2},
                        {"channel": "preview"}, {"asset": "other.zip"}):
            with self.subTest(changes), self.assertRaises(PackagerError):
                self.build([self.release("1.2.0", changes=changes)])
        missing = self.release("1.2.0")
        missing["assets"].pop()
        with self.assertRaises(PackagerError):
            self.build([missing])
        elsewhere = self.release("1.2.0")
        elsewhere["assets"][0]["browser_download_url"] = "https://example.org/x.zip"
        with self.assertRaises(PackagerError):
            self.build([elsewhere])


class ConfigurationTest(unittest.TestCase):
    """仓库里真的配置"""

    def test_every_tool_loads_and_uses_known_runtime_files(self):
        packages = load_runtime()
        self.assertIn("clice", tool_ids())
        self.assertIn("codegraph", tool_ids())
        for name in tool_ids():
            tool = load_tool(name)
            with self.subTest(name):
                self.assertTrue(tool.known, "至少钉住一个版本，CI 才有固定的输入")
                if isinstance(tool, Prebuilt):
                    continue
                self.assertTrue(tool.smoke)
                for use in tool.runtime:
                    self.assertLessEqual(set(use["files"]), set(packages[use["package"]].files))
                # 加载器与 libc 必须来自同一个包、同一个版本
                glibc = [use for use in tool.runtime if use["package"] == "glibc"]
                self.assertEqual(1, len(glibc))
                self.assertLessEqual({"ld-linux-aarch64.so.1", "libc.so.6"}, set(glibc[0]["files"]))
                for item in tool.licenses:
                    self.assertTrue(item.source.startswith(("upstream:", "repo:")))

    def test_tags_round_trip(self):
        clice = load_tool("clice")
        self.assertEqual("1.0.0", clice.version_of("v1.0.0"))
        self.assertEqual("1.1.2026113007", clice.version_of("v1.1.2026113007"))
        for tag in ("1.0.0", "v1.0.0-rc.1", "nightly", "v", "v1"):
            self.assertIsNone(clice.version_of(tag))
        self.assertEqual("clice-1.0.0", clice.package_tag("1.0.0"))
        self.assertEqual(("1.0.0", 0), clice.parse_package_tag(clice.package_tag("1.0.0")))
        self.assertEqual(("1.0.0", 1), clice.parse_package_tag(clice.package_tag("1.0.0", 1)))
        for tag in ("clice-1.0.0-0", "clice-1.0.0-1x", "codegraph-1.6.7-1", "runtime-glibc-2.44", "clice-1.0.0-01"):
            self.assertIsNone(clice.parse_package_tag(tag))

    def test_bad_tool_names_are_refused(self):
        for name in ("../clice", "Clice", "", "missing"):
            with self.assertRaises(PackagerError):
                load_tool(name)

    def test_the_repository_name_is_checked(self):
        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": "fork/tools"}):
            self.assertEqual("fork/tools", repository())
        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": "a/b/../c"}), self.assertRaises(PackagerError):
            repository()


class NetTest(unittest.TestCase):
    def test_plain_http_is_refused(self):
        with self.assertRaises(PackagerError):
            net.get("http://example.org/")

    def test_the_token_only_goes_to_the_api(self):
        seen = []
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "secret"}), \
                mock.patch("packager.net.get", lambda url, headers=None: seen.append((url, headers)) or b"[]"):
            net.api("repos/a/b/releases")
        url, headers = seen[0]
        self.assertTrue(url.startswith("https://api.github.com/"))
        self.assertEqual("Bearer secret", headers["Authorization"])
        handler = net._NoTokenOnRedirect()
        request = __import__("urllib.request").request.Request("https://api.github.com/x", headers={"Authorization": "Bearer secret"})
        followed = handler.redirect_request(request, None, 302, "", {}, "https://objects.example.org/x")
        self.assertFalse(followed.has_header("Authorization"))
        with self.assertRaises(PackagerError):
            handler.redirect_request(request, None, 302, "", {}, "http://api.github.com/x")

    def test_download_tries_the_next_address_until_the_hash_matches(self):
        import tempfile
        good = b"good"
        with tempfile.TemporaryDirectory() as cache:
            answers = {"https://a.example/x": b"evil", "https://b.example/x": good}
            with mock.patch("packager.net.get", lambda url: answers[url]):
                self.assertEqual(good, net.download(list(answers), fixtures.sha256(good), 4, cache))
                self.assertEqual([fixtures.sha256(good)], os.listdir(cache))
            with mock.patch("packager.net.get", lambda url: self.fail("缓存里有就不该再下")):
                self.assertEqual(good, net.download(["https://a.example/x"], fixtures.sha256(good), 4, cache))
            (__import__("pathlib").Path(cache) / fixtures.sha256(good)).write_bytes(b"rot")
            with mock.patch("packager.net.get", lambda url: b"evil"), self.assertRaises(PackagerError):
                net.download(["https://a.example/x"], fixtures.sha256(good), 4, cache)


class RuntimeTest(unittest.TestCase):
    def test_reads_the_package_list(self):
        text = ("Package: glibc\nVersion: 2.44\nDescription: GNU\n more text: here\nFilename: pool/glibc.deb\n\n"
                "Package: gcc-libs-glibc\nVersion: 14.2.1-1\n\n")
        parsed = runtime.parse_packages(text)
        self.assertEqual("2.44", parsed["glibc"]["Version"])
        self.assertEqual("pool/glibc.deb", parsed["glibc"]["Filename"])
        self.assertEqual({"glibc", "gcc-libs-glibc"}, set(parsed))

    def test_update_rewrites_hashes(self):
        import copy
        import tempfile
        from pathlib import Path
        data = json.loads(runtime.MANIFEST.read_text("utf-8"))
        data["packages"] = {"gcc-libs-glibc": copy.deepcopy(data["packages"]["gcc-libs-glibc"])}
        data["packages"]["gcc-libs-glibc"]["files"].pop("libgcc_s.so.1")
        fields = {"Version": "15.1-1", "Filename": "pool/gcc.deb", "SHA256": fixtures.sha256(fixtures.GCC_DEB),
                  "Size": str(len(fixtures.GCC_DEB))}
        with tempfile.TemporaryDirectory() as directory:
            manifest = Path(directory) / "manifest.json"
            manifest.write_text(json.dumps(data), encoding="utf-8")
            with mock.patch("packager.runtime.MANIFEST", manifest), \
                    mock.patch("packager.runtime.latest", lambda: {"gcc-libs-glibc": fields}), \
                    mock.patch("packager.net.download", fixtures.download):
                runtime.update("gcc-libs-glibc", directory, log=lambda _: None)
                with self.assertRaises(PackagerError):
                    runtime.update("glibc", directory, log=lambda _: None)
            item = json.loads(manifest.read_text("utf-8"))["packages"]["gcc-libs-glibc"]
        expected = fixtures.runtime()["gcc-libs-glibc"].files["libstdc++.so.6"]
        self.assertEqual("15.1-1", item["version"])
        self.assertTrue(item["url"].endswith("/pool/gcc.deb"))
        self.assertEqual((expected["sha256"], expected["packaged"]),
                         (item["files"]["libstdc++.so.6"]["sha256"], item["files"]["libstdc++.so.6"]["packaged"]))


if __name__ == "__main__":
    unittest.main()
