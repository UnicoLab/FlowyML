"""Stamp Basic, Light and their shared runtime with the release version."""

import re
import sys
from pathlib import Path

import tomlkit
from packaging.requirements import Requirement
from packaging.version import Version


def sync(version=None):
    basic, light, runtime = (
        Path(path) for path in ("pyproject.toml", "light/pyproject.toml", "runtime/pyproject.toml")
    )
    packages = {path: tomlkit.loads(path.read_text()) for path in (basic, light, runtime)}
    sdk = packages[basic]["tool"]["poetry"]
    version = str(Version(version or sdk["version"]))
    sdk["version"] = version
    sdk["dependencies"]["flowyml-runtime"] = version
    sdk["dependencies"]["flowyml-light"]["version"] = version
    for target in (light, runtime):
        project = packages[target]["project"]
        project["version"] = version
        for index, value in enumerate(project["dependencies"]):
            if Requirement(value).name == "flowyml-runtime":
                # Light supplies no runtime code. Older selectors can use a newer Basic runtime.
                project["dependencies"][index] = f"flowyml-runtime>={version}"
    for path, doc in packages.items():
        path.write_text(tomlkit.dumps(doc))
    init = Path("runtime/flowyml/__init__.py")
    source, count = re.subn(
        r'^__version__ = "[^"]+"$',
        f'__version__ = "{version}"',
        init.read_text(),
        flags=re.M,
    )
    if count != 1:
        raise ValueError(f"Expected a single runtime version declaration in {init}")
    init.write_text(source)


if __name__ == "__main__":
    sync(*sys.argv[1:])
