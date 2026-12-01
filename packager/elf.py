"""读 ELF64 小端文件，并核对 patchelf 前后除了约定的部分以外没有变化。"""

import hashlib
import struct
from dataclasses import dataclass, field

from .errors import PackagerError

EM_AARCH64 = 183
PT_LOAD, PT_DYNAMIC, PT_INTERP = 1, 2, 3
SHT_NOBITS = 8
SHF_ALLOC = 2

DT_NULL, DT_NEEDED, DT_STRTAB, DT_STRSZ = 0, 1, 5, 10
DT_SONAME, DT_RPATH, DT_RUNPATH = 14, 15, 29

# 动态段里值是地址的项：指到的段被挪走时值跟着变，不代表内容变了
ADDRESS_TAGS = {
    3: "DT_PLTGOT", 4: "DT_HASH", 5: "DT_STRTAB", 6: "DT_SYMTAB", 7: "DT_RELA", 12: "DT_INIT", 13: "DT_FINI",
    17: "DT_REL", 23: "DT_JMPREL", 25: "DT_INIT_ARRAY", 26: "DT_FINI_ARRAY", 32: "DT_PREINIT_ARRAY",
    36: "DT_RELR", 0x6FFFFEF5: "DT_GNU_HASH", 0x6FFFFFF0: "DT_VERSYM", 0x6FFFFFFC: "DT_VERDEF",
    0x6FFFFFFE: "DT_VERNEED",
}

# 内容可以变的段：解释器路径、动态段、动态字符串表（多出 RUNPATH 的字符串）、不装进内存的段名表
MAY_CHANGE = {".interp", ".dynamic", ".dynstr", ".shstrtab"}
# 只允许段下标重新编号的段：逐个符号核对名字、类型、大小与值
RENUMBERED = {".dynsym", ".symtab"}


@dataclass
class Section:
    name: str
    type: int
    flags: int
    addr: int
    offset: int
    size: int
    link: int
    info: int
    align: int
    entsize: int


@dataclass
class Segment:
    type: int
    flags: int
    offset: int
    vaddr: int
    filesz: int
    memsz: int
    align: int


@dataclass
class Symbol:
    name: str
    info: int
    other: int
    shndx: int
    value: int
    size: int


