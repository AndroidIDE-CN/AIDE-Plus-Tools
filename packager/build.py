"""打包：官方发布 → 改解释器 / RUNPATH → 附运行库 → zip + 描述。"""

import hashlib
import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from . import archives, net, upstream
from .archives import Entry
from .elf import EM_AARCH64, Elf, compare
from .errors import PackagerError
from .strip import strip
from .tool import ABI, DESCRIPTOR, NOTICE, ROOT, load_runtime, repository


@dataclass(frozen=True)
class Source:
    """已校验的上游输入"""
    version: str
    tag: str
    channel: str
    commit: str
    url: str
    page: str
    sha256: str
    size: int
    data: bytes


def fetch_source(tool, release, cache):
    sha256 = upstream.expected_sha256(tool, release)
    data = net.download([release.url], sha256, release.size, cache)
    return Source(release.version, release.tag, release.channel, upstream.commit(tool, release), release.url,
                  release.page, sha256, len(data), data)


def runtime_entries(tool, runtime, cache):
    """运行库文件；每个文件按清单里的哈希核对，去调试信息的还要核对去完之后的"""
    entries, used = [], []
    for use in tool.runtime:
        package = runtime.get(use["package"])
        if package is None:
            raise PackagerError(f"runtime/manifest.json 没有 {use['package']}")
        used.append(package)
        data = net.download(package.urls(), package.sha256, package.size, cache)
        wanted = use["files"]
        unknown = [name for name in wanted if name not in package.files]
        if unknown:
            raise PackagerError(f"{package.name} 的清单里没有 {unknown}")
        for name, content in archives.read_deb(data, package.directory, wanted).items():
            pinned = package.files[name]
            _check_hash(content, pinned["sha256"], f"{package.name} 的 {name}")
            if name in package.strip:
                content = strip(content)
            _check_hash(content, pinned["packaged"], f"{package.name} 打包用的 {name}")
            entries.append(Entry(f"{tool.libraries}/{name}", content, pinned["executable"]))
    return entries, used


def _check_hash(data, sha256, what):
    actual = hashlib.sha256(data).hexdigest()
    if actual != sha256:
        raise PackagerError(f"{what} 与清单不符：{actual}，应为 {sha256}")


def patchelf_version():
    try:
        output = subprocess.run(["patchelf", "--version"], capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError) as error:
        raise PackagerError(f"跑不了 patchelf：{error}") from error
    return output.split()[-1]


def patch(entry, rule):
    """改一个 ELF 的解释器与 RUNPATH，并核对除此以外没有变化"""
    with tempfile.TemporaryDirectory() as directory:
        path = os.path.join(directory, "elf")
        Path(path).write_bytes(entry.data)
        os.chmod(path, 0o755)
        command = ["patchelf", "--set-interpreter", rule.interpreter, "--set-rpath", rule.runpath, path]
        done = subprocess.run(command, capture_output=True, text=True)
        if done.returncode != 0:
            raise PackagerError(f"patchelf 失败：{done.stderr.strip()}")
        data = Path(path).read_bytes()
    notes, problems = compare(Elf.parse(entry.data), Elf.parse(data), rule.interpreter, rule.runpath)
    if problems:
        raise PackagerError(f"{entry.path} 改完后与官方不等价：" + "；".join(problems))
    return Entry(entry.path, data, entry.executable), notes


