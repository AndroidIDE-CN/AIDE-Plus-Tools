"""造最小的 AArch64 ELF：段齐全、能被 packager.elf 解析，不能真的运行。"""

import struct

PT_LOAD, PT_DYNAMIC, PT_INTERP = 1, 2, 3
PROGBITS, STRTAB, DYNAMIC, VERDEF, VERNEED, DYNSYM = 1, 3, 6, 0x6FFFFFFD, 0x6FFFFFFE, 11
ALLOC = 2

TEXT_AT = 0x1000
MOVED_AT = 0x10000
# 会搬走的段占固定大小的位置，内容变长也不挤动后面的段
MOVABLE = {".interp": 64, ".dynstr": 1024, ".dynamic": 512}


class _Strings:
    def __init__(self):
        self.data = bytearray(b"\0")

    def add(self, text):
        at = len(self.data)
        self.data += text.encode() + b"\0"
        return at


def make(interpreter="/lib/ld-linux-aarch64.so.1", needed=("libc.so.6",), runpath=None, soname=None, text=b"code" * 64,
         symbols=(("main", 4),), needs=None, defines=(), moved=False, align=0x10000, debug=b"", machine=183,
         flags_1=None, entry=TEXT_AT, extra=b""):
    """moved=True 仿照 patchelf：.interp / .dynstr / .dynamic 搬到文件后面新的 PT_LOAD，原处填 X"""
    strings = _Strings()
    dynamic = [(1, strings.add(name)) for name in needed]
    if soname:
        dynamic.append((14, strings.add(soname)))
    symbol_names = [(strings.add(name), value) for name, value in symbols]
    dynamic_symbol = strings.add("_DYNAMIC")
    needs_table = _version_needs(needs or {}, strings)
    definitions = _version_definitions(defines, strings)
    # patchelf 把 RUNPATH 的字符串加在表尾，原来的下标不动
    if runpath:
        dynamic.append((29, strings.add(runpath)))

    sections = []

    def section(name, kind, data, link=0, info=0, entsize=0, flags=ALLOC):
        sections.append({"name": name, "type": kind, "data": data, "link": link, "info": info, "entsize": entsize,
                         "flags": flags})
        return len(sections)

    if interpreter:
        section(".interp", PROGBITS, interpreter.encode() + b"\0")
    dynsym_at = len(sections) + 1
    dynstr_at = dynsym_at + 1
    section(".dynsym", DYNSYM, b"", link=dynstr_at, info=1, entsize=24)
    section(".dynstr", STRTAB, bytes(strings.data))
    if needs:
        section(".gnu.version_r", VERNEED, needs_table, link=dynstr_at, info=len(needs))
    if defines:
        section(".gnu.version_d", VERDEF, definitions, link=dynstr_at, info=len(defines))
    if extra:
        section(".extra", PROGBITS, extra)
    text_at = section(".text", PROGBITS, text)
    dynamic_at = section(".dynamic", DYNAMIC, b"", link=dynstr_at, entsize=16)
    if debug:
        section(".debug_info", PROGBITS, debug, flags=0)

    # 先排地址：文件位置等于内存地址
    sizes = {".dynsym": 24 * (2 + len(symbol_names)), ".dynamic": 16 * (len(dynamic) + (4 if flags_1 is None else 5))}
    at, place, holes = 0x200, {}, []
    for index, item in enumerate(sections, 1):
        if not item["flags"]:
            continue
        size = sizes.get(item["name"], len(item["data"]))
        if item["name"] == ".text":
            at = TEXT_AT
        at = (at + 15) & ~15
        place[index] = at
        if moved and item["name"] in MOVABLE:
            holes.append((at, size, index))
        at += MOVABLE.get(item["name"], size)
    end = at
    moved_end = MOVED_AT
    for _, size, index in holes:
        place[index] = moved_end
        moved_end = (moved_end + size + 15) & ~15

    address = {item["name"]: place.get(i) for i, item in enumerate(sections, 1)}
    dynamic += [(5, address[".dynstr"]), (6, address[".dynsym"]), (10, len(strings.data))]
    if flags_1 is not None:
        dynamic.append((0x6FFFFFFB, flags_1))
    dynamic.append((0, 0))
    table = struct.pack("<IBBHQQ", 0, 0, 0, 0, 0, 0)
    for name, value in symbol_names:
        table += struct.pack("<IBBHQQ", name, 0x12, 0, text_at, TEXT_AT + value, 8)
    table += struct.pack("<IBBHQQ", dynamic_symbol, 0x11, 0, dynamic_at, address[".dynamic"], 0)
    sections[dynsym_at - 1]["data"] = table
    sections[dynamic_at - 1]["data"] = b"".join(struct.pack("<qQ", t, v) for t, v in dynamic)

    body = bytearray(moved_end if moved else end)
    for at, _, _ in holes:
        body[at:at + 16] = b"X" * 16
    for index, item in enumerate(sections, 1):
        if item["flags"]:
            body[place[index]:place[index] + len(item["data"])] = item["data"]
        else:
            place[index] = len(body)
            body += item["data"]

    names = _Strings()
    name_at = [names.add(item["name"]) for item in sections]
    own = names.add(".shstrtab")
    names_place = len(body)
    body += names.data
    body += b"\0" * (-len(body) % 8)
    table_place = len(body)
    body += b"\0" * 64
    for index, (item, name) in enumerate(zip(sections, name_at), 1):
        body += struct.pack("<IIQQQQIIQQ", name, item["type"], item["flags"], place[index] if item["flags"] else 0,
                            place[index], len(item["data"]), item["link"], item["info"], 16, item["entsize"])
    body += struct.pack("<IIQQQQIIQQ", own, STRTAB, 0, 0, names_place, len(names.data), 0, 0, 1, 0)

    segments = []
    if interpreter:
        segments.append((PT_INTERP, address[".interp"], len(interpreter) + 1, 1))
    segments.append((PT_LOAD, 0, end, align))
    if moved:
        segments.append((PT_LOAD, MOVED_AT, moved_end - MOVED_AT, align))
    segments.append((PT_DYNAMIC, address[".dynamic"], len(sections[dynamic_at - 1]["data"]), 8))
    struct.pack_into("<4sBBBB8xHHIQQQIHHHHHH", body, 0, b"\x7fELF", 2, 1, 1, 0, 3, machine, 1, entry, 64, table_place,
                     0, 64, 56, len(segments), 64, len(sections) + 2, len(sections) + 1)
    for i, (kind, at, size, alignment) in enumerate(segments):
        struct.pack_into("<IIQQQQQQ", body, 64 + 56 * i, kind, 5, at, at, at, size, size, alignment)
    return bytes(body)


def _version_needs(needs, strings):
    table = b""
    for index, (library_name, versions) in enumerate(needs.items(), 1):
        following = 16 + 16 * len(versions) if index < len(needs) else 0
        table += struct.pack("<HHIII", 1, len(versions), strings.add(library_name), 16, following)
        for i, version in enumerate(versions, 1):
            table += struct.pack("<IHHII", 0, 0, 2, strings.add(version), 16 if i < len(versions) else 0)
    return table


def _version_definitions(versions, strings):
    table = b""
    for i, version in enumerate(versions, 1):
        table += struct.pack("<HHHHIII", 1, 0, i, 1, 0, 20, 28 if i < len(versions) else 0)
        table += struct.pack("<II", strings.add(version), 0)
    return table


def library(soname, defines=("GLIBC_2.17",), needed=(), **options):
    return make(interpreter=None, needed=needed, soname=soname, defines=defines, **options)
