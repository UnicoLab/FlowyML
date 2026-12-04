"""Preview declared FlowyML assets and local imports without loading a workspace module."""

import ast
import json
import sys
import tokenize
from collections import defaultdict
from difflib import get_close_matches
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

# Isolated Python omits the script directory. Only load the bundled indexer.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from outline import dotted, literal, outline  # noqa: E402 - import from the packaged extension


def declared_members(body, symbol, constructors, light=False):
    """Follow straight-line construction, including chained calls and literal step lists."""
    plans, sequences = {}, {}

    def refs(expr):
        if isinstance(expr, ast.Starred):
            return refs(expr.value)
        if isinstance(expr, (ast.List, ast.Tuple)):
            return [r for part in expr.elts for r in refs(part)]
        return sequences.get(dotted(expr), [dotted(expr) or None])

    def plan(expr):
        if isinstance(expr, ast.Name):
            return plans.get(expr.id)
        if not isinstance(expr, ast.Call):
            return None
        name = dotted(expr.func)
        if name in constructors:
            if light:
                items = (
                    expr.args[1]
                    if len(expr.args) > 1
                    else next((kw.value for kw in expr.keywords if kw.arg == "steps"), None)
                )
                return refs(items) if items is not None else [None]
            auto = any(kw.arg == "auto_discover" and literal(kw.value, True) for kw in expr.keywords)
            return [None] if auto else []
        if name.rpartition(".")[0] in constructors and name.endswith(".from_steps"):
            return [r for item in expr.args for r in refs(item)]
        if isinstance(expr.func, ast.Attribute):
            before = plan(expr.func.value)
            if before is not None:
                if expr.func.attr in {"add_step", "add_steps"}:
                    args = expr.args or [kw.value for kw in expr.keywords if kw.arg in {"step", "steps"}]
                    return before + [r for item in args for r in refs(item)]
                return [*before, None]
        return None

    def scan(statements, returning=False):
        for stmt in statements:
            if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
                for var in stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]:
                    if not isinstance(var, ast.Name):
                        continue
                    if isinstance(stmt.value, (ast.List, ast.Tuple)):
                        sequences[var.id] = refs(stmt.value)
                    result = plan(stmt.value)
                    if result is not None:
                        plans[var.id] = result
            elif isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
                call = stmt.value
                if isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Name):
                    var = call.func.value.id
                    if var in plans and call.func.attr.startswith("add_"):
                        plans[var] = plan(call)
            elif returning and isinstance(stmt, ast.Return):
                return plan(stmt.value)
            elif isinstance(stmt, (ast.For, ast.While, ast.If, ast.Try, ast.With)):
                # Conditional/loop membership is only known at runtime.
                for part in ast.walk(stmt):
                    if isinstance(part, ast.Attribute) and part.attr.startswith("add_") and dotted(part.value) in plans:
                        plans[dotted(part.value)].append(None)
        return None

    scan(body)
    func = next((stmt for stmt in body if isinstance(stmt, ast.FunctionDef) and stmt.name == symbol), None)
    if func:
        return scan(func.body, returning=True)
    return plans.get(symbol)


