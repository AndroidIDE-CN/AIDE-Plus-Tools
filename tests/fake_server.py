"""冒烟测试用的假语言服务器。参数是要模拟的毛病。"""

import json
import sys

fault = sys.argv[1] if len(sys.argv) > 1 else ""


def read():
    length = None
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            sys.exit(3)
        if not line.strip():
            return json.loads(sys.stdin.buffer.read(length))
        if line.lower().startswith(b"content-length:"):
            length = int(line.split(b":")[1])


def send(**message):
    body = json.dumps({"jsonrpc": "2.0", **message}).encode()
    sys.stdout.buffer.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
    sys.stdout.buffer.flush()


while True:
    message = read()
    method = message.get("method")
    if method == "initialize":
        # 反向请求：客户端必须先答，服务器才继续
        send(id="server-1", method="workspace/configuration", params={"items": [{}, {}]})
        answer = read()
        assert answer["id"] == "server-1" and answer["result"] == [None, None], answer
        send(id=message["id"], result={"capabilities": {} if fault == "capability" else {"completionProvider": {}}})
    elif method == "textDocument/didOpen":
        uri = message["params"]["textDocument"]["uri"]
        print("opened " + uri, file=sys.stderr, flush=True)
        if fault == "crash":
            sys.exit(7)
        send(method="textDocument/publishDiagnostics", params={"uri": uri, "diagnostics": []})
        if fault != "lazy":
            send(method="textDocument/publishDiagnostics",
                 params={"uri": uri, "diagnostics": [{"message": "use of undeclared identifier\nmore"}]})
    elif method == "textDocument/documentSymbol":
        # 有的服务器来了请求才编译、才推诊断
        send(method="textDocument/publishDiagnostics", params={"uri": message["params"]["textDocument"]["uri"],
                                                               "diagnostics": [{"message": "use of undeclared identifier"}]})
        send(id=message["id"], result=[])
    elif method == "textDocument/completion":
        position = message["params"]["position"]
        label = "width" if position == {"line": 1, "character": 6} and fault != "completion" else "other"
        send(id=message["id"], result={"isIncomplete": False, "items": [{"label": label}]})
    elif method == "shutdown":
        send(id=message["id"], result=None)
    elif method == "exit":
        sys.exit(5 if fault == "exit" else 0)
