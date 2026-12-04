"""Build the portable Studio server and the native extension archive from release sources."""

import argparse
import tomllib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parent
VSCODE = ROOT.parent / "vscode"


def write_archive(path, sources):
    with ZipFile(path, "w") as archive:
        for name, file in sorted(sources.items()):
            info = ZipInfo(name)
            info.compress_type = ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(info, file if isinstance(file, bytes) else file.read_bytes())


def package(out, wasm=None):
    out.mkdir(parents=True, exist_ok=True)
    server = out / "flowyml-studio.pyz"
    sources = {p.name: p for p in (ROOT / "server").glob("*.py")}
    for name in ("source_preview.py", "outline.py", "cell_graph.py", "pipeline.py"):
        sources[name] = VSCODE / "python" / name
    for name in (
        "graph.css",
        "graph.html",
        "graph.js",
        "run.css",
        "run.html",
        "run.js",
        "display.js",
        "studio.css",
        "icons.html",
    ):
        sources["media/" + name] = VSCODE / "media" / name
    for name in ("browser.css", "browser.js", "history.js"):
        sources["media/" + name] = ROOT / "server" / name
    inspection = (VSCODE / "src/inspection.js").read_text()
    model = (VSCODE / "src/runModel.js").read_text()
    sources["media/run-model.js"] = (
        "const FlowyRunModel = (() => { const module = {exports:{}}; "
        "const require = () => { const module = {exports:{}};\n"
        + inspection
        + "\nreturn module.exports; };\n"
        + model
        + "\nreturn module.exports; })();"
    ).encode()
    write_archive(server, sources)
    if wasm:
        if wasm.read_bytes()[:8] != b"\0asm\r\0\x01\0":
            raise ValueError("Expected a WASI component for Zed")
        manifest = ROOT / "extension.toml"
        version = tomllib.loads(manifest.read_text())["version"]
        if (ROOT / "snippets/python.json").read_bytes() != (VSCODE / "snippets/python.json").read_bytes():
            raise ValueError("Zed and VS Code Python snippets differ")
        files = {
            "extension.toml": manifest,
            "extension.wasm": wasm,
            "snippets/python.json": ROOT / "snippets/python.json",
            "flowyml-studio.pyz": server,
            "README.md": ROOT / "README.md",
            "LICENSE": VSCODE / "LICENSE",
            "project/tasks.json": ROOT / "project/tasks.json",
            "project/debug.json": ROOT / "project/debug.json",
            "project/flowyml_debug.py": VSCODE / "python/pipeline.py",
        }
        write_archive(out / "flowyml-zed.zip", files)
        print(f"Packaged FlowyML Studio for Zed {version}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    parser.add_argument("--wasm", type=Path)
    options = parser.parse_args()
    package(options.out, options.wasm)