def package_entries(tool, source, runtime, cache):
    """包里除描述以外的全部文件，以及给人看的差异说明"""
    files = archives.read_tar(source.data, tool.root)
    notes = {}
    if tool.patches:
        actual = patchelf_version()
        if actual != tool.patchelf:
            raise PackagerError(f"patchelf 是 {actual}，{tool.id} 要求 {tool.patchelf}（换版本会改变产物，改 tool.json 再打）")
    for rule in tool.patches:
        if rule.file not in files:
            raise PackagerError(f"上游归档里没有 {rule.file}")
        files[rule.file], notes[rule.file] = patch(files[rule.file], rule)
    added, used = runtime_entries(tool, runtime, cache)
    for item in tool.licenses:
        kind, _, name = item.source.partition(":")
        if kind == "upstream":
            if name not in files or name != item.file:
                raise PackagerError(f"上游归档里没有许可证 {name}")
        elif kind == "repo":
            added.append(Entry(item.file, (ROOT / name).read_bytes()))
        else:
            raise PackagerError(f"许可证来源不认识：{item.source}")
    added.append(Entry(NOTICE, notice(tool, source, used).encode("utf-8")))
    for entry in added:
        if entry.path in files or entry.path == DESCRIPTOR:
            raise PackagerError(f"{entry.path} 与上游的文件重名")
        files[entry.path] = entry
    if tool.entry not in files or not files[tool.entry].executable:
        raise PackagerError(f"包里没有可执行的 {tool.entry}")
    check_libraries(tool, files)
    return list(files.values()), used, notes


def check_libraries(tool, files):
    """启动时能不能找到全部依赖：包里每个 ELF 的 DT_NEEDED 都在运行库目录里、要求的符号版本都有定义，且能在 16 KB 页的设备上装入"""
    prefix = tool.libraries + "/"
    binaries = {path: Elf.parse(e.data) for path, e in files.items() if e.data[:4] == b"\x7fELF"}
    libraries = {path[len(prefix):]: elf for path, elf in binaries.items()
                 if path.startswith(prefix) and "/" not in path[len(prefix):]}
    definitions = {name: set(elf.version_definitions()) for name, elf in libraries.items()}
    if tool.entry not in binaries:
        raise PackagerError(f"{tool.entry} 不是 ELF")
    for name, elf in binaries.items():
        if elf.machine != EM_AARCH64:
            raise PackagerError(f"{name} 不是 AArch64")
        missing = [lib for lib in elf.needed if lib not in libraries]
        if missing:
            raise PackagerError(f"{name} 依赖的 {missing} 不在包里")
        for library, versions in elf.version_needs().items():
            lacking = [v for v in versions if v not in definitions.get(library, set())]
            if lacking:
                raise PackagerError(f"{name} 要求 {library} 的 {lacking}，包里的没有")
        if not elf.loads_with_pages(16384):
            raise PackagerError(f"{name} 的装入段没有按 16 KB 对齐")


def glibc_requirement(elf):
    """要求的最高 glibc 版本，写进描述供参考"""
    versions = [v for needs in elf.version_needs().values() for v in needs]
    numbers = [tuple(map(int, m.group(1).split("."))) for m in (re.fullmatch(r"GLIBC_([\d.]+)", v) for v in versions) if m]
    return ".".join(map(str, max(numbers))) if numbers else ""


def notice(tool, source, used):
    lines = [
        f"{tool.name} {source.version} for Android (arm64)",
        "",
        f"This package is an unofficial repackaging of the official release of {tool.name}.",
        f"Upstream:  {tool.homepage}",
        f"Release:   {source.page}",
        f"Commit:    {source.commit}",
        f"Asset:     {source.url}",
        f"SHA-256:   {source.sha256}",
        "",
        "Changes made to the upstream files:",
    ]
    if tool.patches:
        for rule in tool.patches:
            lines.append(f"- {rule.file}: ELF interpreter set to {rule.interpreter} and RUNPATH set to {rule.runpath}")
            lines.append("  with patchelf; code and data are unchanged.")
    else:
        lines.append("- none; every upstream file is byte-for-byte identical.")
    lines += ["", f"Files added in {tool.libraries}/ (GNU/Linux runtime libraries built by the Termux project):"]
    for package in used:
        files = [name for use in tool.runtime if use["package"] == package.name for name in use["files"]]
        lines.append(f"- {package.name} {package.version} ({package.license}): {', '.join(files)}")
        lines.append(f"  Package: {package.url}")
        lines.append(f"  SHA-256: {package.sha256}")
        stripped = [name for name in files if name in package.strip]
        if stripped:
            lines.append(f"  Debug information removed from: {', '.join(stripped)}")
        for address in package.sources:
            lines.append(f"  Source:  {address}")
    lines += ["", "Licenses:"]
    for item in tool.licenses:
        lines.append(f"- {item.name}: {item.spdx} (see {item.file}); {item.url}")
    lines += ["", f"Packaging scripts: https://github.com/{repository()}", ""]
    return "\n".join(lines)


