"""运行库清单的维护：看 Termux 有没有新版本、更新清单、下载清单里的 deb。"""

import hashlib
import json
from pathlib import Path

from . import archives, net
from .errors import PackagerError
from .strip import strip
from .tool import ROOT, load_runtime

TERMUX = "https://packages-cf.termux.dev/apt/termux-glibc/"
PACKAGES = TERMUX + "dists/glibc/stable/binary-aarch64/Packages"
MANIFEST = ROOT / "runtime" / "manifest.json"


def parse_packages(text):
    """Debian Packages 索引 → {包名: 字段}"""
    result = {}
    for block in text.split("\n\n"):
        fields = {}
        for line in block.splitlines():
            if line[:1] not in (" ", "\t") and ": " in line:
                key, value = line.split(": ", 1)
                fields[key] = value
        if "Package" in fields:
            result[fields["Package"]] = fields
    return result


def latest():
    return parse_packages(net.get(PACKAGES).decode("utf-8"))


def check(log=print):
    """列出清单版本与 Termux 当前版本；有新版本返回 True"""
    available, newer = latest(), False
    for name, package in load_runtime().items():
        fields = available.get(name)
        current = fields["Version"] if fields else "（软件源里没有了）"
        newer |= current != package.version
        log(f"{name}: 清单 {package.version}，Termux {current}")
    return newer


def update(name, cache, log=print):
    """把清单里的一个包换成 Termux 当前版本并重算哈希。改完要人看过、打包冒烟过再合并"""
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if name not in data["packages"]:
        raise PackagerError(f"清单里没有 {name}")
    fields = latest().get(name)
    if fields is None:
        raise PackagerError(f"Termux 软件源里没有 {name}")
    url = TERMUX + fields["Filename"]
    deb = net.download([url], fields["SHA256"], int(fields["Size"]), cache)
    item = data["packages"][name]
    item.update({"version": fields["Version"], "url": url, "sha256": fields["SHA256"], "size": int(fields["Size"])})
    for file, content in archives.read_deb(deb, item["directory"], list(item["files"])).items():
        entry = item["files"][file]
        entry["sha256"] = hashlib.sha256(content).hexdigest()
        if entry.get("strip"):
            entry["packaged"] = hashlib.sha256(strip(content)).hexdigest()
        log(f"{file}: {entry['sha256']}")
    MANIFEST.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    log(f"{name} -> {fields['Version']}；sources 里的源码地址要按新版本手工核对")


def fetch(out, cache):
    """把清单里的 deb 下到 out/<Release tag>/，发布时另存一份"""
    for package in load_runtime().values():
        directory = Path(out) / package.archive_tag
        directory.mkdir(parents=True, exist_ok=True)
        (directory / package.archive_name).write_bytes(
            net.download(package.urls(), package.sha256, package.size, cache))
        lines = [f"{package.name} {package.version}（{package.license}），Termux 为 aarch64 构建的原始安装包，供重新打包时取用。", "",
                 f"- 来源：{package.url}", f"- SHA-256：`{package.sha256}`", "", "对应的源码：", ""]
        lines += [f"- {address}" for address in package.sources]
        (Path(out) / f"{package.archive_tag}.md").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
