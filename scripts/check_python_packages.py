# ruff: noqa: S101
# These assertions are release acceptance tests.
"""Verify the public install selectors, entry points and SDK payload before release."""

import configparser
import sys
from email.parser import BytesParser
from pathlib import Path
from zipfile import ZipFile

from packaging.requirements import Requirement


def metadata(folder):
    (wheel,) = Path(folder).glob("*.whl")
    with ZipFile(wheel) as archive:
        (path,) = (name for name in archive.namelist() if name.endswith(".dist-info/METADATA"))
        message = BytesParser().parsebytes(archive.read(path))
        entries = configparser.ConfigParser()
        entry_path = path.removesuffix("METADATA") + "entry_points.txt"
        if entry_path in archive.namelist():
            entries.read_string(archive.read(entry_path).decode())
        files = {name for name in archive.namelist() if ".dist-info/" not in name}
    reqs = [Requirement(spec) for spec in message.get_all("Requires-Dist", [])]
    assert not any(req.url for req in reqs), "Release metadata must resolve outside the source checkout"
    return (
        message,
        reqs,
        files,
        dict(entries["console_scripts"]) if "console_scripts" in entries else {},
    )


def dependencies(requirements, extra=""):
    return {r.name for r in requirements if r.marker is None or r.marker.evaluate({"extra": extra})}


def check(basic_folder, light_folder, runtime_folder):
    basic, basic_reqs, sdk_files, basic_scripts = metadata(basic_folder)
    light, light_reqs, light_files, light_scripts = metadata(light_folder)
    runtime, runtime_reqs, runtime_files, scripts = metadata(runtime_folder)
    assert (basic["Name"], light["Name"], runtime["Name"]) == (
        "flowyml",
        "flowyml-light",
        "flowyml-runtime",
    )
    assert basic["Version"] == light["Version"] == runtime["Version"]
    assert scripts == {"flowyml": "flowyml_light.cli:main", "flowy": "flowyml_light.cli:main"}
    assert not basic_scripts and not light_scripts
    assert not light_files and runtime_files.isdisjoint(sdk_files)
    assert all(
        f.startswith("flowyml_light/") or f in {"flowyml/__init__.py", "flowyml/light.py", "flowyml/__main__.py"}
        for f in runtime_files
    )
    assert all(f.startswith("flowyml/") for f in sdk_files)
    assert {
        "flowyml/_sdk/__init__.py",
        "flowyml/migrations/env.py",
        "flowyml/ui/frontend/dist/index.html",
    } <= sdk_files
    assert not any("/node_modules/" in f for f in sdk_files)
    assert not runtime_reqs
    assert dependencies(light_reqs) == {"flowyml-runtime"}
    assert dependencies(light_reqs, "tui") == {"flowyml-runtime", "textual"}
    default = dependencies(basic_reqs)
    assert {
        "flowyml-runtime",
        "fastapi",
        "uvicorn",
        "sqlalchemy",
        "rich-click",
        "textual",
    } <= default
    assert "flowyml-light" not in default and dependencies(basic_reqs, "basic") == default
    assert dependencies(basic_reqs, "light") == default | {"flowyml-light"}
    extras = set(basic.get_all("Provides-Extra", []))
    assert {
        "basic",
        "light",
        "all",
        "azure",
        "aws",
        "gcp",
        "pytorch",
        "tensorflow",
        "sklearn",
    } <= extras
    for extra in extras - {"light"}:
        assert "flowyml-light" not in dependencies(basic_reqs, extra), extra
    assert dependencies(basic_reqs, "all") == set().union(
        *(dependencies(basic_reqs, e) for e in extras - {"all", "light"}),
    )
    for name in ("flowyml-runtime", "flowyml-light"):
        (pin,) = (r for r in basic_reqs if r.name == name)
        assert str(pin.specifier) == f"=={basic['Version']}"
    (runtime_requirement,) = (r for r in light_reqs if r.name == "flowyml-runtime")
    assert str(runtime_requirement.specifier) == f">={light['Version']}"
    print(
        f"Verified FlowyML {basic['Version']}: Basic by default, opt-in Light, and one shared command.",
    )


if __name__ == "__main__":
    check(*sys.argv[1:])
