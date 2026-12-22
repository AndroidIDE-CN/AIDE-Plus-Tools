"""冒烟：把包解开，用包里的加载器与运行库真的跑起来。

步骤写在 tool.json 的 smoke 里。占位符：{root} 安装根、{project} 样例工程（复制出来的）、{temp} 临时目录、
{version} 版本号、{commit} 官方 tag 所指提交的前 7 位、{compiler} 本机的 C++ 编译器。
expect 里的每一项都要出现在输出里；一项写成列表时，出现其中一个就行。
"""

import json
import os
import queue
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import zipfile
from pathlib import Path

from .errors import PackagerError

COMMAND_TIMEOUT = 300
LSP_TIMEOUT = 300


def extract(archive, directory):
    with zipfile.ZipFile(archive) as source:
        for info in source.infolist():
            target = Path(directory) / info.filename
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read(info))
            target.chmod(stat.S_IMODE(info.external_attr >> 16))


def run(tool, archive, log=print):
    with tempfile.TemporaryDirectory(prefix="smoke-") as temp:
        # 路径带空格与非 ASCII：顺便验证启动不依赖路径里没有这些字符
        base = Path(temp).resolve()
        extract(archive, base / "install dir")
        described = json.loads((base / "install dir" / tool.id / "aide-component.json").read_text("utf-8"))
        values = {"root": str(base / "install dir" / tool.id), "temp": str(base / "temp"),
                  "version": described["version"], "commit": described["upstream"]["commit"][:7],
                  "compiler": next((c for c in map(shutil.which, ("clang++", "g++", "c++")) if c), "clang++")}
        (base / "temp").mkdir()
        for index, step in enumerate(tool.smoke):
            project = base / f"project{index}"
            if "project" in step:
                shutil.copytree(tool.directory / step["project"], project)
                for path, content in step.get("write", {}).items():
                    (project / path).write_text(_fill(content, {**values, "project": str(project)}), encoding="utf-8")
            else:
                project.mkdir()
            current = {**values, "project": str(project)}
            log(f"[{step['type']}] {step['title']}")
            {"command": _command, "lsp": _lsp}[step["type"]](step, current, log)


def _fill(value, values):
    if isinstance(value, str):
        for key, text in values.items():
            value = value.replace("{" + key + "}", text)
        return value
    if isinstance(value, list):
        return [_fill(v, values) for v in value]
    if isinstance(value, dict):
        return {k: _fill(v, values) for k, v in value.items()}
    return value


def _environment(step, values):
    environment = {k: v for k, v in os.environ.items() if not k.startswith(("GITHUB_", "ACTIONS_", "RUNNER_", "LD_"))}
    environment.update({"HOME": values["temp"], "TMPDIR": values["temp"]})
    environment.update(_fill(step.get("env", {}), values))
    return environment


