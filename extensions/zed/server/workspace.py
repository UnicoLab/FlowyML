"""Static editor state shared by the Zed language server and live graph."""

import re
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname

from source_preview import preview

FLOW_SOURCE = re.compile(r"(?:^|;)\s*(?:from\s+flowyml(?:\s|\.)|import\s+[^#;\n]*\bflowyml\b)", re.M)
NOTEBOOK = re.compile(r"^# /// flowyml-notebook[ \t]*\r?$", re.M)


def local_path(uri):
    parsed = urlsplit(uri)
    if parsed.scheme != "file" or parsed.netloc not in ("", "localhost"):
        return None
    return Path(url2pathname(parsed.path)).absolute()


def span(line, end=None):
    return {"start": {"line": line, "character": 0}, "end": {"line": line if end is None else end, "character": 1}}


def notebook_preview(file, source):
    try:
        from cell_graph import cell_graph
        from flowyml_notebook.cells import parse_notebook
    except ImportError:
        return {"error": "Select Python with flowyml-notebook installed to inspect reactive cells.", "file": str(file)}
    notebook = parse_notebook(source)
    markers = [i for i, line in enumerate(source.splitlines()) if re.match(r"^#\s*%%(?:\s|$)", line)]
    cells = [
        {"index": i, "type": cell.cell_type.value, "name": cell.name, "text": cell.source}
        for i, cell in enumerate(notebook.cells)
    ]
    graph = cell_graph({"cells": cells, "name": notebook.metadata.name or file.name})
    for node in graph["nodes"]:
        index = node["cell"]
        line = markers[index] if index < len(markers) else 0
        node.update(file=str(file), line=line, start=line, end=line + cells[index]["text"].count("\n") + 1)
    return {"graphs": [{**graph, "preview": True}], "files": [str(file)]}


class Workspace:
    def __init__(self, roots):
        self.roots = roots
        self.buffers = {}
        self.results = {}
        self.active = None
        self.revision = 0

    def root_for(self, file):
        return max(
            (root for root in self.roots if file.is_relative_to(root)),
            key=lambda p: len(p.parts),
            default=file.parent,
        )

    def update(self, file=None, source=None, *, close=False):
        if file is not None:
            if close:
                self.buffers.pop(file, None)
                self.results.pop(file, None)
            elif source is not None:
                self.buffers[file] = source
        targets = {
            entry for entry, result in self.results.items() if file is None or str(file) in result.get("files", [])
        }
        if file in self.buffers:
            targets.add(file)
        for entry in targets:
            text = self.buffers.get(entry)
            if text is None:
                continue
            try:
                if NOTEBOOK.search(text.lstrip("\ufeff")):
                    result = notebook_preview(entry, text)
                elif FLOW_SOURCE.search(text):
                    result = preview({"root": self.root_for(entry), "file": entry, "buffers": self.buffers})
                else:
                    self.results.pop(entry, None)
                    continue
            except (OSError, ValueError, SyntaxError) as exc:
                result = {"error": str(exc), "file": str(entry)}
            self.results[entry] = result
        if file in self.results and (
            self.active is None or str(file) not in self.results.get(self.active, {}).get("files", [])
        ):
            self.active = file
        if self.active not in self.results:
            self.active = next(reversed(self.results), None)
        self.revision += 1

    def diagnostics(self):
        diagnostics = {}
        for file, result in self.results.items():
            issues = [issue for graph in result.get("graphs", ()) for issue in graph.get("issues", ())]
            if "error" in result:
                issues.append(
                    {
                        "file": result.get("file", str(file)),
                        "line": result.get("line", 0),
                        "severity": "error",
                        "message": result["error"],
                    },
                )
            for issue in issues:
                uri = Path(issue["file"]).as_uri()
                diag = {
                    "range": span(issue["line"]),
                    "severity": {"error": 1, "warning": 2, "information": 3}[issue["severity"]],
                    "source": "FlowyML graph",
                    "message": issue["message"],
                }
                if diag not in diagnostics.setdefault(uri, []):
                    diagnostics[uri].append(diag)
        return diagnostics

    def nodes(self, file):
        found = {}
        for result in self.results.values():
            for graph in result.get("graphs", []):
                for node in graph["nodes"]:
                    if node.get("file") == str(file):
                        found.setdefault(node["name"], node)
        return list(found.values())

    def node_at(self, file, line):
        return next((n for n in self.nodes(file) if n.get("start", n["line"]) <= line <= n.get("end", n["line"])), None)
