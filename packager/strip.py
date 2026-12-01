"""去掉共享库里不装进内存的部分（调试信息、.symtab）。

不用 strip / llvm-strip：它们的输出随版本变化，包就不可复现。这里只截掉最后一个装入段之后的内容，
再补一份只含装入段的段表，装进内存的字节一个都不动。
"""

import struct

from .elf import SHF_ALLOC, SHT_NOBITS, Elf
from .errors import PackagerError

_SHT_STRTAB = 3


def strip(data):
    elf = Elf.parse(data)
    kept = []
    for index, section in enumerate(elf.sections):
        if index == 0 or section.flags & SHF_ALLOC:
            kept.append(section)
        elif index < len(elf.sections) and any(s.flags & SHF_ALLOC for s in elf.sections[index:]):
            # 动态符号按下标指段；装入段夹在后面时重新编号会改坏它们
            raise PackagerError(f"段 {section.name} 后面还有装入段，不能这样去调试信息")
    end = max(s.offset + s.filesz for s in elf.segments)
    for section in kept[1:]:
        if section.type != SHT_NOBITS and section.offset + section.size > end:
            raise PackagerError(f"段 {section.name} 不在任何程序段里")

    names = bytearray(b"\0")
    offsets = []
    for section in kept:
        offsets.append(len(names) if section.name else 0)
        if section.name:
            names += section.name.encode() + b"\0"
    own_name = len(names)
    names += b".shstrtab\0"

    body = bytearray(data[:end])
    names_at = len(body)
    body += names
    body += b"\0" * (-len(body) % 8)
    table_at = len(body)
    for section, name in zip(kept, offsets):
        body += struct.pack("<IIQQQQIIQQ", name, section.type, section.flags, section.addr, section.offset,
                            section.size, section.link if section.link < len(kept) else 0, section.info,
                            section.align, section.entsize)
    body += struct.pack("<IIQQQQIIQQ", own_name, _SHT_STRTAB, 0, 0, names_at, len(names), 0, 0, 1, 0)
    struct.pack_into("<Q", body, 40, table_at)
    struct.pack_into("<HHH", body, 58, 64, len(kept) + 1, len(kept))
    return bytes(body)
