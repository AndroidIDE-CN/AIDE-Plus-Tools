"""工具配置（tools/<id>/tool.json）与运行库清单（runtime/manifest.json）。"""

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from .archives import safe_path
from .errors import PackagerError

ROOT = Path(__file__).resolve().parent.parent
DESCRIPTOR = "aide-component.json"
NOTICE = "NOTICE-ANDROID.txt"
ABI = "arm64-v8a"
CHANNELS = ("stable", "preview")

_ID = re.compile(r"[a-z][a-z0-9-]{0,39}")
_VERSION = re.compile(r"\d{1,9}(?:\.\d{1,12}){1,3}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")


@dataclass(frozen=True)
class Patch:
    file: str
    interpreter: str
    runpath: str


@dataclass(frozen=True)
class RuntimePackage:
    """一个 Termux glibc 包：从哪取、校验值、里面要的文件"""
    name: str
    version: str
    url: str
    sha256: str
    size: int
    directory: str
    strip: tuple
    files: dict
    license: str
    homepage: str
    sources: tuple

    @property
    def archive_name(self):
        return self.url.rsplit("/", 1)[1]

    @property
    def archive_tag(self):
        """Termux 的软件源只留最新版，用过的 deb 另存一份在本仓库的 Release 里"""
        return f"runtime-{self.name}-{self.version}"

    def urls(self):
        return [self.url, f"https://github.com/{repository()}/releases/download/{self.archive_tag}/{self.archive_name}"]


@dataclass(frozen=True)
class License:
    name: str
    spdx: str
    file: str
    source: str
    url: str


@dataclass(frozen=True)
class Package:
    """两类工具共有的部分：标识、包的布局、许可证、Release 的命名"""
    id: str
    name: str
    summary: str
    homepage: str
    license: str
    directory: Path
    entry: str
    libraries: str
    launch: str
    min_api: int
    licenses: tuple

    def package_tag(self, version, revision=None):
        """新 Release 用官方版本 tag；传入正数只用于构造历史 tag。"""
        return f"{self.id}-{version}" if revision in (None, 0) else f"{self.id}-{version}-{revision}"

    def parse_package_tag(self, tag):
        """Release tag → (版本, tag 修订号)；官方 tag 的修订号为 0。"""
        prefix = re.escape(self.id) + r"-(" + _VERSION.pattern + r")"
        official = re.fullmatch(prefix, tag)
        if official:
            return official.group(1), 0
        legacy = re.fullmatch(prefix + r"-([1-9]\d{0,5})", tag)
        return (legacy.group(1), int(legacy.group(2))) if legacy else None


@dataclass(frozen=True)
class Tool(Package):
    """由官方的 aarch64 Linux 构建重新打包的工具"""
    repository: str
    tag: str
    asset: str
    checksums: str
    root: str
    patchelf: str
    patches: tuple
    runtime: tuple
    known: dict
    smoke: tuple

    def version_of(self, tag):
        """上游 tag 里的版本号；不是发布版的 tag 返回 None"""
        prefix, suffix = self.tag.split("{version}")
        if not tag.startswith(prefix) or not tag.endswith(suffix):
            return None
        version = tag[len(prefix):len(tag) - len(suffix)]
        return version if _VERSION.fullmatch(version) else None

    def asset_of(self, version):
        return self.asset.replace("{version}", version)


@dataclass(frozen=True)
class Prebuilt(Package):
    """在别处为 Android 构建好的工具（packager/prebuilt.py）：这里只加描述与许可证，由人发布"""
    tag: str
    page: str
    known: dict


def repository():
    """本仓库 owner/name。Actions 里取环境变量（fork 里照样能用），本地取 repository.json"""
    name = os.environ.get("GITHUB_REPOSITORY") or _json(ROOT / "repository.json")["repository"]
    if not _REPOSITORY.fullmatch(name):
        raise PackagerError(f"仓库名不合法：{name!r}")
    return name


def version_key(version):
    return tuple(int(part) for part in version.split("."))


def check_version(version):
    if not _VERSION.fullmatch(version):
        raise PackagerError(f"版本号不合法：{version!r}")
    return version


