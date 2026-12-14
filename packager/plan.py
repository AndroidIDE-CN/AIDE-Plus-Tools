"""决定要打哪些包：比对上游版本与自己已发布的 Release。"""

from . import upstream
from .errors import PackagerError
from .tool import CHANNELS, Prebuilt, check_version, version_key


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
    """返回要打的 (官方版本, 兼容修订号, 通道)；没有要打的返回 None

    - 没指定版本：取该通道最新的上游版本；已有 Release 就不打，除非 force
    - 指定版本：预发布的版本要明确选 preview，避免手误把每日构建发成稳定版
    - 旧 tag 的 revision 只用于兼容旧客户端；官方 tag 重打时固定不变
    """
    if channel not in CHANNELS:
        raise PackagerError(f"通道不认识：{channel}")
    if isinstance(tool, Prebuilt):
        if channel != "stable":
            raise PackagerError(f"{tool.id} 只有稳定版")
        versions = _prebuilt_versions(tool)
        chosen_version = version or max(versions, key=version_key, default="")
        if chosen_version not in versions:
            raise PackagerError(f"{tool.id} 没有可用的预制版本 {chosen_version}")
        check_version(chosen_version)
        tag = tool.package_tag(chosen_version)
        if tag in _published_tags(tool, own_releases) and not force:
            return None
        return chosen_version, _compat_revision(tool, chosen_version, own_releases), "stable"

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
    tags = _published_tags(tool, own_releases)
    tag = tool.package_tag(chosen.version)
    if tag in tags and not force:
        return None
    existing = published(tool, own_releases)
    if not version and not force and any(version_key(v) > version_key(chosen.version) and _stable(upstream_releases, v)
                                         for v in existing):
        # 上游撤回了更新的版本时不往回发
        return None
    return chosen.version, _compat_revision(tool, chosen.version, own_releases), chosen.channel


def _published_tags(tool, releases):
    return {release["tag_name"] for release in releases
            if not release.get("draft") and tool.parse_package_tag(release.get("tag_name", "")) is not None}


def _compat_revision(tool, version, releases):
    """给官方 tag 配一个固定的正数 revision，供旧 AIDE+ 继续读取。"""
    return published(tool, releases).get(version, 0) + 1


def _prebuilt_versions(tool):
    """预制工具的 known 键记录内部构建版本，取其 upstream 部分作为公开版本。"""
    result = {}
    for build in tool.known:
        version, separator, build_revision = build.rpartition("-")
        if separator and build_revision.isdigit() and version:
            try:
                check_version(version)
            except PackagerError:
                continue
            result[version] = max(result.get(version, 0), int(build_revision))
    return result


def _prebuilt_source_tag(tool, version, releases):
    # 首次迁移用历史包，以后也可以直接从官方 tag 重新核对清单。
    official = tool.package_tag(version)
    if official in _published_tags(tool, releases):
        return official
    legacy = []
    for release in releases:
        parsed = tool.parse_package_tag(release.get("tag_name", ""))
        if parsed is not None and parsed[0] == version and parsed[1] > 0 and not release.get("draft"):
            legacy.append((parsed[1], tool.package_tag(version, parsed[1])))
    if not legacy:
        raise PackagerError(f"{tool.id} 没有可供重封装的已发布包 {version}")
    return max(legacy)[1]


def _stable(upstream_releases, version):
    return not any(r.version == version and r.prerelease for r in upstream_releases)


def matrix(tools, own_releases, channel, version, force):
    entries = []
    for tool in tools:
        releases = [] if isinstance(tool, Prebuilt) else upstream.releases(tool, version)
        chosen = plan(tool, releases, own_releases, channel, version, force)
        if chosen:
            entry = {"tool": tool.id, "version": chosen[0], "revision": chosen[1], "channel": chosen[2],
                     "tag": tool.package_tag(chosen[0])}
            if isinstance(tool, Prebuilt):
                entry["sourceTag"] = _prebuilt_source_tag(tool, chosen[0], own_releases)
            entries.append(entry)
    return entries
