import io
import tempfile
import unittest
import zipfile
from pathlib import Path

from packager.archives import Entry, read_deb, read_tar, read_zip, safe_path, write_zip
from packager.errors import PackagerError

from .fixtures import GCC, GCC_DEB, GLIBC_DIRECTORY, deb, tar


class SafePathTest(unittest.TestCase):
    def test_keeps_ordinary_paths(self):
        self.assertEqual("a/b.txt", safe_path("./a//b.txt"))
        self.assertEqual("lib/libstdc++.so.6", safe_path("lib/libstdc++.so.6"))

    def test_rejects_paths_that_could_leave_the_directory(self):
        for path in ("", "/etc/passwd", "../x", "a/../../x", "a\\b", "C:/x", "a/\x00b", "a/\nb", ".", "./"):
            with self.subTest(path), self.assertRaises(PackagerError):
                safe_path(path)


class TarTest(unittest.TestCase):
    def test_strips_the_root_and_keeps_the_executable_bit(self):
        entries = read_tar(tar({"x/bin/a": (b"1", True), "x/b": (b"2", False)}), "x")
        self.assertEqual({"bin/a": Entry("bin/a", b"1", True), "b": Entry("b", b"2", False)}, entries)
        self.assertEqual(["x/b"], list(read_tar(tar({"x/b": (b"2", False)}), "")))

    def test_refuses_what_would_silently_get_lost(self):
        for data in (tar({"x/a": (b"1", False)}, [("x/link", "a")]), tar({"x/a": (b"1", False), "y/b": (b"2", False)}),
                     tar({"x/a": (b"1", False), "x/./a": (b"2", False)}), tar({"x/../../a": (b"1", False)}), tar({})):
            with self.assertRaises(PackagerError):
                read_tar(data, "x")


class DebTest(unittest.TestCase):
    def test_follows_links_to_the_versioned_file(self):
        self.assertEqual({"libstdc++.so.6": GCC["libstdc++.so.6"][0]}, read_deb(GCC_DEB, GLIBC_DIRECTORY, ["libstdc++.so.6"]))

    def test_accepts_paths_starting_with_a_dot(self):
        data = deb({f"./{GLIBC_DIRECTORY}/libc.so.6": (b"c", False)})
        self.assertEqual({"libc.so.6": b"c"}, read_deb(data, GLIBC_DIRECTORY, ["libc.so.6"]))

    def test_reports_missing_files_and_damage(self):
        looped = deb({}, [(f"{GLIBC_DIRECTORY}/a", "b"), (f"{GLIBC_DIRECTORY}/b", "a")])
        for data, name in ((GCC_DEB, "libm.so.6"), (looped, "a"), (b"not a deb", "a"), (GCC_DEB[:-40], "libstdc++.so.6")):
            with self.assertRaises(PackagerError):
                read_deb(data, GLIBC_DIRECTORY, [name])


class ZipTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "x.zip"

    def test_the_bytes_depend_only_on_the_content(self):
        entries = [Entry("b/program", b"\x00" * 1000, True), Entry("a.txt", "文本".encode(), False)]
        write_zip(self.path, "demo", entries)
        first = self.path.read_bytes()
        write_zip(self.path, "demo", entries[::-1])
        self.assertEqual(first, self.path.read_bytes())
        self.assertEqual({e.path: e for e in entries}, read_zip(self.path, "demo"))
        with zipfile.ZipFile(self.path) as archive:
            self.assertEqual(["demo/a.txt", "demo/b/program"], archive.namelist())
            self.assertEqual([0o100644, 0o100755], [i.external_attr >> 16 for i in archive.infolist()])

    def test_refuses_paths_that_collide(self):
        for names in (("a", "a"), ("a/Lib.so", "a/lib.so")):
            with self.assertRaises(PackagerError):
                write_zip(self.path, "demo", [Entry(name, b"") for name in names])

    def test_reading_back_checks_the_conventions(self):
        def info(name, mode=0o100644, time=(1980, 1, 1, 0, 0, 0)):
            item = zipfile.ZipInfo(name, time)
            item.create_system, item.external_attr = 3, mode << 16
            return item

        for wrong in (info("other/a"), info("demo/../a"), info("/demo/a"), info("demo/a", 0o120777), info("demo/a", 0o100600),
                      info("demo/a", time=(2026, 1, 1, 0, 0, 0)), info("demo/a/", 0o040755)):
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as archive:
                archive.writestr(wrong, b"")
            self.path.write_bytes(buffer.getvalue())
            with self.subTest(wrong.filename), self.assertRaises(PackagerError):
                read_zip(self.path, "demo")


if __name__ == "__main__":
    unittest.main()