def check_sha256(value, what):
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise PackagerError(f"{what} 的 SHA-256 不合法：{value!r}")
    return value


def tool_ids(root=ROOT):
    return sorted(p.parent.name for p in (root / "tools").glob("*/tool.json"))


def load_tool(tool_id, root=ROOT):
    """Tool 或 Prebuilt（配置里有 "prebuilt"）"""
    if not _ID.fullmatch(tool_id):
        raise PackagerError(f"工具标识不合法：{tool_id!r}")
    directory = root / "tools" / tool_id
    if not (directory / "tool.json").is_file():
        raise PackagerError(f"没有工具 {tool_id}（tools/{tool_id}/tool.json）")
    data = _json(directory / "tool.json")
    try:
        package = data["package"]
        common = dict(
            id=data["id"], name=data["name"], summary=data["summary"], homepage=_https(data["homepage"]),
            license=data["license"], directory=directory,
            entry=safe_path(package["entry"]), libraries=safe_path(package["libraries"]),
            launch=package["launch"], min_api=int(package["minApi"]),
            licenses=tuple(License(x["name"], x["spdx"], safe_path(x["file"]), x["source"], _https(x["url"]))
                           for x in data["licenses"]))
        if "prebuilt" in data:
            return _prebuilt(tool_id, common, data["prebuilt"])
        source = data["source"]
        tool = Tool(
            **common,
            repository=source["repository"], tag=source["tag"], asset=source["asset"],
            checksums=source.get("checksums", ""), root=source["root"],
            patchelf=data.get("patchelf", ""),
            patches=tuple(Patch(safe_path(p["file"]), p["interpreter"], p["runpath"]) for p in data.get("patches", [])),
            runtime=tuple(data["runtime"]),
            known={check_version(v): check_sha256(s, f"{tool_id} {v}") for v, s in data.get("known", {}).items()},
            smoke=tuple(data["smoke"]))
    except KeyError as error:
        raise PackagerError(f"tools/{tool_id}/tool.json 缺少 {error}") from error
    if tool.id != tool_id or not _REPOSITORY.fullmatch(tool.repository) or tool.tag.count("{version}") != 1:
        raise PackagerError(f"tools/{tool_id}/tool.json 的 id / repository / tag 不合法")
    if tool.patches and not tool.patchelf:
        raise PackagerError(f"tools/{tool_id}/tool.json 要改 ELF 就得写明 patchelf 版本")
    return tool


def _prebuilt(tool_id, common, data):
    tool = Prebuilt(**common, tag=data["tag"], page=_https(data["page"]),
                    known={release: check_sha256(s, f"{tool_id} {release}") for release, s in data["known"].items()})
    if tool.id != tool_id or tool.tag.count("{version}") != 1 or tool.page.count("{version}") != 1 \
            or any(tool.parse_package_tag(f"{tool_id}-{release}") is None for release in tool.known) \
            or any(not item.source.startswith("repo:") for item in tool.licenses):
        raise PackagerError(f"tools/{tool_id}/tool.json 的 id / prebuilt / licenses 不合法")
    return tool


def load_runtime(root=ROOT):
    data = _json(root / "runtime" / "manifest.json")
    packages = {}
    for name, item in data["packages"].items():
        files = {}
        for path, entry in item["files"].items():
            files[path] = {"sha256": check_sha256(entry["sha256"], path),
                           "packaged": check_sha256(entry.get("packaged", entry["sha256"]), path),
                           "executable": bool(entry.get("executable", False))}
        strip = tuple(p for p, e in item["files"].items() if e.get("strip"))
        packages[name] = RuntimePackage(
            name, item["version"], _https(item["url"]), check_sha256(item["sha256"], name), int(item["size"]),
            item["directory"], strip, files, item["license"], _https(item["homepage"]), tuple(item["sources"]))
    return packages


def _https(url):
    if not url.startswith("https://"):
        raise PackagerError(f"地址必须是 https：{url}")
    return url


def _json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise PackagerError(f"{path}: {error}") from error
