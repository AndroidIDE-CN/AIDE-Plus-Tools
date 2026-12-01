"""独立核对一个已打好的包：只看 zip、描述与官方发布，不信打包过程。"""

import hashlib
import json
from pathlib import Path

from . import archives
from .build import check_libraries, descriptor
from .elf import Elf, compare
from .errors import PackagerError
from .tool import DESCRIPTOR, NOTICE, ROOT, load_runtime


def verify(tool, source, archive, metadata):
    """返回核对说明；有任何不符抛 PackagerError"""
    archive, metadata = Path(archive), Path(metadata)
    published = json.loads(metadata.read_text(encoding="utf-8"))
    data = archive.read_bytes()
    problems, notes = [], []

    def expect(name, actual, wanted):
        if actual != wanted:
            problems.append(f"{name} 是 {actual!r}，应为 {wanted!r}")

    expect("sha256", published["sha256"], hashlib.sha256(data).hexdigest())
    expect("size", published["size"], len(data))
    expect("asset", published["asset"], archive.name)
    entries = archives.read_zip(archive, tool.id)
    expect("expandedSize", published["expandedSize"], sum(len(e.data) for e in entries.values()))
    inside = json.loads(entries[DESCRIPTOR].data)
    extra = {"tag", "asset", "sha256", "size", "expandedSize"}
    expect("包内描述", inside, {k: v for k, v in published.items() if k not in extra})
    expect("tag", published["tag"], tool.package_tag(source.version, published["revision"]))

    payload = [e for e in entries.values() if e.path != DESCRIPTOR]
    runtime = load_runtime()
    used = [runtime[use["package"]] for use in tool.runtime]
    expect("描述", inside, json.loads(json.dumps(descriptor(tool, source, inside["revision"], payload, used))))

    official = archives.read_tar(source.data, tool.root)
    patches = {p.file: p for p in tool.patches}
    identical = 0
    for path, entry in official.items():
        packed = entries.get(path)
        if packed is None:
            problems.append(f"少了上游的 {path}")
        elif packed.executable != entry.executable:
            problems.append(f"{path} 的可执行位变了")
        elif path in patches:
            rule = patches[path]
            changes, wrong = compare(Elf.parse(entry.data), Elf.parse(packed.data), rule.interpreter, rule.runpath)
            notes.append(f"{path}: " + "；".join(changes))
            problems.extend(f"{path}: {text}" for text in wrong)
        elif packed.data != entry.data:
            problems.append(f"{path} 与官方不同")
        else:
            identical += 1
    notes.insert(0, f"与官方逐字节相同的文件 {identical} 个")

    expected = set(official) | {DESCRIPTOR, NOTICE}
    for use, package in zip(tool.runtime, used):
        for name in use["files"]:
            path = f"{tool.libraries}/{name}"
            expected.add(path)
            pinned = package.files[name]
            if path not in entries:
                problems.append(f"少了运行库 {path}")
            elif entries[path].sha256 != pinned["packaged"] or entries[path].executable != pinned["executable"]:
                problems.append(f"运行库 {path} 与清单不符")
    for item in tool.licenses:
        expected.add(item.file)
        if item.file not in entries:
            problems.append(f"少了许可证 {item.file}")
        elif item.source.startswith("repo:") and entries[item.file].data != (ROOT / item.source[5:]).read_bytes():
            problems.append(f"许可证 {item.file} 与仓库里的不同")
    unexpected = sorted(set(entries) - expected)
    if unexpected:
        problems.append(f"多了文件 {unexpected}")
    if not problems:
        check_libraries(tool, entries)
        notes.append(f"运行库 {sum(len(u['files']) for u in tool.runtime)} 个，依赖与符号版本齐全")
    if problems:
        raise PackagerError(f"{archive.name} 核对不通过：\n- " + "\n- ".join(problems))
    return notes
