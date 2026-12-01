"""决定要打哪些包：比对上游版本与自己已发布的 Release。"""

from . import upstream
from .errors import PackagerError
from .tool import CHANNELS, check_version, version_key


def published(tool, releases):
    """自己仓库里这个工具已有的 {版本: 最大修订号}；草稿是上次没发完的，不算"""
    result = {}
    for release in releases:
        if release.get("draft"):
            continue
        parsed = tool.parse_package_tag(release["tag_name"])
        if parsed:
            version, revision = parsed
            result[version] = max(revision, result.get(version, 0))
    return result


def plan(tool, upstream_releases, own_releases, channel="stable", version="", force=False):
    """返回要打的 (版本, 修订号, 通道)；没有要打的返回 None

    - 没指定版本：取该通道最新的上游版本；已有 Release 就不打，除非 force
    - 指定版本：预发布的版本要明确选 preview，避免手误把每日构建发成稳定版
    """
    if channel not in CHANNELS:
        raise PackagerError(f"通道不认识：{channel}")
    if version:
        check_version(version)
        chosen = next((r for r in upstream_releases if r.version == version), None)
        if chosen is None:
            raise PackagerError(f"{tool.id} 上游没有 {version}")
        if chosen.channel != channel:
            raise PackagerError(f"{tool.id} {version} 在上游是 {chosen.channel}，选的是 {channel}")
    else:
        chosen = next((r for r in upstream_releases if r.channel == channel), None)
        if chosen is None:
            return None
    existing = published(tool, own_releases)
    revision = existing.get(chosen.version, 0)
    if revision and not force:
        return None
    if not version and not force and any(version_key(v) > version_key(chosen.version) and _stable(upstream_releases, v)
                                         for v in existing):
        # 上游撤回了更新的版本时不往回发
        return None
    return chosen.version, revision + 1, chosen.channel


def _stable(upstream_releases, version):
    return not any(r.version == version and r.prerelease for r in upstream_releases)


def matrix(tools, own_releases, channel, version, force):
    entries = []
    for tool in tools:
        chosen = plan(tool, upstream.releases(tool, version), own_releases, channel, version, force)
        if chosen:
            entries.append({"tool": tool.id, "version": chosen[0], "revision": chosen[1], "channel": chosen[2],
                            "tag": tool.package_tag(chosen[0], chosen[1])})
    return entries
