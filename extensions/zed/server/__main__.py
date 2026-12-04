"""FlowyML Studio language server and explicit pipeline-inspection entry point."""

import json
import re
import subprocess
import sys
import threading
from pathlib import Path

from view import GraphView
from workspace import Workspace, local_path, span


def read_message(stream):
    headers = {}
    while True:
        line = stream.readline()
        if not line:
            return None
        if not line.strip():
            break
        name, value = line.split(b":", 1)
        headers[name.strip().lower()] = value.strip()
    size = int(headers[b"content-length"])
    return json.loads(stream.read(size))


class Studio:
    def __init__(self):
        self.workspace = Workspace([])
        self.view = None
        self.auto_open = True
        self.opened = False
        self.scope = 0
        self.built = None
        self.build_error = ""
        self.published = set()
        self.pending = 0
        self.write_lock = threading.Lock()
        self.lock = threading.RLock()
        self.stopping = False

    def send(self, **payload):
        data = json.dumps({"jsonrpc": "2.0", **payload}, ensure_ascii=False).encode()
        with self.write_lock:
            sys.stdout.buffer.write(f"Content-Length: {len(data)}\r\n\r\n".encode() + data)
            sys.stdout.buffer.flush()

    def request(self, method, params):
        self.pending += 1
        self.send(id="flowyml-" + str(self.pending), method=method, params=params)

    def publish(self):
        current = self.workspace.diagnostics()
        for uri in self.published | current.keys():
            self.send(
                method="textDocument/publishDiagnostics",
                params={"uri": uri, "diagnostics": current.get(uri, [])},
            )
        self.published = set(current)

    def show(self):
        if self.view is None:
            self.view = GraphView(self, sys.argv[0])
        self.request("window/showDocument", {"uri": self.view.url, "external": True, "takeFocus": False})
        self.opened = True

    def graph(self):
        source = self.workspace.active
        result = self.workspace.results.get(source, {})
        graphs = result.get("graphs", [])
        if not graphs:
            return None
        if self.scope >= len(graphs):
            self.scope = 0
        return {**graphs[self.scope], "scope": self.scope, "scopes": [g["name"] for g in graphs]}

    def snapshot(self):
        with self.lock:
            graph = self.built or self.graph()
            error = self.workspace.results.get(self.workspace.active, {}).get("error") or self.build_error
            return {"graph": graph, "error": error, "revision": self.workspace.revision, "name": "FlowyML Studio"}

    def graph_action(self, data):
        with self.lock:
            if data.get("action") == "stepSource":
                step = data.get("step")
                for result in self.workspace.results.values():
                    for graph in result.get("graphs", []):
                        for node in graph["nodes"]:
                            if step and step in (node.get("symbol"), node.get("label")):
                                self.request(
                                    "window/showDocument",
                                    {
                                        "uri": Path(node["file"]).as_uri(),
                                        "takeFocus": True,
                                        "selection": span(node["line"]),
                                    },
                                )
                                return
                raise ValueError("No matching source in the open workspace")
            if data.get("revision") != self.workspace.revision:
                return
            action = data.get("action")
            graph = self.built or self.graph()
            if graph is None:
                return
            if action == "scope":
                index = data.get("index")
                if isinstance(index, int) and 0 <= index < len(self.graph()["scopes"]):
                    self.scope = index
                    self.built = None
            elif action in {"source", "issue"}:
                rows = graph.get("nodes" if action == "source" else "issues", [])
                index = data.get("index")
                if isinstance(index, int) and 0 <= index < len(rows):
                    node = rows[index]
                    if node.get("file"):
                        self.request(
                            "window/showDocument",
                            {"uri": Path(node["file"]).as_uri(), "takeFocus": True, "selection": span(node["line"])},
                        )
            elif action == "build" and graph.get("symbol"):
                entry = self.workspace.active
                root = self.workspace.root_for(entry)
                for file, text in self.workspace.buffers.items():
                    if file.is_relative_to(root) and (
                        not file.is_file() or file.read_text(encoding="utf-8-sig") != text
                    ):
                        self.build_error = "Save your modified Python files before building the SDK graph."
                        self.workspace.revision += 1
                        return
                try:
                    output = subprocess.run(
                        [sys.executable, "-I", sys.argv[0], "graph", str(entry), graph["symbol"]],
                        cwd=root,
                        capture_output=True,
                        timeout=30,
                        check=True,
                    )
                    self.built = json.loads(output.stdout)
                    self.build_error = ""
                except subprocess.CalledProcessError as exc:
                    self.build_error = exc.stderr.decode(errors="replace")[-1200:]
                except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
                    self.build_error = str(exc)
            elif action == "refresh":
                self.built = None
                self.build_error = ""
                self.workspace.update()
                self.publish()
            self.workspace.revision += 1

    def change(self, file, text=None, *, close=False):
        before = self.workspace.active
        self.workspace.update(file, text, close=close)
        if before != self.workspace.active:
            self.scope = 0
        self.built = None
        self.build_error = ""
        self.publish()
        if self.auto_open and not self.opened and self.graph():
            self.show()

    def handler(self, method, params):
        doc = params.get("textDocument", {})
        file = local_path(doc["uri"]) if doc.get("uri") else None
        if method == "initialize":
            folders = params.get("workspaceFolders") or [{"uri": params.get("rootUri") or ""}]
            self.workspace = Workspace([p for f in folders if (p := local_path(f["uri"]))])
            options = params.get("initializationOptions") or {}
            self.auto_open = options.get("autoShowGraph", True) is not False
            return {
                "capabilities": {
                    "textDocumentSync": {"openClose": True, "change": 1, "save": True},
                    "hoverProvider": True,
                    "definitionProvider": True,
                    "documentSymbolProvider": True,
                    "codeActionProvider": True,
                    "executeCommandProvider": {"commands": ["flowyml.showGraph"]},
                },
                "serverInfo": {"name": "FlowyML Studio"},
            }
        if method == "shutdown":
            self.stopping = True
            return None
        if method == "workspace/didChangeWatchedFiles":
            self.change(None)
        if method == "workspace/executeCommand" and params.get("command") == "flowyml.showGraph":
            args = params.get("arguments") or []
            target = local_path(args[0]) if args else None
            if target in self.workspace.results:
                self.workspace.active = target
                self.workspace.revision += 1
                self.built = None
                self.scope = 0
                self.show()
        if file is None:
            return None
        if method == "textDocument/didOpen":
            self.change(file, doc["text"])
        elif method == "textDocument/didChange" and params.get("contentChanges"):
            self.change(file, params["contentChanges"][-1]["text"])
        elif method == "textDocument/didSave":
            self.change(file, params.get("text"))
        elif method == "textDocument/didClose":
            self.change(file, close=True)
        elif method == "textDocument/documentSymbol":
            return [
                {
                    "name": n["label"],
                    "detail": "FlowyML " + ("cell" if "cell" in n else "step"),
                    "kind": 12,
                    "range": span(n.get("start", n["line"]), n.get("end", n["line"])),
                    "selectionRange": span(n["line"]),
                }
                for n in self.workspace.nodes(file)
            ]
        elif method == "textDocument/hover":
            node = self.workspace.node_at(file, params["position"]["line"])
            if node:
                lines = [f"**FlowyML · {node['label']}**"]
                for label, key in (("Inputs", "inputs"), ("Outputs", "outputs")):
                    if node.get(key):
                        lines.append(label + "  " + ", ".join(f"`{value}`" for value in node[key]))
                for key in ("cache", "retry", "resources"):
                    if node.get(key) is not None:
                        lines.append(key.capitalize() + "  " + str(node[key]))
                return {"contents": {"kind": "markdown", "value": "\n\n".join(lines)}}
        elif method == "textDocument/definition":
            position = params["position"]
            node = self.workspace.node_at(file, position["line"])
            if node:
                source = self.workspace.buffers[file].splitlines()[position["line"]]
                column = len(
                    source.encode("utf-16-le")[: position["character"] * 2].decode("utf-16-le", errors="ignore"),
                )
                assets = [m.group() for m in re.finditer(r"[\w./-]+", source) if m.start() <= column < m.end()]
                for result in self.workspace.results.values():
                    for graph in result.get("graphs", []):
                        if not any(n["name"] == node["name"] for n in graph["nodes"]):
                            continue
                        matches = [
                            n
                            for n in graph["nodes"]
                            if n["name"] in node["dependencies"] and set(assets).intersection(n["outputs"])
                        ]
                        if matches:
                            return [{"uri": Path(n["file"]).as_uri(), "range": span(n["line"])} for n in matches]
        elif method == "textDocument/codeAction":
            if file in self.workspace.results:
                return [
                    {"title": "FlowyML: Open live graph", "command": "flowyml.showGraph", "arguments": [doc["uri"]]},
                ]
            return []
        return None


def main():
    studio = Studio()
    try:
        while (message := read_message(sys.stdin.buffer)) is not None:
            method = message.get("method")
            if method == "exit":
                return 0 if studio.stopping else 1
            if method is None:
                continue
            try:
                with studio.lock:
                    result = studio.handler(method, message.get("params") or {})
                if "id" in message:
                    studio.send(id=message["id"], result=result)
            except Exception as exc:
                if "id" in message:
                    studio.send(id=message["id"], error={"code": -32603, "message": str(exc)})
                else:
                    studio.send(method="window/logMessage", params={"type": 1, "message": str(exc)})
    finally:
        if studio.view:
            studio.view.close()
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1:
        from pipeline import main as pipeline_command

        pipeline_command()
    else:
        sys.exit(main())
