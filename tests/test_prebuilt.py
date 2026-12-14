"""在别处构建好的工具：核对、打包、独立核对、不进自动流程。"""

import contextlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from packager import __main__ as cli
from packager import index, prebuilt
from packager.errors import PackagerError
from packager.tool import License, Prebuilt, load_tool, repository

from .fixtures import own_release, sha256

FILES = {"lib/compiler.jar": b"dex" * 100, "lib/kotlin-stdlib-1.2.0.jar": b"stdlib", "plugins/compose.jar": b"plugin"}


def manifest(files=None, **changes):
    files = FILES if files is None else files
    lines = {"id": "demo", "format": "1", "version": "1.2.0-shared3", "compilerBuild": "1.2.0-dev-9", "kspVersion": "2.0",
             "plugins": "compose,allopen", **changes}
    for path, data in files.items():
        lines["sha256." + path], lines["size." + path] = sha256(data), len(data)
    return "".join(f"{key}={value}\n" for key, value in sorted(lines.items())).encode()


MANIFEST = manifest()


def tool(**changes):
    values = dict(
        id="demo", name="Demo", summary="A demo", homepage="https://example.org/demo", license="Apache-2.0",
        directory=Path(__file__).parent, entry="lib/compiler.jar", libraries="lib", launch="", min_api=26,
        licenses=(License("GNU LGPL", "LGPL-2.1-or-later", "licenses/LGPL-2.1.txt", "repo:licenses/LGPL-2.1.txt",
                          "https://example.org/lgpl"),
                  License("Another library", "LGPL-2.1-or-later", "licenses/LGPL-2.1.txt", "repo:licenses/LGPL-2.1.txt",
                          "https://example.org/other")),
        tag="v{version}", page="https://example.org/demo/v{version}", known={"1.2.0-3": sha256(MANIFEST)})
    values.update(changes)
    return Prebuilt(**values)


class PrebuiltTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def archive(self, properties=MANIFEST, files=None, compression=zipfile.ZIP_DEFLATED):
        path = self.directory / "toolchain.zip"
        with zipfile.ZipFile(path, "w", compression) as archive:
            for name, data in {**(FILES if files is None else files), "toolchain.properties": properties}.items():
                archive.writestr(name, data)
        return path

    def build(self, **arguments):
        return prebuilt.build(tool(), self.archive(**arguments), self.directory / "out")

    def test_contents_and_description(self):
        archive, metadata = self.build()
        self.assertEqual("demo-1.2.0-android-arm64.zip", archive.name)
        published = json.loads(metadata.read_text("utf-8"))
        with zipfile.ZipFile(archive) as package:
            names = package.namelist()
            inside = json.loads(package.read("demo/aide-component.json"))
            for path, data in FILES.items():
                self.assertEqual(data, package.read("demo/" + path))
            self.assertIn("1.2.0-dev-9", package.read("demo/NOTICE-ANDROID.txt").decode())
        self.assertEqual(sorted(["demo/" + p for p in FILES] + ["demo/toolchain.properties", "demo/aide-component.json",
                                                                "demo/NOTICE-ANDROID.txt", "demo/licenses/LGPL-2.1.txt"]), names)
        self.assertEqual(("1.2.0", 3, "arm64-v8a", "lib/compiler.jar"),
                         (inside["version"], inside["revision"], inside["abi"], inside["entry"]))
        self.assertEqual("demo-1.2.0", inside["tag"])
        self.assertEqual(len(names) - 1, inside["payload"]["files"])
        self.assertEqual(inside, {k: v for k, v in published.items()
                                  if k not in ("asset", "sha256", "size", "expandedSize")})
        self.assertEqual(archive.stat().st_size, published["size"])
        self.assertIn("compose、allopen", (self.directory / "out/demo-1.2.0.md").read_text("utf-8"))
        self.assertNotIn("修订", (self.directory / "out/demo-1.2.0.md").read_text("utf-8"))
        prebuilt.verify(tool(), archive, metadata)

    def test_a_published_legacy_package_can_be_repacked_at_its_official_tag(self):
        old_package, _ = prebuilt.build(tool(), self.archive(), self.directory / "legacy", revision=2)
        rebuilt, metadata = prebuilt.build(tool(), old_package, self.directory / "official", revision=3)
        self.assertEqual("demo-1.2.0-android-arm64.zip", rebuilt.name)
        published = json.loads(metadata.read_text("utf-8"))
        self.assertEqual(("demo-1.2.0", 3), (published["tag"], published["revision"]))
        prebuilt.verify(tool(), rebuilt, metadata)

    def test_the_bytes_do_not_depend_on_how_the_archive_is_compressed(self):
        first = self.build()[0].read_bytes()
        self.assertEqual(first, self.build(compression=zipfile.ZIP_STORED)[0].read_bytes())

    def test_anything_but_the_pinned_toolchain_is_refused(self):
        changed = {**FILES, "lib/compiler.jar": b"evil"}
        cases = {
            "another file": dict(files=changed),
            "another file and manifest": dict(files=changed, properties=manifest(changed)),
            "an extra file": dict(files={**FILES, "extra": b""}),
            "a missing file": dict(files={"lib/compiler.jar": FILES["lib/compiler.jar"]}),
            "an unknown revision": dict(properties=manifest(version="1.2.0-shared4")),
            "another tool": dict(properties=manifest(id="other")),
            "a bad version": dict(properties=manifest(version="nightly")),
        }
        for name, arguments in cases.items():
            with self.subTest(name), self.assertRaises(PackagerError):
                self.build(**arguments)
        (self.directory / "broken.zip").write_bytes(b"not a zip")
        with self.assertRaises(PackagerError):
            prebuilt.build(tool(), self.directory / "broken.zip", self.directory / "out")

    def test_a_changed_package_does_not_verify(self):
        archive, metadata = self.build()
        published = json.loads(metadata.read_text("utf-8"))
        metadata.write_text(json.dumps({**published, "minApi": 21}), encoding="utf-8")
        with self.assertRaises(PackagerError):
            prebuilt.verify(tool(), archive, metadata)
        metadata.write_text(json.dumps(published), encoding="utf-8")
        with self.assertRaises(PackagerError):
            prebuilt.verify(tool(licenses=()), archive, metadata)
        with zipfile.ZipFile(archive) as source:
            entries = [(info, source.read(info)) for info in source.infolist()]
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as target:
            for info, data in entries:
                target.writestr(info, b"evil" if info.filename.endswith("compose.jar") else data)
        with self.assertRaises(PackagerError):
            prebuilt.verify(tool(), archive, metadata)

    def test_the_index_lists_it_like_any_other_tool(self):
        archive, metadata = self.build()
        base = f"https://github.com/{repository()}/releases/download/demo-1.2.0/"
        release = {"tag_name": "demo-1.2.0", "draft": False, "prerelease": False, "published_at": "2026-12-02T00:00:00Z",
                   "assets": [{"name": archive.name, "size": archive.stat().st_size, "digest": None,
                               "browser_download_url": base + archive.name},
                              {"name": "demo-1.2.0.json", "size": 1, "browser_download_url": base + "demo-1.2.0.json"}]}
        content = json.loads(index.build([tool()], [release], lambda url: metadata.read_bytes()))
        entry = content["components"][0]["releases"][0]
        self.assertEqual(("1.2.0", 3, "demo-1.2.0", base + archive.name),
                         (entry["version"], entry["revision"], entry["tag"], entry["url"]))

    def test_the_automatic_jobs_leave_it_alone(self):
        self.assertIsInstance(load_tool("kotlinc"), Prebuilt)
        self.assertNotIn("kotlinc", [t.id for t in cli._tools("all")])
        for command in (["build", "--tool", "kotlinc"], ["prebuilt", "clice", "--archive", "x"]):
            with self.subTest(command), mock.patch("packager.net.get", lambda *a, **k: self.fail("不该联网")), \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(1, cli.main(command))

    def test_kotlinc_can_be_planned_from_its_existing_legacy_package(self):
        old = own_release("kotlinc-2.4.20-2")
        with mock.patch("packager.net.api_pages", lambda _: [old]):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(0, cli.main(["plan", "--tool", "kotlinc", "--force"]))
        planned, = json.loads(output.getvalue())
        self.assertEqual({"tool": "kotlinc", "version": "2.4.20", "revision": 3, "channel": "stable",
                          "tag": "kotlinc-2.4.20", "sourceTag": "kotlinc-2.4.20-2"}, planned)

    def test_rebuild_reuses_the_official_package_and_compatibility_value(self):
        releases = [own_release("kotlinc-2.4.20-2"), own_release("kotlinc-2.4.20")]
        with mock.patch("packager.net.api_pages", return_value=releases), contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(0, cli.main(["plan", "--tool", "kotlinc", "--force"]))
        entry, = json.loads(output.getvalue())
        self.assertEqual(("kotlinc-2.4.20", 3), (entry["sourceTag"], entry["revision"]))


if __name__ == "__main__":
    unittest.main()
