"""读上游 tar / Termux deb，写可复现的 zip。"""

import hashlib
import io
import posixpath
import tarfile
import zipfile
from dataclasses import dataclass

from .errors import PackagerError

# zip 的时间戳下限；固定它，包的字节才只取决于内容
ZIP_TIME = (1980, 1, 1, 0, 0, 0)
FILE_MODE, EXEC_MODE = 0o644, 0o755


@dataclass(frozen=True)
class Entry:
    """包里的一个普通文件"""
    path: str
    data: bytes
    executable: bool = False

    @property
    def sha256(self):
        return hashlib.sha256(self.data).hexdigest()


def safe_path(name):
    """归档里的相对路径；绝对路径、反斜杠、.. 与控制字符一律拒绝"""
    if not name or name.startswith("/") or "\\" in name or ":" in name.split("/")[0] \
            or any(ord(c) < 32 for c in name):
        raise PackagerError(f"归档里有不安全的路径 {name!r}")
    parts = [p for p in name.split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        raise PackagerError(f"归档里有不安全的路径 {name!r}")
    return "/".join(parts)


def read_tar(data, root):
    """上游 tar 里 root 目录下的普通文件：{相对路径: Entry}。

    链接与设备文件直接报错：目前的上游都没有，出现了要先决定怎么处理，不能悄悄丢掉。
    """
    entries = {}
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        for member in tar:
            if member.isdir():
                continue
            if not member.isfile():
                raise PackagerError(f"上游归档里有不支持的条目 {member.name}（类型 {member.type!r}）")
            path = safe_path(member.name)
            if root:
                if not path.startswith(root + "/"):
                    raise PackagerError(f"上游归档里有 {root}/ 以外的文件 {path}")
                path = path[len(root) + 1:]
            if path in entries:
                raise PackagerError(f"上游归档里有重复的文件 {path}")
            entries[path] = Entry(path, tar.extractfile(member).read(), bool(member.mode & 0o111))
    if not entries:
        raise PackagerError("上游归档是空的")
    return entries


def read_deb(data, directory, wanted):
    """Termux deb 里 directory 下的几个文件：{名字: bytes}；链接跟到它指的文件"""
    tar_data = _deb_member(data, "data.tar")
    found, links = {}, {}
    with tarfile.open(fileobj=io.BytesIO(tar_data)) as tar:
        for member in tar:
            path = posixpath.normpath(member.name.lstrip("./") if member.name.startswith("./") else member.name)
            folder, name = posixpath.split(path)
            if folder != directory:
                continue
            if member.issym():
                links[name] = member.linkname
            elif member.isfile() and (name in wanted or name.startswith(tuple(w + "." for w in wanted))):
                found[name] = tar.extractfile(member).read()
    result = {}
    for name in wanted:
        target, hops = name, 0
        while target not in found and target in links and hops < 8:
            target, hops = posixpath.basename(links[target]), hops + 1
        if target not in found:
            raise PackagerError(f"deb 里没有 {directory}/{name}")
        result[name] = found[target]
    return result


def _deb_member(data, prefix):
    if data[:8] != b"!<arch>\n":
        raise PackagerError("不是 deb（ar）文件")
    at = 8
    while at + 60 <= len(data):
        header = data[at:at + 60]
        if header[58:60] != b"\x60\n":
            raise PackagerError("deb 的 ar 头损坏")
        name = header[:16].decode("ascii", "replace").strip().rstrip("/")
        size = int(header[48:58])
        body = data[at + 60:at + 60 + size]
        if len(body) != size:
            raise PackagerError("deb 不完整")
        if name.startswith(prefix):
            return body
        at += 60 + size + (size & 1)
    raise PackagerError(f"deb 里没有 {prefix}")


def write_zip(path, root, entries):
    """写可复现的 zip：单一根目录、路径排序、固定时间、0644/0755、不写目录条目"""
    names = [f"{root}/{e.path}" for e in entries]
    if len(set(names)) != len(names):
        raise PackagerError("包里有重复的路径")
    # 只差大小写的两个路径在 sdcard 一类不分大小写的文件系统上会互相覆盖
    folded = {}
    for name in names:
        other = folded.setdefault(name.lower(), name)
        if other != name:
            raise PackagerError(f"包里有只差大小写的路径：{other} 与 {name}")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for entry in sorted(entries, key=lambda e: e.path):
            info = zipfile.ZipInfo(f"{root}/{safe_path(entry.path)}", ZIP_TIME)
            info.create_system = 3
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o100000 | (EXEC_MODE if entry.executable else FILE_MODE)) << 16
            archive.writestr(info, entry.data, zipfile.ZIP_DEFLATED, 9)


def read_zip(path, root):
    """读回自己打的包：{相对路径: Entry}；顺带检查格式约定"""
    entries = {}
    with zipfile.ZipFile(path) as archive:
        for info in archive.infolist():
            name = safe_path(info.filename)
            if info.is_dir() or name != info.filename or not name.startswith(root + "/"):
                raise PackagerError(f"包里有不合约定的条目 {info.filename!r}")
            mode = info.external_attr >> 16
            if mode not in (0o100000 | FILE_MODE, 0o100000 | EXEC_MODE) or info.date_time != ZIP_TIME:
                raise PackagerError(f"{name} 的权限或时间不合约定")
            relative = name[len(root) + 1:]
            if relative in entries:
                raise PackagerError(f"包里有重复的条目 {name}")
            entries[relative] = Entry(relative, archive.read(info), mode & 0o111 != 0)
    return entries
