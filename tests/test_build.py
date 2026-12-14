import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from packager import archives, build, verify
from packager.archives import Entry
from packager.errors import PackagerError
from packager.tool import DESCRIPTOR, NOTICE, Patch

from . import fixtures
from .elfmaker import library, make


class BuildCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.out = Path(directory.name)
        for target, value in (("packager.build.load_runtime", fixtures.runtime), ("packager.verify.load_runtime", fixtures.runtime),
                              ("packager.net.download", fixtures.download)):
            patcher = mock.patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def build(self, tool=None, source=None, revision=1, out=None):
        return build.build(tool or fixtures.tool(), source or fixtures.source(), revision, out or self.out, "unused")


class PackageTest(BuildCase):
    def test_contents_and_description(self):
        archive, metadata = self.build()
        self.assertEqual("demo-1.2.0-android-arm64.zip", archive.name)
        entries = archives.read_zip(archive, "demo")
        self.assertEqual({"program", "share/data.txt", "LICENSE", "lib/ld-linux-aarch64.so.1", "lib/libc.so.6",
                          "lib/libstdc++.so.6", "licenses/LGPL-2.1.txt", NOTICE, DESCRIPTOR}, set(entries))
        self.assertEqual(fixtures.PROGRAM, entries["program"].data)
        self.assertEqual({"program", "lib/ld-linux-aarch64.so.1"}, {p for p, e in entries.items() if e.executable})
        self.assertLess(len(entries["lib/libstdc++.so.6"].data), len(fixtures.GCC["libstdc++.so.6"][0]), "去掉了调试信息")

        described = json.loads(entries[DESCRIPTOR].data)
        published = json.loads(metadata.read_text("utf-8"))
        self.assertEqual(described, {k: v for k, v in published.items() if k in described})
        self.assertEqual(("demo", "1.2.0", 1, "demo-1.2.0", "stable", "arm64-v8a", 26, "program", "lib", "2.34"), tuple(
            described[k] for k in ("id", "version", "revision", "tag", "channel", "abi", "minApi", "entry", "libraries", "requiresGlibc")))
        self.assertEqual(fixtures.COMMIT, described["upstream"]["commit"])
        payload = [e for p, e in entries.items() if p != DESCRIPTOR]
        self.assertEqual({"files": len(payload), "bytes": sum(len(e.data) for e in payload)}, described["payload"])
        self.assertEqual(fixtures.sha256(archive.read_bytes()), published["sha256"])
        self.assertEqual(archive.stat().st_size, published["size"])
        self.assertEqual(sum(len(e.data) for e in entries.values()), published["expandedSize"])
        self.assertEqual(f"{published['sha256']}  {archive.name}\n", (self.out / "demo-1.2.0.sha256").read_text("utf-8"))

        notice = entries[NOTICE].data.decode("utf-8")
        for text in (fixtures.COMMIT, "https://example.org/source.tar.xz", "glibc 2.44", "LGPL-2.1-or-later",
                     "Debug information removed from: libstdc++.so.6"):
            self.assertIn(text, notice)

    def test_the_same_input_gives_the_same_bytes(self):
        first = self.build()[0].read_bytes()
        with tempfile.TemporaryDirectory() as other:
            self.assertEqual(first, self.build(out=other)[0].read_bytes())

    def test_preview_channel_is_recorded(self):
        metadata = self.build(source=fixtures.source(version="1.3.2026113007", channel="preview"), revision=2)[1]
        self.assertEqual(("preview", "demo-1.3.2026113007"), tuple(json.loads(metadata.read_text("utf-8"))[k] for k in ("channel", "tag")))

    def refuses(self, text, **changes):
        source = changes.pop("source", None)
        with self.assertRaises(PackagerError) as caught:
            self.build(fixtures.tool(**changes), source)
        self.assertIn(text, str(caught.exception))

    def test_missing_pieces_are_refused(self):
        upstream = dict(fixtures.UPSTREAM)
        self.refuses("依赖的", runtime=({"package": "glibc", "files": list(fixtures.GLIBC)},))
        self.refuses("清单里没有", runtime=({"package": "glibc", "files": ["libm.so.6"]},))
        self.refuses("没有 other", runtime=({"package": "other", "files": []},))
        self.refuses("没有可执行的", entry="share/data.txt")
        self.refuses("许可证", licenses=(fixtures.License("x", "MIT", "COPYING", "upstream:COPYING", "https://example.org"),))
        self.refuses("重名", libraries="lib", source=fixtures.source(fixtures.tar(
            {**upstream, "demo-linux/lib/libc.so.6": (b"theirs", False)})))
        newer = make(needed=("libc.so.6",), needs={"libc.so.6": ["GLIBC_2.99"]})
        self.refuses("GLIBC_2.99", source=fixtures.source(fixtures.tar({**upstream, "demo-linux/program": (newer, True)})))
        small_pages = make(needed=("libc.so.6",), align=4096)
        self.refuses("16 KB", source=fixtures.source(fixtures.tar({**upstream, "demo-linux/program": (small_pages, True)})))
        self.refuses("不是 AArch64", source=fixtures.source(fixtures.tar(
            {**upstream, "demo-linux/share/x.so": (library("x.so", machine=62), False)})))

    def test_runtime_files_must_match_the_manifest(self):
        runtime = fixtures.runtime()
        runtime["glibc"].files["libc.so.6"]["sha256"] = "0" * 64
        with mock.patch("packager.build.load_runtime", lambda: runtime):
            self.refuses("与清单不符")

    def test_a_different_patchelf_is_refused(self):
        with mock.patch("packager.build.patchelf_version", lambda: "0.17.0"):
            self.refuses("0.18.0", patchelf="0.18.0", patches=(Patch("program", "x", "y"),))

    def test_a_patched_file_is_compared_with_the_original(self):
        changed = make(text=b"evil" * 64, interpreter="../lib/ld", runpath="../lib", moved=True,
                       needed=("libstdc++.so.6", "libc.so.6"))

        def run(command, **_):
            if command[-1] == "--version":
                return mock.Mock(stdout="patchelf 0.18.0", returncode=0)
            Path(command[-1]).write_bytes(changed)
            return mock.Mock(returncode=0)

        with mock.patch("packager.build.subprocess.run", run):
            self.refuses("不等价", patchelf="0.18.0", patches=(Patch("program", "../lib/ld", "../lib"),))