@dataclass
class Elf:
    data: bytes
    machine: int = 0
    type: int = 0
    entry: int = 0
    sections: list = field(default_factory=list)
    segments: list = field(default_factory=list)

    @classmethod
    def parse(cls, data):
        if len(data) < 64 or data[:4] != b"\x7fELF":
            raise PackagerError("不是 ELF 文件")
        if data[4] != 2 or data[5] != 1:
            raise PackagerError("只支持 64 位小端 ELF")
        elf = cls(bytes(data))
        try:
            elf._parse()
        except struct.error as error:
            raise PackagerError(f"ELF 文件不完整：{error}") from error
        return elf

    def _parse(self):
        data = self.data
        (self.type, self.machine, _, self.entry, phoff, shoff, _, _, phentsize, phnum, shentsize, shnum,
         shstrndx) = struct.unpack_from("<HHIQQQIHHHHHH", data, 16)
        for i in range(phnum):
            p_type, flags, offset, vaddr, _, filesz, memsz, align = struct.unpack_from(
                "<IIQQQQQQ", data, phoff + i * phentsize)
            self.segments.append(Segment(p_type, flags, offset, vaddr, filesz, memsz, align))
        raw = [struct.unpack_from("<IIQQQQIIQQ", data, shoff + i * shentsize) for i in range(shnum)]
        names = b""
        if shstrndx < len(raw):
            names = data[raw[shstrndx][4]:raw[shstrndx][4] + raw[shstrndx][5]]
        for name, *rest in raw:
            self.sections.append(Section(_cstr(names, name), *rest))

    @classmethod
    def read(cls, path):
        with open(path, "rb") as file:
            return cls.parse(file.read())

    def section(self, name):
        for section in self.sections:
            if section.name == name:
                return section
        return None

    def content(self, section):
        if section.type == SHT_NOBITS:
            return b""
        return self.data[section.offset:section.offset + section.size]

    def section_sha256(self, section):
        return hashlib.sha256(self.content(section)).hexdigest()

    @property
    def interpreter(self):
        for segment in self.segments:
            if segment.type == PT_INTERP:
                return self.data[segment.offset:segment.offset + segment.filesz].rstrip(b"\0").decode()
        return None

    def file_offset(self, vaddr):
        """内存地址在文件里的位置；不在任何 PT_LOAD 的文件内容里时返回 None"""
        for segment in self.segments:
            if segment.type == PT_LOAD and segment.vaddr <= vaddr < segment.vaddr + segment.filesz:
                return segment.offset + (vaddr - segment.vaddr)
        return None

    def dynamic(self):
        """动态段的 (tag, value)，到 DT_NULL 为止"""
        entries = []
        for segment in self.segments:
            if segment.type != PT_DYNAMIC:
                continue
            for at in range(segment.offset, segment.offset + segment.filesz, 16):
                tag, value = struct.unpack_from("<qQ", self.data, at)
                if tag == DT_NULL:
                    break
                entries.append((tag, value))
        return entries

    def dynamic_string(self, value):
        table = [v for tag, v in self.dynamic() if tag == DT_STRTAB]
        if not table:
            return ""
        offset = self.file_offset(table[0])
        if offset is None:
            raise PackagerError("动态字符串表不在文件里")
        return _cstr(self.data, offset + value)

    def _strings(self, wanted):
        return [self.dynamic_string(value) for tag, value in self.dynamic() if tag == wanted]

    @property
    def needed(self):
        return self._strings(DT_NEEDED)

    @property
    def soname(self):
        return next(iter(self._strings(DT_SONAME)), None)

    @property
    def runpath(self):
        return next(iter(self._strings(DT_RUNPATH)), None)

    @property
    def rpath(self):
        return next(iter(self._strings(DT_RPATH)), None)

    def symbols(self, name=".dynsym"):
        section = self.section(name)
        if section is None:
            return []
        strings = self.content(self.sections[section.link])
        symbols = []
        for at in range(section.offset, section.offset + section.size, 24):
            st_name, info, other, shndx, value, size = struct.unpack_from("<IBBHQQ", self.data, at)
            symbols.append(Symbol(_cstr(strings, st_name), info, other, shndx, value, size))
        return symbols

    def version_needs(self):
        """{库: [版本]}（.gnu.version_r）"""
        section = self.section(".gnu.version_r")
        needs = {}
        if section is None:
            return needs
        strings = self.content(self.sections[section.link])
        at = section.offset
        for _ in range(section.info):
            _, count, file, aux, following = struct.unpack_from("<HHIII", self.data, at)
            versions = needs.setdefault(_cstr(strings, file), [])
            aux_at = at + aux
            for _ in range(count):
                _, _, _, name, next_aux = struct.unpack_from("<IHHII", self.data, aux_at)
                versions.append(_cstr(strings, name))
                aux_at += next_aux
            if following == 0:
                break
            at += following
        return needs

    def version_definitions(self):
        """这个库定义的版本（.gnu.version_d）"""
        section = self.section(".gnu.version_d")
        versions = []
        if section is None:
            return versions
        strings = self.content(self.sections[section.link])
        at = section.offset
        for _ in range(section.info):
            _, _, _, _, _, aux, following = struct.unpack_from("<HHHHIII", self.data, at)
            name, _ = struct.unpack_from("<II", self.data, at + aux)
            versions.append(_cstr(strings, name))
            if following == 0:
                break
            at += following
        return versions

    def loads_with_pages(self, page):
        """页大小是 page 的设备能不能装入"""
        return all(s.align >= page and s.offset % page == s.vaddr % page for s in self.segments if s.type == PT_LOAD)


def _cstr(data, at):
    end = data.find(b"\0", at)
    return data[at:end if end >= 0 else len(data)].decode("utf-8", "replace")


def compare(official, patched, interpreter, runpath):
    """核对 patched 是 official 只改了解释器与 RUNPATH 的结果。

    返回 (差异说明列表, 问题列表)；问题为空才算通过。解释器 / RUNPATH 传 None 表示应当与官方相同。
    """
    notes, problems = [], []
    expected_interpreter = official.interpreter if interpreter is None else interpreter
    if (official.machine, official.type, official.entry) != (patched.machine, patched.type, patched.entry):
        problems.append("ELF 头的 machine / type / entry 变了")
    if patched.interpreter != expected_interpreter:
        problems.append(f".interp 是 {patched.interpreter!r}，应为 {expected_interpreter!r}")
    if runpath is None:
        if (patched.runpath, patched.rpath) != (official.runpath, official.rpath):
            problems.append("RUNPATH / RPATH 变了")
    elif patched.runpath != runpath or patched.rpath is not None:
        problems.append(f"RUNPATH 是 {patched.runpath!r}（RPATH {patched.rpath!r}），应为 {runpath!r}")
    if official.needed != patched.needed:
        problems.append(f"DT_NEEDED 变了：{official.needed} -> {patched.needed}")
    if official.version_needs() != patched.version_needs():
        problems.append("版本需求（.gnu.version_r）变了")

    _compare_sections(official, patched, notes, problems)
    _compare_dynamic(official, patched, problems)
    _compare_memory(official, patched, problems)
    if official.interpreter != patched.interpreter:
        notes.append(f"PT_INTERP: {official.interpreter} -> {patched.interpreter}")
    if official.runpath != patched.runpath:
        notes.append(f"RUNPATH: {official.runpath} -> {patched.runpath}")
    return notes, problems