class Sources:
    def __init__(self, request):
        # Keep the editor's spelling for navigation and diagnostics in symlinked workspaces.
        self.root = Path(request["root"]).absolute()
        self.real_root = self.root.resolve()
        self.buffers = {Path(p).resolve(): text for p, text in request.get("buffers", {}).items()}
        self.modules = {}
        self.ports = {}
        self.files = set()

    def read(self, path):
        self.files.add(path)
        if path not in self.modules:
            canonical = path.resolve()
            if canonical in self.buffers:
                source = self.buffers[canonical]
            else:
                with tokenize.open(path) as stream:
                    source = stream.read()
            tree = ast.parse(source.lstrip("\ufeff"), filename=str(path))
            # Expose the syntax tree before tracing imports so mutually importing files terminate.
            self.modules[path] = (tree, {})
            exports = self.ports[path] = {}
            row = outline(source, resolve_port=lambda ref: self.resolve(path, ref, port=True), exported_ports=exports)
            self.modules[path] = (tree, row or {})
        return self.modules[path]

    def module_path(self, source, module, level):
        if level:
            base = source.parent
            for _ in range(level - 1):
                base = base.parent
            roots = [base]
        else:
            roots = [self.root, self.root / "src", source.parent]
        for base in roots:
            stem = base.joinpath(*module.split(".")) if module else base
            for path in [stem.with_suffix(".py"), stem / "__init__.py"]:
                canonical = path.resolve()
                if canonical.is_relative_to(self.real_root):
                    self.files.add(path)
                    if canonical in self.buffers or path.is_file():
                        return path
        return None

    def resolve(self, file, ref, seen=frozenset(), *, port=False):
        if not ref or (file, ref) in seen:
            return None
        tree, item = self.read(file)
        if port:
            if ref in self.ports[file]:
                return self.ports[file][ref]
        else:
            for step in item.get("steps", []):
                if step["symbol"] == ref and not step.get("scope"):
                    return {**step, "file": str(file)}
        seen = seen | {(file, ref)}
        for stmt in tree.body:
            if not isinstance(stmt, (ast.ImportFrom, ast.Import)):
                continue
            for alias in stmt.names:
                bound = alias.asname or alias.name
                if ref != bound and not ref.startswith(bound + "."):
                    continue
                suffix = ref[len(bound) :].lstrip(".")
                if isinstance(stmt, ast.ImportFrom):
                    module, level = stmt.module or "", stmt.level
                    target = ".".join(filter(None, (alias.name, suffix)))
                else:
                    module, level, target = alias.name, 0, suffix
                path = self.module_path(file, module, level)
                if path and target:
                    step = self.resolve(path, target, seen, port=port)
                    if step:
                        return step
                if isinstance(stmt, ast.ImportFrom) and suffix:
                    path = self.module_path(file, ".".join(filter(None, (module, alias.name))), level)
                    if path:
                        return self.resolve(path, suffix, seen, port=port)
        return None

    def discovered(self, file, entry):
        """Read visible declarations and registrations from local source without importing it."""
        tree, row = self.read(file)
        scope = entry.get("scope", "")
        cutoff = entry["discoveryLine"]
        light = bool(entry.get("light"))
        visible, registered = {}, {}
        partial = False

        def collect(step, path, direct):
            if step.get("light") != light or step.get("register") is False:
                return
            key = (str(path), step["line"])
            record = {**step, "file": str(path)}
            if direct:
                visible[key] = record
            if step.get("registered"):
                registered[key] = record

        visited = set()

        def scan_imports(statements, source, direct):
            nonlocal partial
            for stmt in statements:
                if not isinstance(stmt, (ast.ImportFrom, ast.Import)):
                    continue
                for alias in stmt.names:
                    module = stmt.module or "" if isinstance(stmt, ast.ImportFrom) else alias.name
                    if module.split(".")[0] in {"flowyml", "flowyml_light"}:
                        continue
                    level = stmt.level if isinstance(stmt, ast.ImportFrom) else 0
                    path = self.module_path(source, module, level)
                    if isinstance(stmt, ast.ImportFrom):
                        if alias.name == "*":
                            partial = True
                        elif path and direct:
                            item = self.resolve(path, alias.name)
                            if item is not None:
                                collect(item, item["file"], True)
                        if not module:
                            path = self.module_path(source, alias.name, level) or path
                    if path is None or path == file or path in visited:
                        continue
                    visited.add(path)
                    imported, data = self.read(path)
                    for item in data.get("steps", []):
                        if not item.get("scope"):
                            collect(item, path, False)
                    scan_imports(imported.body, path, False)

        for item in row.get("steps", []):
            owner = item.get("scope", "")
            if (not owner and (scope or item["line"] < cutoff)) or (owner == scope and item["line"] < cutoff):
                collect(item, file, True)
        scan_imports([stmt for stmt in tree.body if scope or stmt.lineno - 1 < cutoff], file, True)
        if scope:
            func = next((stmt for stmt in tree.body if isinstance(stmt, ast.FunctionDef) and stmt.name == scope), None)
            if func:
                scan_imports([stmt for stmt in func.body if stmt.lineno - 1 < cutoff], file, True)
        selected = {k: v for k, v in registered.items() if v.get("pipelineTag") in (None, entry["name"])}
        if light and not any(v.get("pipelineTag") == entry["name"] for v in selected.values()):
            selected.update((k, v) for k, v in visible.items() if v.get("pipelineTag") in (None, entry["name"]))
        if not light and not selected:
            selected = registered
        return list(selected.values()), partial or not selected


