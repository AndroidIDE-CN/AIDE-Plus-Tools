"""命令行：python3 -m packager <命令>"""

import argparse
import json
import os
import sys
from pathlib import Path

from . import build, index, net, plan, prebuilt, runtime, smoke, upstream, verify
from .errors import PackagerError
from .tool import CHANNELS, Prebuilt, load_tool, repository, tool_ids, version_key


def _parser():
    parser = argparse.ArgumentParser(prog="packager", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name, text, cache=False):
        command = commands.add_parser(name, help=text, description=text)
        if cache:
            command.add_argument("--cache", default=".cache", help="下载缓存目录")
        return command

    planned = add("plan", "决定要打哪些包，输出 JSON（Actions 里写到 GITHUB_OUTPUT 的 matrix）")
    planned.add_argument("--tool", default="all", help="工具标识或 all")
    planned.add_argument("--version", default="", help="上游版本号；空 = 该通道最新")
    planned.add_argument("--channel", default="stable", choices=CHANNELS)
    planned.add_argument("--force", action="store_true", help="已有 Release 也重打同一个官方 tag")
    planned.add_argument("--include-prebuilt", action="store_true", help="在 all 中也计划 kotlinc 等预制工具")

    built = add("build", "打一个包", cache=True)
    built.add_argument("--tool", required=True)
    built.add_argument("--version", default="", help="上游版本号；空 = 最新稳定版")
    built.add_argument("--revision", type=int, default=1)
    built.add_argument("--out", default="out")

    made = add("prebuilt", "把在别处为 Android 构建好的归档打成包（kotlinc）")
    made.add_argument("tool")
    made.add_argument("--archive", required=True, help="构建好的归档")
    made.add_argument("--revision", type=int, default=0, help="兼容旧 AIDE+ 的正数 revision；0 时取包内构建修订")
    made.add_argument("--out", default="out")

    verified = add("verify", "独立核对一个打好的包", cache=True)
    verified.add_argument("archive")

    smoked = add("smoke", "冒烟：真的跑起来（arm64 Linux，或装了 qemu-user 的机器）")
    smoked.add_argument("archive")

    indexed = add("index", "按已发布的 Release 生成 index.json")
    indexed.add_argument("--out", default="index.json")

    runtimes = add("runtime", "运行库清单：check 看新版本，update 换成新版本，fetch 下载", cache=True)
    runtimes.add_argument("action", choices=("check", "update", "fetch"))
    runtimes.add_argument("name", nargs="?", default="", help="update 的包名")
    runtimes.add_argument("--out", default="runtime-archive")

    add("tools", "列出配置了的工具与钉住校验值的最新版本（JSON，CI 用来试打包）")
    return parser


def _tools(name, include_prebuilt=False):
    """由上游发布重新打包的工具；在别处构建好的不归自动流程管"""
    tools = [load_tool(i) for i in (tool_ids() if name == "all" else [name])]
    if name != "all" and isinstance(tools[0], Prebuilt) and not include_prebuilt:
        raise PackagerError(f"{name} 用 prebuilt 命令打包，由人发布")
    return [tool for tool in tools if include_prebuilt or not isinstance(tool, Prebuilt)]


def _metadata(archive):
    path = Path(archive)
    metadata = path.with_name(path.name.replace("-android-arm64.zip", ".json"))
    if metadata == path or not metadata.is_file():
        raise PackagerError(f"{path} 旁边没有描述 JSON")
    return metadata


def _output(matrix):
    text = json.dumps(matrix)
    print(text)
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as file:
            file.write(f"matrix={text}\n")


def _known(args):
    _output([{"tool": t.id, "version": max(t.known, key=version_key), "revision": 1} for t in _tools("all") if t.known])


def _plan(args):
    tools = _tools(args.tool, include_prebuilt=args.include_prebuilt or args.tool != "all")
    if args.version and len(tools) != 1:
        raise PackagerError("指定版本时要选一个工具")
    own = net.api_pages(f"repos/{repository()}/releases")
    _output(plan.matrix(tools, own, args.channel, args.version, args.force))


def _prebuilt(args):
    tool = load_tool(args.tool)
    if not isinstance(tool, Prebuilt):
        raise PackagerError(f"{args.tool} 由上游的发布打包，用 build")
    archive, metadata = prebuilt.build(tool, args.archive, args.out, args.revision or None)
    for note in prebuilt.verify(tool, archive, metadata):
        print(note)
    print(archive)
    print(metadata)


def _build(args):
    tool = _tools(args.tool)[0]
    if args.version:
        release = upstream.find(tool, args.version)
    else:
        release = next((r for r in upstream.releases(tool) if not r.prerelease), None)
        if release is None:
            raise PackagerError(f"{tool.id} 上游没有稳定版")
    source = build.fetch_source(tool, release, args.cache)
    archive, metadata = build.build(tool, source, args.revision, args.out, args.cache)
    print(archive)
    print(metadata)


def _verify(args):
    described = json.loads(_metadata(args.archive).read_text(encoding="utf-8"))
    tool = load_tool(described["id"])
    if isinstance(tool, Prebuilt):
        for note in prebuilt.verify(tool, args.archive, _metadata(args.archive)):
            print(note)
        return
    source = build.fetch_source(tool, upstream.find(tool, described["version"]), args.cache)
    for note in verify.verify(tool, source, args.archive, _metadata(args.archive)):
        print(note)


def _smoke(args):
    described = json.loads(_metadata(args.archive).read_text(encoding="utf-8"))
    smoke.run(_tools(described["id"])[0], args.archive)


def _index(args):
    content = index.from_github([load_tool(i) for i in tool_ids()])
    path = Path(args.out)
    if path.is_file() and path.read_text(encoding="utf-8") == content:
        print("index.json 没有变化")
        return
    path.write_text(content, encoding="utf-8", newline="\n")
    print("index.json 已更新")


def _runtime(args):
    if args.action == "check":
        runtime.check()
    elif args.action == "update":
        runtime.update(args.name, args.cache)
    else:
        runtime.fetch(args.out, args.cache)


def main(arguments=None):
    args = _parser().parse_args(arguments)
    actions = {"plan": _plan, "build": _build, "prebuilt": _prebuilt, "verify": _verify, "smoke": _smoke, "index": _index, "runtime": _runtime,
               "tools": _known}
    try:
        actions[args.command](args)
    except PackagerError as error:
        print(f"错误：{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