def _command(step, values, log):
    command = _fill(step["run"], values)
    try:
        done = subprocess.run(command, cwd=_fill(step.get("cwd", "{project}"), values), env=_environment(step, values),
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                              timeout=COMMAND_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise PackagerError(f"{step['title']}：{error}") from error
    output = done.stdout + done.stderr
    log("    " + output.strip().replace("\n", "\n    ")[:2000])
    if done.returncode != 0:
        raise PackagerError(f"{step['title']}：退出码 {done.returncode}")
    for wanted in _fill(step.get("expect", []), values):
        choices = [wanted] if isinstance(wanted, str) else wanted
        if not any(text in output for text in choices):
            raise PackagerError(f"{step['title']}：输出里没有 {' 或 '.join(map(repr, choices))}")
    for path in _fill(step.get("exists", []), values):
        if not os.path.exists(path):
            raise PackagerError(f"{step['title']}：没有生成 {path}")


class LspClient:
    """最小的 stdio LSP 客户端：发请求、等响应、收通知，服务器的反向请求一律回空"""

    def __init__(self, command, cwd, environment):
        self._process = subprocess.Popen(command, cwd=cwd, env=environment, stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self._messages = queue.Queue()
        self._id = 0
        self.notifications = []
        self.errors = []
        self._threads = [threading.Thread(target=work, daemon=True) for work in (self._read, self._drain)]
        for thread in self._threads:
            thread.start()

    def _read(self):
        stream = self._process.stdout
        while True:
            length = None
            while True:
                line = stream.readline()
                if not line:
                    self._messages.put(None)
                    return
                line = line.strip()
                if not line:
                    break
                name, _, value = line.partition(b":")
                if name.lower() == b"content-length":
                    length = int(value)
            if length is None:
                continue
            self._messages.put(json.loads(stream.read(length)))

    def _drain(self):
        for line in self._process.stderr:
            self.errors.append(line.decode("utf-8", "replace").rstrip())

    def _send(self, message):
        body = json.dumps({"jsonrpc": "2.0", **message}).encode("utf-8")
        try:
            self._process.stdin.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
            self._process.stdin.flush()
        except OSError as error:
            raise PackagerError(f"语言服务器已退出：{error}；{self.tail()}") from error

    def notify(self, method, params):
        self._send({"method": method, "params": params})

    def request(self, method, params, timeout=None):
        self._id += 1
        wanted = self._id
        self._send({"id": wanted, "method": method, "params": params})
        message = self._until(lambda m: m.get("id") == wanted and "method" not in m, timeout, method)
        if "error" in message:
            raise PackagerError(f"{method} 出错：{message['error']}")
        return message.get("result")

    def wait_notification(self, method, accept, timeout=None):
        for message in self.notifications:
            if message["method"] == method and accept(message["params"]):
                return message["params"]
        return self._until(lambda m: m.get("method") == method and accept(m.get("params")), timeout, method)["params"]

    def _until(self, accept, timeout, what):
        deadline = time.monotonic() + (LSP_TIMEOUT if timeout is None else timeout)
        while True:
            try:
                message = self._messages.get(timeout=max(0.01, deadline - time.monotonic()))
            except queue.Empty:
                raise PackagerError(f"等 {what} 超时；{self.tail()}") from None
            if message is None:
                raise PackagerError(f"等 {what} 时语言服务器退出了；{self.tail()}")
            if "method" in message and "id" in message:
                empty = [None] * len(message["params"]["items"]) if message["method"] == "workspace/configuration" else None
                self._send({"id": message["id"], "result": empty})
                continue
            if "method" in message:
                self.notifications.append(message)
            if accept(message):
                return message

    def exit(self, timeout=60):
        self.request("shutdown", None, timeout)
        self.notify("exit", None)
        try:
            return self._process.wait(timeout)
        except subprocess.TimeoutExpired:
            raise PackagerError("exit 之后语言服务器没有退出") from None

    def kill(self):
        """收尾：还在跑就结束它，等管道读完再关"""
        if self._process.poll() is None:
            self._process.kill()
        self._process.wait()
        for thread in self._threads:
            thread.join(10)
        for stream in (self._process.stdin, self._process.stdout, self._process.stderr):
            try:
                stream.close()
            except OSError:
                # 进程已退出，没发完的数据不用管
                pass

    def tail(self):
        return "stderr：" + " | ".join(self.errors[-8:])


def _lsp(step, values, log):
    project = Path(values["project"])
    document = project / step["open"]
    text = document.read_text(encoding="utf-8")
    uri = document.as_uri()
    client = LspClient(_fill(step["run"], values), _fill(step.get("cwd", "{project}"), values),
                       _environment(step, values))
    try:
        result = client.request("initialize", {
            "processId": os.getpid(), "rootUri": project.as_uri(), "capabilities": {
                "general": {"positionEncodings": ["utf-16"]},
                "textDocument": {"publishDiagnostics": {}, "completion": {"completionItem": {}}},
            }, "initializationOptions": _fill(step.get("options", {}), values)})
        capabilities = result["capabilities"]
        # 没有选项的能力写成 {}，也算有
        offered = sorted(k for k, v in capabilities.items() if v is not None and v is not False)
        log(f"    initialize：{offered}")
        missing = [name for name in step.get("capabilities", []) if name not in offered]
        if missing:
            raise PackagerError(f"{step['title']}：能力里没有 {missing}")
        client.notify("initialized", {})
        client.notify("textDocument/didOpen", {"textDocument": {
            "uri": uri, "languageId": step["language"], "version": 1, "text": text}})
        if "prime" in step:
            # clice 打开文件只建索引，来了请求才编译、才推诊断
            client.request(step["prime"], {"textDocument": {"uri": uri}})
        wanted = step["diagnostic"]
        # 部分服务器先发一份空的，等到真正编译出结果的那份
        params = client.wait_notification("textDocument/publishDiagnostics", lambda p: p["uri"] == uri and any(
            wanted in d["message"] for d in p["diagnostics"]))
        log("    诊断：" + "；".join(d["message"].splitlines()[0] for d in params["diagnostics"]))
        point = step["completion"]
        line = next(i for i, row in enumerate(text.splitlines()) if point["after"] in row)
        character = text.splitlines()[line].index(point["after"]) + len(point["after"])
        items = client.request("textDocument/completion", {
            "textDocument": {"uri": uri}, "position": {"line": line, "character": character},
            "context": {"triggerKind": 1}}) or []
        items = items["items"] if isinstance(items, dict) else items
        labels = [item.get("filterText") or item["label"] for item in items]
        if not any(point["label"] in label for label in labels):
            raise PackagerError(f"{step['title']}：补全里没有 {point['label']}，只有 {labels[:20]}")
        log(f"    补全 {len(labels)} 项，有 {point['label']}")
        code = client.exit()
        if code != 0:
            raise PackagerError(f"{step['title']}：退出码 {code}；{client.tail()}")
        log("    shutdown / exit：退出码 0")
    finally:
        client.kill()