def build_graph(title, steps, partial, source, entry=None):
    nodes, issues = [], []
    labels, producers = defaultdict(list), defaultdict(list)

    def issue(severity, message, node=None):
        target = node or {"file": str(source), "line": entry["line"] if entry else 0}
        issues.append(
            {
                "severity": severity,
                "message": message,
                "file": target["file"],
                "line": target["line"],
                "node": target.get("name"),
            },
        )

    seen = defaultdict(int)
    for step in steps:
        if step is None:
            continue
        key = f"{step['file']}#{step['symbol']}"
        seen[key] += 1
        node = {
            **step,
            "label": step["name"],
            "name": key if seen[key] == 1 else f"{key}:{seen[key]}",
            "dependencies": [],
        }
        nodes.append(node)
        labels[node["label"]].append(node)
        for asset in set(node["outputs"]):
            producers[asset].append(node)
    external_inputs = set(entry.get("inputs", [])) if entry else set()
    unknown_assets = any(n["dynamic"] for n in nodes) or bool(entry and entry.get("dynamicInputs"))
    for name, group in labels.items():
        if len(group) > 1:
            for n in group:
                issue("warning", f"Several steps are named '{name}' in this view.", n)
    for asset, group in producers.items():
        if len(group) > 1:
            for n in group:
                issue("warning", f"More than one step declares output '{asset}'.", n)
    context_keys = set(entry.get("contextKeys", [])) if entry else set()
    for node in nodes:
        if node.get("light") and entry:
            if node.get("inferredInputs"):
                node["inputs"] = [
                    name
                    for name in node["inputs"]
                    if name not in context_keys or name in producers or name in external_inputs
                ]
            node["contextParams"] = [
                name
                for name in node.get("parameters", [])
                if name in context_keys and name not in node["inputs"] and name not in node.get("boundParameters", [])
            ]
        if node["dynamic"]:
            issue("information", "Some asset names are computed at runtime.", node)
        for asset in dict.fromkeys(node["inputs"]):
            group = producers.get(asset, [])
            if len(group) == 1 and group[0]["name"] not in node["dependencies"]:
                node["dependencies"].append(group[0]["name"])
            elif (
                not group
                and not unknown_assets
                and asset not in external_inputs
                and not (entry and entry.get("dynamicContext") and node.get("inferredInputs"))
            ):
                region = "this file" if not entry else "the visible steps" if partial else "this pipeline"
                matches = get_close_matches(
                    asset,
                    [name for name, owners in producers.items() if len(owners) == 1 and owners[0] is not node],
                    n=1,
                    cutoff=0.76,
                )
                hint = f" Did you mean '{matches[0]}'?" if matches else ""
                issue(
                    "information" if not entry or partial else "error",
                    f"Input '{asset}' has no declared producer in {region}.{hint}",
                    node,
                )
    try:
        TopologicalSorter({n["name"]: n["dependencies"] for n in nodes}).prepare()
    except CycleError as exc:
        by_key = {n["name"]: n for n in nodes}
        path = [by_key[key] for key in exc.args[1]]
        issue("error", "Dependency cycle: " + " → ".join(n["label"] for n in path), path[0])
    if partial:
        issue("information", "Some pipeline members are resolved at runtime. Build the SDK graph to inspect them.")
    return {
        "name": title,
        "unit": "step",
        "preview": True,
        "symbol": entry["symbol"] if entry else None,
        "pipelineInputs": sorted(external_inputs),
        "portDetails": entry.get("portDetails", {}) if entry else {},
        "nodes": nodes,
        "issues": issues,
        "errors": [],
    }


def preview(request):
    file = Path(request["file"]).absolute()
    sources = Sources(request)
    try:
        tree, row = sources.read(file)
    except SyntaxError as exc:
        return {"error": exc.msg, "line": max(0, (exc.lineno or 1) - 1), "file": str(file)}
    constructors = set()
    for stmt in tree.body:
        if isinstance(stmt, ast.ImportFrom) and (stmt.module or "").split(".")[0] in {"flowyml", "flowyml_light"}:
            constructors.update(a.asname or a.name for a in stmt.names if a.name in {"Pipeline", "VersionedPipeline"})
            if stmt.module == "flowyml":
                constructors.update((a.asname or "light") + ".Pipeline" for a in stmt.names if a.name == "light")
        if isinstance(stmt, ast.Import):
            constructors.update((a.asname or "flowyml") + ".light.Pipeline" for a in stmt.names if a.name == "flowyml")
            constructors.update(
                (a.asname or a.name) + "." + cls
                for a in stmt.names
                if a.name.startswith("flowyml")
                for cls in ("Pipeline", "VersionedPipeline")
            )
    graphs = []
    for entry in row.get("pipelines", []):
        members = declared_members(tree.body, entry["symbol"], constructors, light=entry.get("light", False))
        try:
            if entry.get("autoDiscover"):
                steps, partial = sources.discovered(file, entry)
            else:
                local_steps = {
                    item["symbol"]: {**item, "file": str(file)}
                    for item in row.get("steps", [])
                    if item.get("scope") and item["scope"] == entry.get("scope")
                }
                steps = [local_steps.get(ref) or sources.resolve(file, ref) for ref in members or []]
                partial = members is None or None in steps
        except SyntaxError as exc:
            return {
                "error": exc.msg,
                "line": max(0, (exc.lineno or 1) - 1),
                "file": exc.filename,
                "files": sorted(map(str, sources.files)),
            }
        graphs.append(build_graph(entry["name"], steps, partial, file, entry))
    local = [{**s, "file": str(file)} for s in row.get("steps", [])]
    included = {(n["file"], n["symbol"]) for g in graphs for n in g["nodes"]}
    if local and (not graphs or any((str(file), s["symbol"]) not in included for s in local)):
        graphs.append(build_graph(file.name, local, False, file))
    return {"graphs": graphs, "files": sorted(map(str, sources.files))}


if __name__ == "__main__":
    json.dump(preview(json.load(sys.stdin)), sys.stdout)
