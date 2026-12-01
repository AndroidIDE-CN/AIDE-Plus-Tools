"""上游发布：列版本、取安装包地址与校验值。"""

from dataclasses import dataclass

from . import net
from .errors import NotFound, PackagerError
from .tool import check_sha256, version_key


@dataclass(frozen=True)
class UpstreamRelease:
    version: str
    tag: str
    prerelease: bool
    url: str
    size: int
    sha256: str
    checksums_url: str
    page: str

    @property
    def channel(self):
        return "preview" if self.prerelease else "stable"


def parse(tool, items):
    """GitHub 发布列表 → 能打包的上游版本（有需要的安装包、不是草稿），新的在前"""
    releases = []
    for item in items:
        version = None if item.get("draft") else tool.version_of(item["tag_name"])
        if version is None:
            continue
        assets = {a["name"]: a for a in item.get("assets", [])}
        asset = assets.get(tool.asset_of(version))
        if asset is None or asset.get("state", "uploaded") != "uploaded":
            continue
        digest = asset.get("digest") or ""
        sums = assets.get(tool.checksums) if tool.checksums else None
        releases.append(UpstreamRelease(
            version, item["tag_name"], bool(item.get("prerelease")), asset["browser_download_url"], int(asset["size"]),
            digest[len("sha256:"):] if digest.startswith("sha256:") else "",
            sums["browser_download_url"] if sums else "", item["html_url"]))
    return sorted(releases, key=lambda r: version_key(r.version), reverse=True)


def releases(tool, version=""):
    """最近的发布；version 是另外一定要查到的版本。

    只翻一页：预发布是每日构建，一页就有几个月。稳定版会被它们挤出这一页，所以单独取 GitHub 标的最新稳定版。
    """
    items = list(net.api(f"repos/{tool.repository}/releases?per_page=100"))
    wanted = ["releases/latest"]
    if version:
        wanted.append("releases/tags/" + tool.tag.replace("{version}", version))
    for path in wanted:
        try:
            item = net.api(f"repos/{tool.repository}/{path}")
        except NotFound:
            continue
        if all(item["tag_name"] != other["tag_name"] for other in items):
            items.append(item)
    return parse(tool, items)


def find(tool, version):
    for release in releases(tool, version):
        if release.version == version:
            return release
    raise PackagerError(f"{tool.id} 上游没有版本 {version} 的 {tool.asset_of(version)}")


def commit(tool, release):
    return net.api(f"repos/{tool.repository}/commits/{release.tag}")["sha"]


def expected_sha256(tool, release):
    """安装包该有的 SHA-256：仓库里钉住的、上游的校验文件、GitHub 记的摘要，有几个核对几个，至少要有一个"""
    values = {}
    if release.version in tool.known:
        values["tool.json known"] = tool.known[release.version]
    if release.sha256:
        values["GitHub digest"] = check_sha256(release.sha256, "GitHub digest")
    if tool.checksums:
        if not release.checksums_url:
            raise PackagerError(f"{release.tag} 没有 {tool.checksums}")
        values[tool.checksums] = _from_checksums(net.get(release.checksums_url).decode("utf-8"),
                                                 tool.asset_of(release.version))
    if not values:
        raise PackagerError(f"{release.tag} 没有可用的校验值")
    if len(set(values.values())) != 1:
        raise PackagerError(f"{release.tag} 的校验值互相矛盾：{values}")
    return next(iter(values.values()))


def _from_checksums(text, name):
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == name:
            return check_sha256(parts[0], name)
    raise PackagerError(f"校验文件里没有 {name}")
