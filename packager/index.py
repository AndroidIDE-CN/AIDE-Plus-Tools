"""index.json：应用读的固定地址。由全部已发布的 Release 重新算出来，不在旧文件上增量改，所以重跑、并发、删 Release 都不会留下脏数据。"""

import json

from . import net
from .build import to_json
from .errors import PackagerError
from .tool import CHANNELS, check_sha256, repository, version_key

SCHEMA = 1
_COPIED = ("id", "version", "revision", "channel", "abi", "minApi", "entry", "libraries", "launch", "requiresGlibc",
           "upstream", "runtime", "license", "licenses", "payload", "tag", "sha256", "size", "expandedSize")


def entry(tool, release, metadata):
    """一个 Release + 它的描述 → 索引里的一条；核对两边对得上"""
    tag = release["tag_name"]
    version, tag_revision = tool.parse_package_tag(tag)
    revision = metadata.get("revision")
    valid_revision = type(revision) is int and 1 <= revision <= 999999
    legacy_revision_matches = valid_revision and tag_revision > 0 and revision == tag_revision
    official_revision_is_compatible = valid_revision and tag_revision == 0
    if ((metadata["id"], metadata["version"], metadata["tag"]) != (tool.id, version, tag)
            or not (legacy_revision_matches or official_revision_is_compatible)):
        raise PackagerError(f"{tag} 的描述与 tag 不符")
    if metadata["channel"] not in CHANNELS or bool(release.get("prerelease")) != (metadata["channel"] == "preview"):
        raise PackagerError(f"{tag} 的通道与 Release 不符")
    asset = next((a for a in release["assets"] if a["name"] == metadata["asset"]), None)
    if asset is None:
        raise PackagerError(f"{tag} 没有 {metadata['asset']}")
    check_sha256(metadata["sha256"], tag)
    if asset["size"] != metadata["size"] or asset.get("digest") not in (None, "", f"sha256:{metadata['sha256']}"):
        raise PackagerError(f"{tag} 的安装包与描述不符")
    url = asset["browser_download_url"]
    if not url.startswith(f"https://github.com/{repository()}/releases/download/{tag}/"):
        raise PackagerError(f"{tag} 的下载地址不合约定：{url}")
    result = {key: metadata[key] for key in _COPIED}
    result.update({"url": url, "publishedAt": release["published_at"]})
    return result


def build(tools, releases, fetch):
    """fetch(地址) -> 描述 JSON 的内容"""
    components = []
    for tool in tools:
        entries = []
        for release in releases:
            if release.get("draft") or tool.parse_package_tag(release["tag_name"]) is None:
                continue
            name = release["tag_name"] + ".json"
            asset = next((a for a in release["assets"] if a["name"] == name), None)
            if asset is None:
                raise PackagerError(f"{release['tag_name']} 没有 {name}")
            entries.append(entry(tool, release, json.loads(fetch(asset["browser_download_url"]))))
        if not entries:
            continue
        entries.sort(key=lambda e: (version_key(e["version"]), e["revision"]), reverse=True)
        # 旧客户端以 (version, revision) 去重并排序，官方包必须能作为更新被选中。
        legacy = {e["version"]: e["revision"] for e in reversed(entries) if e["tag"] != tool.package_tag(e["version"])}
        for item in entries:
            if item["tag"] == tool.package_tag(item["version"]) and item["revision"] <= legacy.get(item["version"], 0):
                raise PackagerError(f"{item['tag']} 的兼容 revision 必须高于所有历史包")
        components.append({"id": tool.id, "name": tool.name, "summary": tool.summary, "homepage": tool.homepage,
                           "license": tool.license, "releases": entries})
    return to_json({"schema": SCHEMA, "components": components})


def from_github(tools):
    return build(tools, net.api_pages(f"repos/{repository()}/releases"), net.get)
