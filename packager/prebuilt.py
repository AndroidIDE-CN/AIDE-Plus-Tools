"""在别处为 Android 构建好的工具：核对文件，加上描述与许可证，打成与别的工具一样的包。

现在只有 kotlinc。输入是 AIDE+ 仓库的构建任务 updateKotlinc 生成的工具链归档：toolchain.properties 加它列出的文件。
tool.json 钉住 toolchain.properties 的 SHA-256，它又列着每个文件的大小与 SHA-256，所以归档怎么压缩都不影响核对。
"""

import hashlib
import json
import re
import zipfile
from pathlib import Path

from . import archives
from .archives import Entry, safe_path
from .build import to_json, write
from .errors import PackagerError
from .tool import ABI, DESCRIPTOR, NOTICE, ROOT, repository

MANIFEST = "toolchain.properties"
# 工具链自己的版本号 2.4.20-shared2：上游版本 2.4.20，修订号 2
_VERSION = re.compile(r"(\d+(?:\.\d+)+)-[a-z]+([1-9]\d*)")


def read_archive(archive):
    """归档里的文件：{相对路径: Entry}"""
    entries = {}
    try:
        with zipfile.ZipFile(archive) as source:
            for info in source.infolist():
                if info.is_dir():
                    continue
                path = safe_path(info.filename)
                if path in entries:
                    raise PackagerError(f"归档里有重复的文件 {path}")
                entries[path] = Entry(path, source.read(info))
    except (OSError, zipfile.BadZipFile) as error:
        raise PackagerError(f"{archive}：{error}") from error
    return entries


def source_files(archive, tool):
    """读原始工具链归档，或从历史 kotlinc Release 包中还原它。"""
    files = read_archive(archive)
    if MANIFEST in files:
        return files

    packaged = archives.read_zip(archive, tool.id)
    manifest_entry = packaged.get(MANIFEST)
    if manifest_entry is None:
        raise PackagerError(f"归档里没有 {MANIFEST}")
    manifest = properties(manifest_entry.data)
    listed = {key[len("sha256."):] for key in manifest if key.startswith("sha256.")}
    expected = listed | {MANIFEST}
    if not listed or not expected.issubset(packaged):
        raise PackagerError(f"历史 Release 包里的文件与 {MANIFEST} 不符")
    return {path: packaged[path] for path in sorted(expected)}


def properties(data):
    """构建任务写的 properties：一行一个键值，没有转义与续行"""
    lines = [line for line in data.decode("utf-8").splitlines() if line.strip() and not line.startswith("#")]
    return dict(line.split("=", 1) for line in lines)


def check(tool, files):
    """核对工具链的文件（不含后来加的）；返回 (版本, 修订号, 清单)"""
    if MANIFEST not in files:
        raise PackagerError(f"归档里没有 {MANIFEST}")
    manifest = properties(files[MANIFEST].data)
    version = _VERSION.fullmatch(manifest.get("version", ""))
    if manifest.get("id") != tool.id or manifest.get("format") != "1" or version is None:
        raise PackagerError(f"{MANIFEST} 的 id / format / version 不对")
    release = f"{version.group(1)}-{version.group(2)}"
    pinned = tool.known.get(release)
    if pinned is None:
        raise PackagerError(f"tools/{tool.id}/tool.json 没有 {release}；确认归档可信后写上 {MANIFEST} 的 SHA-256："
                            f"{files[MANIFEST].sha256}")
    if files[MANIFEST].sha256 != pinned:
        raise PackagerError(f"{MANIFEST} 与 tool.json 钉住的 {release} 不符")
    listed = {key[len("sha256."):]: value for key, value in manifest.items() if key.startswith("sha256.")}
    if set(files) != set(listed) | {MANIFEST}:
        raise PackagerError(f"归档的文件与 {MANIFEST} 列的不同：{sorted(set(files) ^ (set(listed) | {MANIFEST}))}")
    for path, sha256 in listed.items():
        if files[path].sha256 != sha256 or manifest.get(f"size.{path}") != str(len(files[path].data)):
            raise PackagerError(f"{path} 与 {MANIFEST} 不符")
    if tool.entry not in listed:
        raise PackagerError(f"归档里没有 {tool.entry}")
    return version.group(1), int(version.group(2)), manifest


def additions(tool, version, manifest):
    """许可证与说明"""
    # 几个组件用同一份许可证时文件只放一次
    texts = {item.file: (ROOT / item.source[len("repo:"):]).read_bytes() for item in tool.licenses}
    texts[NOTICE] = notice(tool, version, manifest).encode("utf-8")
    return [Entry(path, data) for path, data in texts.items()]