def descriptor(tool, source, revision, entries, used):
    entry = next(e for e in entries if e.path == tool.entry)
    return {
        "schema": 1,
        "id": tool.id,
        "name": tool.name,
        "summary": tool.summary,
        "version": source.version,
        "revision": revision,
        "channel": source.channel,
        "abi": ABI,
        "minApi": tool.min_api,
        "entry": tool.entry,
        "libraries": tool.libraries,
        "launch": tool.launch,
        "requiresGlibc": glibc_requirement(Elf.parse(entry.data)),
        "upstream": {
            "version": source.version, "tag": source.tag, "commit": source.commit, "page": source.page,
            "url": source.url, "sha256": source.sha256, "size": source.size,
        },
        "runtime": [{"name": p.name, "version": p.version, "license": p.license, "url": p.url, "sha256": p.sha256}
                    for p in used],
        "patchelf": tool.patchelf,
        "license": tool.license,
        "licenses": [{"name": x.name, "spdx": x.spdx, "file": x.file, "url": x.url} for x in tool.licenses],
        "payload": {"files": len(entries), "bytes": sum(len(e.data) for e in entries)},
    }


def to_json(value):
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def build(tool, source, revision, out, cache):
    """打一个包；返回 (zip 路径, 描述 JSON 路径)"""
    if revision < 1:
        raise PackagerError("修订号从 1 开始")
    runtime = load_runtime()
    entries, used, notes = package_entries(tool, source, runtime, cache)
    described = descriptor(tool, source, revision, entries, used)
    return write(tool, described, entries, out, lambda published: release_notes(tool, source, published, used, notes))


def write(tool, described, entries, out, notes):
    """包、描述、校验文件与 Release 说明（notes(描述) 给出内容）写到 out；返回 (zip 路径, 描述 JSON 路径)"""
    entries = entries + [Entry(DESCRIPTOR, to_json(described).encode("utf-8"))]
    tag = tool.package_tag(described["version"], described["revision"])
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    archive = out / f"{tag}-android-arm64.zip"
    archives.write_zip(archive, tool.id, entries)
    data = archive.read_bytes()
    published = dict(described)
    published.update({
        "tag": tag,
        "asset": archive.name,
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data),
        "expandedSize": sum(len(e.data) for e in entries),
    })
    metadata = out / f"{tag}.json"
    metadata.write_text(to_json(published), encoding="utf-8", newline="\n")
    (out / f"{tag}.sha256").write_text(f"{published['sha256']}  {archive.name}\n", encoding="utf-8", newline="\n")
    (out / f"{tag}.md").write_text(notes(published), encoding="utf-8", newline="\n")
    return archive, metadata


def release_notes(tool, source, published, used, notes):
    lines = [
        f"{tool.name} {source.version}，Android arm64 包（修订 {published['revision']}）。",
        "",
        f"- 上游：[{source.tag}]({source.page})，提交 `{source.commit[:12]}`",
        f"- 官方包：`{source.url.rsplit('/', 1)[1]}`，SHA-256 `{source.sha256}`",
        f"- 本包：`{published['asset']}`，{published['size']:,} 字节（展开 {published['expandedSize']:,}），"
        f"SHA-256 `{published['sha256']}`",
        "- 运行库：" + "、".join(f"{p.name} {p.version}" for p in used) + "（Termux）",
        "",
        "与官方包的差异：",
        "",
    ]
    if not notes:
        lines.append("- 上游文件逐字节相同")
    for path, changes in notes.items():
        lines.append(f"- `{path}`：")
        lines.extend(f"  - {change}" for change in changes)
    lines.append(f"- 新增 `{tool.libraries}/` 下的运行库、许可证、`{NOTICE}` 与 `{DESCRIPTOR}`")
    return "\n".join(lines) + "\n"
