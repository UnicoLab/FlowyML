"""Index FlowyML declarations without importing user modules. Uses only Python's standard library."""

import ast
import json
import re
import sys
import tokenize
from pathlib import Path


def dotted(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return dotted(node.value) + "." + node.attr
    return ""


def literal(node, default=None):
    if node is None:
        return default
    try:
        return ast.literal_eval(node)
    except (TypeError, ValueError, SyntaxError):
        return default


def assets(value):
    return [item for item in value if isinstance(item, str)] if isinstance(value, (list, tuple)) else []


def outline(source, *, resolve_port=None, exported_ports=None):
    source = source.lstrip("\ufeff")
    has_header = any(line.startswith("# /// flowyml-notebook") for line in source.split("\n", 3)[:3])
    has_marker = re.search(r'^# %%(?:[ \t]+(?:\[(?:code|markdown|sql)\]|id=|")|[ \t]*\r?$)', source, re.MULTILINE)
    if has_header or (has_marker and "flowyml" not in source):
        return {"notebook": True, "steps": [], "pipelines": []}
    if "flowyml" not in source:
        return None
    try:
        tree = ast.parse(source)
    except SyntaxError as error:
        return {"error": error.msg, "line": max(0, (error.lineno or 1) - 1), "steps": [], "pipelines": []}
    aliases = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "flowyml":
            for item in node.names:
                aliases[item.asname or item.name] = node.module + "." + item.name
        if isinstance(node, ast.Import):
            for item in node.names:
                if item.name.split(".")[0] == "flowyml":
                    aliases[item.asname or item.name.split(".")[0]] = item.name if item.asname else "flowyml"

    def api(node):
        parts = dotted(node).split(".")
        return ".".join([aliases.get(parts[0], ""), *parts[1:]]) if parts[0] in aliases else ""

    def ports(expr, known):
        """Read a Light port declaration using only literals and earlier local declarations."""
        if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
            return [expr.value], False, {}
        if isinstance(expr, (ast.Name, ast.Attribute)):
            ref = dotted(expr)
            port = known.get(ref)
            if port is None and resolve_port and ref:
                port = resolve_port(ref)
            return port if port is not None else ([], True, {})
        if isinstance(expr, ast.Call) and api(expr.func) in {
            "flowyml.light.Artifact",
            "flowyml.light.Dataset",
            "flowyml.light.Model",
            "flowyml.light.Metrics",
        }:
            keywords = {kw.arg: kw.value for kw in expr.keywords}
            name = literal(expr.args[0] if expr.args else keywords.get("name"))
            if not isinstance(name, str):
                return [], True, {}
            annotation = expr.args[1] if len(expr.args) > 1 else keywords.get("python_type")
            description = literal(expr.args[2] if len(expr.args) > 2 else keywords.get("description"), "")
            return (
                [name],
                False,
                {
                    name: {
                        "type": api(expr.func).split(".")[-1],
                        "pythonType": ast.unparse(annotation) if annotation is not None else "",
                        "description": description if isinstance(description, str) else "",
                    },
                },
            )
        if isinstance(expr, (ast.List, ast.Tuple, ast.Dict)):
            elements = expr.values if isinstance(expr, ast.Dict) else expr.elts  # noqa: PD011 - AST fields
            names, dynamic, details = [], False, {}
            for element in elements:
                values, unknown, declared = ports(element, known)
                details.update(declared)
                names.extend(values)
                dynamic |= unknown
            return names, dynamic, details
        return [], True, {}

    def declaration(call, known):
        if not isinstance(call, ast.Call):
            return None
        name = api(call.func)
        if name.split(".")[-1] in ("Pipeline", "VersionedPipeline") or name.endswith(
            (".Pipeline.from_steps", ".VersionedPipeline.from_steps"),
        ):
            key = next((kw.value for kw in call.keywords if kw.arg == "name"), None)
            if not name.endswith(".from_steps") and call.args:
                key = key or call.args[0]
            info = {"name": literal(key, "")}
            if name.startswith("flowyml.light."):
                expr = next((kw.value for kw in call.keywords if kw.arg == "inputs"), None)
                info["inputs"], info["dynamicInputs"], info["portDetails"] = (
                    ports(expr, known) if expr else ([], False, {})
                )
                info["light"] = True
            return info
        if isinstance(call.func, ast.Attribute) and call.func.attr in (
            "add_step",
            "add_steps",
            "add_control_flow",
            "add_sub_pipeline",
        ):
            return declaration(call.func.value, known)
        return None

    steps, pipelines = [], []

    def visit(statements, scope="", known=None):
        variables = {}
        known = dict(known or {})
        for node in statements:
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                info = declaration(node.value, known)
                port = ports(node.value, known)
                for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                    if not isinstance(target, ast.Name):
                        continue
                    known[target.id] = port
                    if info is not None:
                        variables[target.id] = info
                        if not scope:
                            pipelines.append(
                                {
                                    **info,
                                    "symbol": target.id,
                                    "name": info["name"] or target.id,
                                    "line": node.lineno - 1,
                                },
                            )
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for dec in node.decorator_list:
                    func = dec.func if isinstance(dec, ast.Call) else dec
                    if not api(func).endswith(".step"):
                        continue
                    args = {kw.arg: literal(kw.value) for kw in dec.keywords} if isinstance(dec, ast.Call) else {}

                    name = args.get("name") if isinstance(args.get("name"), str) and args["name"] else node.name
                    inputs, outputs = assets(args.get("inputs")), assets(args.get("outputs"))
                    light = api(func) == "flowyml.light.step"
                    dynamic = any(key in args and args[key] is None for key in ("inputs", "outputs"))
                    in_details, out_details = {}, {}
                    if light:
                        values = (
                            {
                                kw.arg: kw.value
                                for kw in dec.keywords
                                if not (isinstance(kw.value, ast.Constant) and kw.value.value is None)
                            }
                            if isinstance(dec, ast.Call)
                            else {}
                        )
                        positional = node.args.posonlyargs + node.args.args
                        required = positional[: len(positional) - len(node.args.defaults)]
                        required += [
                            p
                            for p, default in zip(node.args.kwonlyargs, node.args.kw_defaults, strict=False)
                            if default is None
                        ]
                        inputs, unknown_in = ([p.arg for p in required], False)
                        outputs, unknown_out = [name], False
                        if "inputs" in values:
                            inputs, unknown_in, in_details = ports(values["inputs"], known)
                        if "outputs" in values:
                            outputs, unknown_out, out_details = ports(values["outputs"], known)
                        dynamic = unknown_in or unknown_out or None in values

                    steps.append(
                        {
                            "name": name,
                            "symbol": node.name,
                            "line": node.lineno - 1,
                            "start": min(d.lineno for d in node.decorator_list) - 1,
                            "end": node.end_lineno - 1,
                            "inputs": inputs,
                            "outputs": outputs,
                            "portDetails": {**in_details, **out_details},
                            "group": args.get("execution_group"),
                            "cache": args.get("cache", False if light else "code_hash"),
                            "resources": args.get("resources"),
                            "dynamic": dynamic,
                        },
                    )
                    break
                if scope or isinstance(node, ast.AsyncFunctionDef):
                    continue
                required = len(node.args.posonlyargs) + len(node.args.args) - len(node.args.defaults)
                if required or None in node.args.kw_defaults:
                    continue
                local_vars, local_ports = visit(node.body, node.name, known)
                for child in node.body:
                    if not isinstance(child, ast.Return):
                        continue
                    info = declaration(child.value, local_ports)
                    if isinstance(child.value, ast.Name):
                        info = local_vars.get(child.value.id, variables.get(child.value.id))
                    if info is not None or (node.name == "create_pipeline" and aliases):
                        info = info or {}
                        pipelines.append(
                            {
                                **info,
                                "symbol": node.name,
                                "name": info.get("name") or node.name,
                                "line": node.lineno - 1,
                            },
                        )
                        break
        return variables, known

    _, module_ports = visit(tree.body)
    if exported_ports is not None:
        exported_ports.update({symbol: port for symbol, port in module_ports.items() if port[0] and not port[1]})
    if has_marker and not pipelines and not steps:
        return {"notebook": True, "steps": [], "pipelines": []}
    if steps or pipelines:
        return {"steps": steps, "pipelines": pipelines}
    return None


def main():
    result = []
    for item in json.load(sys.stdin):
        try:
            if "text" in item:
                source = item["text"]
            else:
                with tokenize.open(Path(item["file"])) as stream:
                    source = stream.read()
            data = outline(source)
            if data:
                result.append({**data, "file": item["file"]})
        except (OSError, UnicodeError, RecursionError, SyntaxError):
            continue
    json.dump(result, sys.stdout)


if __name__ == "__main__":
    main()