def notice(tool, version, manifest):
    lines = [
        f"{tool.name} {version} for Android",
        "",
        f"This package is an unofficial build of {tool.name} that runs on the Android runtime (ART).",
        f"Upstream:       {tool.homepage}",
        f"Release:        {tool.page.replace('{version}', version)}",
        f"Compiler build: {manifest.get('compilerBuild', '')}",
        f"KSP:            {manifest.get('kspVersion', '')}",
        "",
        "It is made from the published Maven artifacts of the components below: their classes are merged into one jar,",
        "references to JDK classes that Android does not have are redirected to small replacements, and the result is",
        "converted to DEX. lib/kotlin-stdlib is the unchanged upstream artifact.",
        "",
        "Licenses:",
    ]
    for item in tool.licenses:
        lines.append(f"- {item.name}: {item.spdx} (see {item.file}); {item.url}")
    lines += ["", f"Packaging scripts: https://github.com/{repository()}", ""]
    return "\n".join(lines)


def descriptor(tool, version, revision, entries, manifest_sha256):
    page = tool.page.replace("{version}", version)
    return {
        "schema": 1,
        "id": tool.id,
        "name": tool.name,
        "summary": tool.summary,
        "version": version,
        "revision": revision,
        "tag": tool.package_tag(version),
        "channel": "stable",
        "abi": ABI,
        "minApi": tool.min_api,
        "entry": tool.entry,
        "libraries": tool.libraries,
        "launch": tool.launch,
        "requiresGlibc": "",
        "upstream": {"version": version, "tag": tool.tag.replace("{version}", version), "commit": "", "page": page,
                     "url": page, "sha256": manifest_sha256, "size": 0},
        "runtime": [],
        "patchelf": "",
        "license": tool.license,
        "licenses": [{"name": x.name, "spdx": x.spdx, "file": x.file, "url": x.url} for x in tool.licenses],
        "payload": {"files": len(entries), "bytes": sum(len(e.data) for e in entries)},
    }


def build(tool, archive, out, revision=None):
    """打一个包；返回 (zip 路径, 描述 JSON 路径)"""
    files = source_files(archive, tool)
    version, build_revision, manifest = check(tool, files)
    revision = build_revision if revision is None else revision
    if revision < 1:
        raise PackagerError("修订号从 1 开始")
    entries = list(files.values()) + additions(tool, version, manifest)
    described = descriptor(tool, version, revision, entries, files[MANIFEST].sha256)
    return write(tool, described, entries, out, lambda published: release_notes(tool, published, manifest))


def release_notes(tool, published, manifest):
    return "\n".join([
        f"{tool.name} {published['version']}，在 Android 上运行的构建。",
        "",
        f"- 编译器构建 `{manifest.get('compilerBuild', '')}`，KSP `{manifest.get('kspVersion', '')}`，"
        f"编译器插件：{manifest.get('plugins', '').replace(',', '、')}",
        f"- 上游：[{published['upstream']['tag']}]({published['upstream']['page']})",
        f"- 本包：`{published['asset']}`，{published['size']:,} 字节（展开 {published['expandedSize']:,}），"
        f"SHA-256 `{published['sha256']}`",
        f"- 工具链的文件由 AIDE+ 的构建任务 `updateKotlinc` 生成，这里加上许可证、`{NOTICE}` 与 `{DESCRIPTOR}`",
        "",
    ])


def verify(tool, archive, metadata):
    """只看 zip 与描述核对一个打好的包；有任何不符抛 PackagerError"""
    archive = Path(archive)
    published = json.loads(Path(metadata).read_text(encoding="utf-8"))
    data = archive.read_bytes()
    entries = archives.read_zip(archive, tool.id)
    inside = entries.pop(DESCRIPTOR, None)
    added = {item.file for item in tool.licenses} | {NOTICE}
    version, _, manifest = check(tool, {path: e for path, e in entries.items() if path not in added})
    revision = published.get("revision")
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
        raise PackagerError("描述里的兼容修订号不合法")
    for entry in additions(tool, version, manifest):
        if entries.get(entry.path) != entry:
            raise PackagerError(f"{entry.path} 不是仓库里的那份")
    described = descriptor(tool, version, revision, list(entries.values()), entries[MANIFEST].sha256)
    if inside is None or inside.data != to_json(described).encode("utf-8"):
        raise PackagerError("包内描述不符")
    tag = tool.package_tag(version)
    expected = {**described, "tag": tag, "asset": f"{tag}-android-arm64.zip", "sha256": hashlib.sha256(data).hexdigest(),
                "size": len(data), "expandedSize": sum(len(e.data) for e in entries.values()) + len(inside.data)}
    if published != expected or archive.name != expected["asset"]:
        raise PackagerError(f"{archive.name} 与描述 JSON 不符")
    return [f"{MANIFEST} 与钉住的相同，列出的 {sum(k.startswith('sha256.') for k in manifest)} 个文件都相符"]
