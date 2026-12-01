import shutil
import struct
import unittest

from packager.archives import Entry
from packager.build import patch, patchelf_version
from packager.elf import Elf, compare
from packager.errors import PackagerError
from packager.strip import strip
from packager.tool import Patch

from .elfmaker import TEXT_AT, library, make

INTERPRETER, RUNPATH = "../lib/ld-linux-aarch64.so.1", "../lib"
NEEDS = {"libc.so.6": ["GLIBC_2.17", "GLIBC_2.34"], "libm.so.6": ["GLIBC_2.29"]}


def official(**options):
    return make(**{"needed": ("libm.so.6", "libc.so.6"), "needs": NEEDS, **options})


def patched(**options):
    return official(**{"interpreter": INTERPRETER, "runpath": RUNPATH, "moved": True, **options})


class ParseTest(unittest.TestCase):
    def test_reads_what_the_packager_relies_on(self):
        elf = Elf.parse(official())
        self.assertEqual("/lib/ld-linux-aarch64.so.1", elf.interpreter)
        self.assertEqual(["libm.so.6", "libc.so.6"], elf.needed)
        self.assertEqual((None, None, None), (elf.runpath, elf.rpath, elf.soname))
        self.assertEqual(NEEDS, elf.version_needs())
        self.assertEqual(["", "main", "_DYNAMIC"], [s.name for s in elf.symbols()])
        self.assertEqual(TEXT_AT, elf.file_offset(TEXT_AT))
        self.assertIsNone(elf.file_offset(1 << 40))
        self.assertTrue(elf.loads_with_pages(65536))
        self.assertFalse(Elf.parse(official(align=4096)).loads_with_pages(16384))

    def test_reads_version_definitions(self):
        elf = Elf.parse(library("libm.so.6", ("GLIBC_2.17", "GLIBC_2.29")))
        self.assertEqual(["GLIBC_2.17", "GLIBC_2.29"], elf.version_definitions())
        self.assertEqual("libm.so.6", elf.soname)

    def test_rejects_other_files(self):
        data = official()
        for wrong in (b"", b"#!/bin/sh\n" * 10, data[:4] + b"\1" + data[5:], data[:5] + b"\2" + data[6:], data[:200]):
            with self.assertRaises(PackagerError):
                Elf.parse(wrong)


class CompareTest(unittest.TestCase):
    def problems(self, data, interpreter=INTERPRETER, runpath=RUNPATH):
        return compare(Elf.parse(official()), Elf.parse(data), interpreter, runpath)[1]

    def test_only_the_interpreter_and_runpath_changed(self):
        notes, problems = compare(Elf.parse(official()), Elf.parse(patched()), INTERPRETER, RUNPATH)
        self.assertEqual([], problems)
        self.assertIn("RUNPATH: None -> ../lib", notes)
        self.assertIn("PT_INTERP: /lib/ld-linux-aarch64.so.1 -> ../lib/ld-linux-aarch64.so.1", notes)

    def test_an_untouched_file_compares_equal(self):
        self.assertEqual(([], []), compare(Elf.parse(official()), Elf.parse(official()), None, None))
        self.assertTrue(self.problems(patched(), None, None))

    def test_every_other_change_is_a_problem(self):
        changes = {
            "代码": {"text": b"evil" * 64},
            "多了依赖": {"needed": ("libm.so.6", "libc.so.6", "libevil.so")},
            "少了依赖": {"needed": ("libc.so.6",)},
            "依赖换了顺序": {"needed": ("libc.so.6", "libm.so.6")},
            "符号值": {"symbols": (("main", 8),)},
            "符号名": {"symbols": (("evil", 4),)},
            "多了符号": {"symbols": (("main", 4), ("evil", 8))},
            "版本需求": {"needs": {"libc.so.6": ["GLIBC_2.17"]}},
            "入口": {"entry": TEXT_AT + 4},
            "架构": {"machine": 62},
            "解释器": {"interpreter": "../lib/ld-evil.so.1"},
            "RUNPATH": {"runpath": "../lib:/data/local/tmp"},
            "没有 RUNPATH": {"runpath": None},
            "动态段标志": {"flags_1": 1},
            "多了段": {"extra": b"new section"},
        }
        for name, change in changes.items():
            with self.subTest(name):
                self.assertTrue(self.problems(patched(**change)))

    def test_bytes_between_sections_count_too(self):
        # .text 之前、各段之外的空隙：段内容没变，装进内存的内容变了
        data = bytearray(patched())
        data[TEXT_AT - 8] ^= 1
        self.assertEqual(1, len(self.problems(bytes(data))))

    def test_the_hole_left_by_a_moved_section_does_not_count(self):
        data = bytearray(patched())
        data[data.index(b"XXXX")] = ord("Z")
        self.assertEqual([], self.problems(bytes(data)))


class StripTest(unittest.TestCase):
    def test_loaded_bytes_stay_and_the_rest_goes(self):
        full = library("libstdc++.so.6", ("GLIBCXX_3.4",), needed=("libc.so.6",), debug=b"debug" * 1000)
        small = strip(full)
        self.assertLess(len(small), len(full) - 4000)
        before, after = Elf.parse(full), Elf.parse(small)
        self.assertEqual([s.name for s in before.sections if s.flags & 2],
                         [s.name for s in after.sections if s.flags & 2])
        self.assertIsNone(after.section(".debug_info"))
        self.assertEqual(before.symbols(), after.symbols())
        self.assertEqual(before.dynamic(), after.dynamic())
        self.assertEqual(before.version_definitions(), after.version_definitions())
        for segment in before.segments:
            start, end = max(segment.offset, 64), segment.offset + segment.filesz
            self.assertEqual(full[start:end], small[start:end])
        self.assertEqual(small, strip(full), "结果只取决于输入")

    def test_refuses_what_it_cannot_do_safely(self):
        data = bytearray(library("x", debug=b"debug"))
        # 把 .text 标成不装入：后面还有装入段，重新编号会改坏按下标指段的符号
        table, = struct.unpack_from("<Q", data, 40)
        index = [s.name for s in Elf.parse(bytes(data)).sections].index(".text")
        struct.pack_into("<Q", data, table + index * 64 + 8, 0)
        with self.assertRaises(PackagerError):
            strip(bytes(data))


@unittest.skipUnless(shutil.which("patchelf") and shutil.which("true"), "没有 patchelf")
class PatchelfTest(unittest.TestCase):
    def test_a_real_program(self):
        if patchelf_version() != "0.18.0":
            self.skipTest("patchelf 不是 0.18.0")
        with open(shutil.which("true"), "rb") as file:
            entry = Entry("bin/true", file.read(), True)
        rule = Patch("bin/true", INTERPRETER, RUNPATH)
        result, notes = patch(entry, rule)
        elf = Elf.parse(result.data)
        self.assertEqual((INTERPRETER, RUNPATH), (elf.interpreter, elf.runpath))
        self.assertTrue(result.executable)
        self.assertTrue(notes)
        self.assertEqual(result, patch(entry, rule)[0], "结果只取决于输入")


if __name__ == "__main__":
    unittest.main()
