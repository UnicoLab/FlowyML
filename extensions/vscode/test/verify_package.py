"""Verify the archive users install, including its SDK release identity."""

import json
import os
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

with ZipFile("dist/flowyml-studio.vsix") as archive:
    manifest = json.loads(archive.read("extension/package.json"))
    xml = ElementTree.fromstring(archive.read("extension.vsixmanifest"))
    identity = xml.find(".//{*}Identity")
    version = manifest["version"]
    if version != json.loads(Path("package.json").read_text())["version"] or identity.get("Version") != version:
        raise ValueError("The VSIX manifests disagree with the package version")
    for item in manifest["contributes"]["snippets"]:
        snippets = json.loads(archive.read("extension/" + item["path"].removeprefix("./")))
        if not snippets:
            raise ValueError("The packaged snippet collection is empty")
    for name in (
        "src/liveGraph.js",
        "src/inspection.js",
        "python/source_preview.py",
        "media/graph.js",
        "media/artifactGraph.js",
        "media/artifactProfile.js",
        "media/artifactProfile.css",
        "media/run.js",
    ):
        if archive.read("extension/" + name) != Path(name).read_bytes():
            raise ValueError(f"{name} differs in the packaged VSIX")

tag = os.environ.get("RELEASE_TAG")
if tag:
    from flowyml import __version__

    if tag != f"v{version}" or __version__ != version:
        raise ValueError(f"Release {tag}, SDK {__version__} and Studio {version} must match")
print(f"Verified FlowyML Studio {version}" + (f" for SDK tag {tag}" if tag else ""))