def _compare_sections(official, patched, notes, problems):
    before = {s.name: s for s in official.sections if s.name}
    after = {s.name: s for s in patched.sections if s.name}
    removed, added = sorted(before.keys() - after.keys()), sorted(after.keys() - before.keys())
    if removed:
        problems.append(f"少了段 {removed}")
    if added:
        problems.append(f"多了段 {added}")
    for name, section in before.items():
        other = after.get(name)
        if other is None:
            continue
        same = official.content(section) == patched.content(other)
        if name in MAY_CHANGE:
            if not same:
                notes.append(f"{name}: {section.size} -> {other.size} 字节")
            continue
        if name in RENUMBERED:
            if not same:
                notes.append(f"{name}: 段下标重新编号（符号的名字、值、大小、类型不变）")
                _compare_symbols(official, patched, name, problems)
            continue
        if not same or section.type != other.type or section.size != other.size:
            problems.append(f"{name} 的内容变了")
        elif section.flags & SHF_ALLOC and section.addr != other.addr:
            # 代码与数据不能挪：重定位与相对寻址都按原地址
            notes.append(f"{name}: 内容不变，地址 {section.addr:#x} -> {other.addr:#x}")
            if section.entsize == 0 and name not in (".gnu.hash", ".gnu.version_r", ".gnu.version_d") \
                    and not name.startswith(".note"):
                problems.append(f"{name} 的地址变了")


def _compare_symbols(official, patched, name, problems):
    before, after = official.symbols(name), patched.symbols(name)
    if len(before) != len(after):
        problems.append(f"{name} 的符号数变了")
        return
    for a, b in zip(before, after):
        if (a.name, a.info, a.other, a.size) != (b.name, b.info, b.other, b.size):
            problems.append(f"{name} 的符号 {a.name!r} 变了")
            return
        if a.value != b.value:
            # 指向被挪走的段（如 _DYNAMIC）的符号值跟着变
            source = official.sections[a.shndx].name if a.shndx < len(official.sections) else ""
            if source not in MAY_CHANGE:
                problems.append(f"{name} 的符号 {a.name!r} 的值变了")
                return


def _compare_dynamic(official, patched, problems):
    """动态段：除了 RUNPATH、字符串表大小、搬了家的段地址，其余逐项相同"""
    def normal(elf):
        entries = []
        for tag, value in elf.dynamic():
            if tag in (DT_RUNPATH, DT_RPATH, DT_STRSZ) or tag in ADDRESS_TAGS:
                continue
            entries.append((tag, elf.dynamic_string(value) if tag in (DT_NEEDED, DT_SONAME) else value))
        return entries

    if sorted(normal(official), key=repr) != sorted(normal(patched), key=repr):
        problems.append("动态段里除 RUNPATH 以外的项变了")
    after = dict(patched.dynamic())
    for tag, value in official.dynamic():
        if tag not in ADDRESS_TAGS or tag == DT_STRTAB:
            continue
        if tag not in after:
            problems.append(f"动态段少了 {ADDRESS_TAGS[tag]}")
            continue
        if value == after[tag]:
            continue
        source, target = _section_at(official, value), _section_at(patched, after[tag])
        if source is None or target is None or source.name != target.name:
            problems.append(f"{ADDRESS_TAGS[tag]} 指向了别的段")


def _section_at(elf, addr):
    for section in elf.sections:
        if section.flags & SHF_ALLOC and section.addr == addr and section.size:
            return section
    return None


def _compare_memory(official, patched, problems):
    """官方每个 PT_LOAD 装进内存的内容，除了约定的几段与文件头，在新文件里同一地址处逐字节相同"""
    skip = []
    for section in official.sections:
        if not section.flags & SHF_ALLOC or section.type == SHT_NOBITS:
            continue
        other = patched.section(section.name)
        moved = other is None or other.addr != section.addr
        # 搬走的段留下的空位由 patchelf 填充，内容在上面已逐段比过
        if moved or section.name in MAY_CHANGE or section.name in RENUMBERED:
            skip.append((section.addr, section.addr + section.size))
    for segment in official.segments:
        if segment.type != PT_LOAD or not segment.filesz:
            continue
        start, end = segment.vaddr, segment.vaddr + segment.filesz
        holes = [(max(a, start), min(b, end)) for a, b in skip if a < end and b > start]
        if segment.offset == 0:
            holes.append((start, start + max(_headers_end(official), _headers_end(patched))))
        at = start
        for a, b in sorted(holes) + [(end, end)]:
            if a > at:
                old, new = official.file_offset(at), patched.file_offset(at)
                if new is None or official.data[old:old + (a - at)] != patched.data[new:new + (a - at)]:
                    problems.append(f"内存 {at:#x}..{a:#x} 的内容变了")
            at = max(at, b)


def _headers_end(elf):
    """文件头 + 程序头占的字节数（patchelf 会加程序头，后面紧跟的段因此搬走）；程序头在别处时只算文件头"""
    phoff, = struct.unpack_from("<Q", elf.data, 32)
    phentsize, phnum = struct.unpack_from("<HH", elf.data, 54)
    return phoff + phentsize * phnum if phoff == 64 else 64
