"""造一整套假的上游：工具配置、上游 tar、Termux deb。不联网。"""

import hashlib
import io
import tarfile
from pathlib import Path

from packager.build import Source
from packager.strip import strip
from packager.tool import License, RuntimePackage, Tool

from .elfmaker import library, make

GLIBC_DIRECTORY = "data/data/com.termux/files/usr/glibc/lib"
COMMIT = "0123456789abcdef0123456789abcdef01234567"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def tar(files, links=(), compression="gz"):
    """files: {路径: (内容, 可执行)}"""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:" + compression) as archive:
        for path, (data, executable) in files.items():
            info = tarfile.TarInfo(path)
            info.size, info.mode = len(data), 0o755 if executable else 0o644
            archive.addfile(info, io.BytesIO(data))
        for path, target in links:
            info = tarfile.TarInfo(path)
            info.type, info.linkname = tarfile.SYMTYPE, target
            archive.addfile(info)
    return buffer.getvalue()


def deb(files, links=()):
    data = tar(files, links, "xz")
    members = [(b"debian-binary", b"2.0\n"), (b"control.tar.xz", b"odd"), (b"data.tar.xz", data)]
    out = b"!<arch>\n"
    for name, body in members:
        out += name.ljust(16) + b"0".ljust(12) + b"0".ljust(6) + b"0".ljust(6) + b"100644".ljust(8)
        out += str(len(body)).encode().ljust(10) + b"\x60\n" + body + (b"\n" if len(body) & 1 else b"")
    return out


GLIBC = {
    "ld-linux-aarch64.so.1": (library("ld-linux-aarch64.so.1", ("GLIBC_2.17",)), True),
    "libc.so.6": (library("libc.so.6", ("GLIBC_2.17", "GLIBC_2.34"), ("ld-linux-aarch64.so.1",)), False),
}
GCC = {"libstdc++.so.6": (library("libstdc++.so.6", ("GLIBCXX_3.4",), ("libc.so.6",), debug=b"debug" * 500), False)}

GLIBC_DEB = deb({f"{GLIBC_DIRECTORY}/{name}": value for name, value in GLIBC.items()})
# 与真的包一样：libstdc++.so.6 是指向带版本号文件的链接
GCC_DEB = deb({f"{GLIBC_DIRECTORY}/libstdc++.so.6.0.33": GCC["libstdc++.so.6"]},
              [(f"{GLIBC_DIRECTORY}/libstdc++.so.6", "libstdc++.so.6.0.33")])

PROGRAM = make(needed=("libstdc++.so.6", "libc.so.6"),
               needs={"libc.so.6": ["GLIBC_2.17", "GLIBC_2.34"], "libstdc++.so.6": ["GLIBCXX_3.4"]})
UPSTREAM = {
    "demo-linux/program": (PROGRAM, True),
    "demo-linux/share/data.txt": (b"data", False),
    "demo-linux/LICENSE": (b"MIT License", False),
}
UPSTREAM_TAR = tar(UPSTREAM)


def runtime():
    def package(name, version, data, files, stripped=()):
        pinned = {}
        for file, (content, executable) in files.items():
            pinned[file] = {"sha256": sha256(content), "executable": executable,
                            "packaged": sha256(strip(content) if file in stripped else content)}
        url = f"https://packages.example.org/{name}_{version}_aarch64.deb"
        return RuntimePackage(name, version, url, sha256(data), len(data), GLIBC_DIRECTORY, tuple(stripped), pinned,
                              "LGPL-2.1-or-later", "https://example.org", ("https://example.org/source.tar.xz",))

    return {"glibc": package("glibc", "2.44", GLIBC_DEB, GLIBC),
            "gcc-libs-glibc": package("gcc-libs-glibc", "14.2.1-1", GCC_DEB, GCC, ("libstdc++.so.6",))}


def tool(**changes):
    values = dict(
        id="demo", name="Demo", summary="A demo", homepage="https://example.org/demo", license="MIT",
        directory=Path(__file__).parent, repository="example/demo", tag="v{version}", asset="demo-{version}.tar.gz",
        checksums="", root="demo-linux", entry="program", libraries="lib", launch="cwd:.", min_api=26, patchelf="",
        patches=(), runtime=({"package": "glibc", "files": list(GLIBC)},
                             {"package": "gcc-libs-glibc", "files": list(GCC)}),
        licenses=(License("Demo", "MIT", "LICENSE", "upstream:LICENSE", "https://example.org/demo"),
                  License("GNU C Library", "LGPL-2.1-or-later", "licenses/LGPL-2.1.txt", "repo:licenses/LGPL-2.1.txt",
                          "https://example.org/glibc")),
        known={"1.2.0": sha256(UPSTREAM_TAR)}, smoke=())
    values.update(changes)
    return Tool(**values)


def source(data=UPSTREAM_TAR, version="1.2.0", channel="stable"):
    return Source(version, f"v{version}", channel, COMMIT, f"https://example.org/demo-{version}.tar.gz",
                  f"https://example.org/demo/releases/v{version}", sha256(data), len(data), data)


def download(urls, digest, size, cache):
    """顶替 net.download"""
    data = {sha256(GLIBC_DEB): GLIBC_DEB, sha256(GCC_DEB): GCC_DEB}[digest]
    assert len(data) == size
    return data


def upstream_item(version, prerelease=False, **changes):
    item = {"tag_name": f"v{version}", "draft": False, "prerelease": prerelease,
            "html_url": f"https://example.org/demo/releases/v{version}",
            "assets": [{"name": f"demo-{version}.tar.gz", "size": 10, "state": "uploaded",
                        "digest": "sha256:" + "a" * 64, "browser_download_url": f"https://example.org/demo-{version}.tar.gz"}]}
    item.update(changes)
    return item


def own_release(tag, prerelease=False, draft=False):
    return {"tag_name": tag, "draft": draft, "prerelease": prerelease, "assets": [],
            "published_at": "2026-12-01T00:00:00Z"}
