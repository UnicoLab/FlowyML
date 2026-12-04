"""Optional, atomic disk cache for losslessly JSON-serializable artifacts."""

import hashlib
import inspect
import json
import logging
import marshal
import math
import sys
import tempfile
from pathlib import Path

logger = logging.getLogger("flowyml_light")


def _json_value(value):
    # Keep tuples, subclasses, non-string dictionary keys and arbitrary objects in memory.
    kind = type(value)
    if value is None or kind in (bool, int, str):
        return True
    if kind is float:
        return math.isfinite(value)
    if kind is list:
        return all(_json_value(item) for item in value)
    if kind is dict:
        return all(type(key) is str and _json_value(item) for key, item in value.items())  # noqa: E721 - exact JSON types
    return False


def cache_key(pipeline, step, values, context=None):
    func = step.func
    if not inspect.isfunction(func):
        return None
    try:
        if callable(step.cache):
            fingerprint = step.cache(dict(step.arguments(values, context).arguments), context or {})
            if not isinstance(fingerprint, str):
                raise TypeError("A custom cache key function must return a string")
        else:
            encoded = {p.name: p.encode(values[p.name]) if p.encode else values[p.name] for p in step.inputs}
            arguments = step.arguments(encoded, context)
            fingerprint = [list(arguments.args), arguments.kwargs]
            if context:
                # A nested helper may read any key through current_context().
                fingerprint.append(context)
        schemas = []
        for port in (*step.inputs, *step.outputs):
            codecs = []
            for codec in (port.encode, port.decode):
                if codec is not None:
                    if not inspect.isfunction(codec):
                        return None
                    codecs.append(hashlib.sha256(marshal.dumps(codec.__code__)).hexdigest())
            schemas.append([port.name, port.kind, codecs])
        data = [
            1,
            sys.implementation.cache_tag,
            pipeline,
            step.name,
            func.__module__,
            func.__qualname__,
            hashlib.sha256(marshal.dumps(func.__code__)).hexdigest(),
            schemas,
            fingerprint,
            list(func.__defaults__ or ()),
            func.__kwdefaults__,
            [cell.cell_contents for cell in (func.__closure__ or ())],
        ]
        if _json_value(data):
            encoded = json.dumps(data, separators=(",", ":"), allow_nan=False).encode("ascii")
            return hashlib.sha256(encoded).hexdigest()
    except (RecursionError, ValueError):
        pass
    return None


def load(directory, key, outputs):
    try:
        with (Path(directory) / (key + ".json")).open(encoding="utf-8") as handle:
            record = json.load(handle)
        if record["key"] == key and isinstance(record["outputs"], dict):
            values = record["outputs"]
            if values.keys() == {port.name for port in outputs} and _json_value(values):
                for port in outputs:
                    if port.decode:
                        values[port.name] = port.decode(values[port.name])
                    port.check(values[port.name], "Cached output")
                return values
    except Exception as exc:
        logger.debug("Cache entry unavailable: %s", exc)
    return None


def save(directory, key, values, outputs):
    temporary = None
    try:
        values = {p.name: p.encode(values[p.name]) if p.encode else values[p.name] for p in outputs}
        if not _json_value(values):
            return
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=directory,
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            json.dump(
                {"key": key, "outputs": values},
                handle,
                separators=(",", ":"),
                allow_nan=False,
            )
        Path(temporary).replace(directory / (key + ".json"))
    except Exception as exc:
        logger.debug("Cache write skipped: %s", exc)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink(missing_ok=True)