class VerifyTest(BuildCase):
    def verify(self, archive, metadata, source=None):
        return verify.verify(fixtures.tool(), source or fixtures.source(), archive, metadata)

    def test_a_fresh_package_passes(self):
        notes = self.verify(*self.build())
        self.assertIn("与官方逐字节相同的文件 3 个", notes)

    def rebuilt(self, change):
        """改包里的内容并让外层描述与之相符：只能靠逐文件核对发现"""
        archive, metadata = self.build()
        entries = archives.read_zip(archive, "demo")
        change(entries)
        archives.write_zip(archive, "demo", list(entries.values()))
        published = json.loads(metadata.read_text("utf-8"))
        published.update(sha256=fixtures.sha256(archive.read_bytes()), size=archive.stat().st_size,
                         expandedSize=sum(len(e.data) for e in entries.values()))
        metadata.write_text(json.dumps(published), encoding="utf-8")
        return archive, metadata

    def test_any_difference_from_the_official_release_fails(self):
        def replace(path, data, executable=False):
            def change(entries):
                entries[path] = Entry(path, data, executable)
            return change

        changes = {
            "share/data.txt 与官方不同": replace("share/data.txt", b"dat4"),
            "program 的可执行位变了": replace("program", fixtures.PROGRAM, False),
            "少了上游的 share/data.txt": lambda e: e.pop("share/data.txt"),
            "多了文件": replace("share/extra", b""),
            "运行库 lib/libc.so.6 与清单不符": replace("lib/libc.so.6", library("libc.so.6")),
            "少了运行库 lib/libc.so.6": lambda e: e.pop("lib/libc.so.6"),
            "许可证 licenses/LGPL-2.1.txt 与仓库里的不同": replace("licenses/LGPL-2.1.txt", b""),
        }
        for expected, change in changes.items():
            with self.subTest(expected), self.assertRaises(PackagerError) as caught:
                self.verify(*self.rebuilt(change))
            self.assertIn(expected, str(caught.exception))

    def test_the_description_must_match(self):
        archive, metadata = self.build()
        published = json.loads(metadata.read_text("utf-8"))
        for key, value in (("sha256", "0" * 64), ("size", 1), ("expandedSize", 1), ("entry", "other"), ("tag", "demo-9.9.9-1"),
                           ("channel", "preview"), ("asset", "other.zip")):
            metadata.write_text(json.dumps({**published, key: value}), encoding="utf-8")
            with self.subTest(key), self.assertRaises(PackagerError):
                self.verify(archive, metadata)

    def test_another_upstream_release_does_not_pass(self):
        archive, metadata = self.build()
        other = fixtures.source(fixtures.tar({**fixtures.UPSTREAM, "demo-linux/new": (b"", False)}))
        with self.assertRaises(PackagerError):
            self.verify(archive, metadata, other)

    def test_an_encrypted_or_foreign_zip_does_not_pass(self):
        archive, metadata = self.build()
        with zipfile.ZipFile(archive, "a") as extra:
            extra.writestr("evil/../../x", b"")
        with self.assertRaises(PackagerError):
            self.verify(archive, metadata)


if __name__ == "__main__":
    unittest.main()
