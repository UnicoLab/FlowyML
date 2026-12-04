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
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] in {"flowyml", "flowyml_light"}:
            for item in node.names:
                aliases[item.asname or item.name] = node.module + "." + item.name
        if isinstance(node, ast.Import):
            for item in node.names:
                if item.name.split(".")[0] in {"flowyml", "flowyml_light"}:
                    aliases[item.asname or item.name.split(".")[0]] = (
                        item.name if item.asname else item.name.split(".")[0]
                    )

    def api(node):
        parts = dotted(node).split(".")
        name = ".".join([aliases[parts[0]], *parts[1:]]) if parts[0] in aliases else ""
        return "flowyml.light" + name[len("flowyml_light") :] if name.split(".")[0] == "flowyml_light" else name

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

    def context_keys(expr, contexts):
        if expr is None:
            return set(), False
        if isinstance(expr, ast.Name):
            return contexts.get(expr.id, (set(), True))
        if isinstance(expr, ast.Dict):
            names = [literal(key) for key in expr.keys]
            return {key for key in names if isinstance(key, str)}, any(not isinstance(key, str) for key in names)
        if isinstance(expr, ast.Call):
            if isinstance(expr.func, ast.Attribute) and expr.func.attr == "inherit":
                names, dynamic = context_keys(expr.func.value, contexts)
            elif (
                api(expr.func)
                in {"flowyml.light.Context", "flowyml.light.context", "flowyml.Context", "flowyml.context"}
                or dotted(expr.func) == "dict"
            ):
                names, dynamic = set(), bool(expr.args)
            else:
                return set(), True
            return names | {kw.arg for kw in expr.keywords if kw.arg}, dynamic or any(
                kw.arg is None for kw in expr.keywords
            )
        return set(), True

    def declaration(call, known, contexts):
        if not isinstance(call, ast.Call):
            return None
        name = api(call.func)
        if name.split(".")[-1] in ("Pipeline", "VersionedPipeline") or name.endswith(
            (".Pipeline.from_steps", ".VersionedPipeline.from_steps", ".light.Pipeline.discover"),
        ):
            key = next((kw.value for kw in call.keywords if kw.arg == "name"), None)
            if not name.endswith(".from_steps") and call.args:
                key = key or call.args[0]
            info = {"name": literal(key, "")}
            kwargs = {kw.arg: kw.value for kw in call.keywords}
            if name.endswith(".discover") or literal(kwargs.get("auto_discover")) is True:
                info["autoDiscover"] = True
                info["discoveryLine"] = call.lineno - 1
            if name.startswith("flowyml.light."):
                names, dynamic = context_keys(kwargs.get("context"), contexts)
                info["contextKeys"], info["dynamicContext"] = sorted(names), dynamic
                if name.endswith(".Pipeline"):
                    steps_arg = call.args[1] if len(call.args) > 1 else kwargs.get("steps")
                    implicit_steps = (
                        steps_arg is None or isinstance(steps_arg, ast.Constant) and steps_arg.value is None
                    )
                    if implicit_steps and literal(kwargs.get("auto_discover"), True) is True:
                        info.update(autoDiscover=True, discoveryLine=call.lineno - 1)
                    else:
                        info.pop("autoDiscover", None)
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
            return declaration(call.func.value, known, contexts)
        return None

    steps, pipelines = [], []

    def record_step(node, dec, scope, known, symbol, location):
        args = {kw.arg: literal(kw.value) for kw in dec.keywords} if isinstance(dec, ast.Call) else {}

        name = args.get("name") if isinstance(args.get("name"), str) and args["name"] else node.name
        inputs, outputs = assets(args.get("inputs")), assets(args.get("outputs"))
        light = api(dec.func if isinstance(dec, ast.Call) else dec) == "flowyml.light.step"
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
                p for p, default in zip(node.args.kwonlyargs, node.args.kw_defaults, strict=False) if default is None
            ]
            inputs, unknown_in = ([p.arg for p in required], False)
            outputs, unknown_out = [name], False
            if "inputs" in values:
                inputs, unknown_in, in_details = ports(values["inputs"], known)
            if "outputs" in values:
                outputs, unknown_out, out_details = ports(values["outputs"], known)
            dynamic = unknown_in or unknown_out or None in values

        mapped = values.get("inputs") if light else None
        tags = args.get("tags")
        group_tag = args.get("pipeline") or (tags.get("pipeline") if isinstance(tags, dict) else None)
        steps.append(
            {
                "name": name,
                "symbol": symbol,
                "line": location.lineno - 1,
                "start": min([location.lineno, *(d.lineno for d in getattr(location, "decorator_list", []))]) - 1,
                "end": location.end_lineno - 1,
                "inputs": inputs,
                "outputs": outputs,
                "portDetails": {**in_details, **out_details},
                "scope": scope,
                "light": light,
                "inferredInputs": light and "inputs" not in values,
                "parameters": [p.arg for p in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)],
                "pipelineTag": group_tag,
                "boundParameters": [literal(k) for k in mapped.keys] if isinstance(mapped, ast.Dict) else [],
                "register": args.get("register"),
                "registered": not light or args.get("register") is True or args.get("pipeline") is not None,
                "group": args.get("execution_group"),
                "cache": args.get("cache", False if light else "code_hash"),
                "resources": args.get("resources"),
                "dynamic": dynamic,
            },
        )

    def wrapped_function(call, functions):
        if not isinstance(call, ast.Call) or not call.args:
            return None
        dec = call.func if isinstance(call.func, ast.Call) else call
        if api(dec.func) != "flowyml.light.step":
            return None
        function = functions.get(dotted(call.args[0]))
        return (function, dec) if function is not None else None

    def visit(statements, scope="", known=None, contexts=None, functions=None):
        variables = {}
        functions = dict(functions or {})
        known = dict(known or {})
        contexts = dict(contexts or {})
        for node in statements:
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                wrapped = wrapped_function(node.value, functions)
                info = declaration(node.value, known, contexts)
                port = ports(node.value, known)
                for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                    if not isinstance(target, ast.Name):
                        continue
                    contexts[target.id] = context_keys(node.value, contexts)
                    known[target.id] = port
                    if wrapped:
                        record_step(*wrapped, scope, known, target.id, node)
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
                functions[node.name] = node
                for dec in node.decorator_list:
                    func = dec.func if isinstance(dec, ast.Call) else dec
                    if not api(func).endswith(".step"):
                        continue
                    record_step(node, dec, scope, known, node.name, node)
                    break
                if scope or isinstance(node, ast.AsyncFunctionDef):
                    continue
                required = len(node.args.posonlyargs) + len(node.args.args) - len(node.args.defaults)
                if required or None in node.args.kw_defaults:
                    continue
                local_vars, local_ports, local_contexts = visit(node.body, node.name, known, contexts, functions)
                for child in node.body:
                    if not isinstance(child, ast.Return):
                        continue
                    info = declaration(child.value, local_ports, local_contexts)
                    if isinstance(child.value, ast.Name):
                        info = local_vars.get(child.value.id, variables.get(child.value.id))
                    if info is not None or (node.name == "create_pipeline" and aliases):
                        info = info or {}
                        pipelines.append(
                            {
                                **info,
                                "symbol": node.name,
                                "scope": node.name,
                                "name": info.get("name") or node.name,
                                "line": node.lineno - 1,
                            },
                        )
                        break
        return variables, known, contexts

    _, module_ports, _ = visit(tree.body)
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
