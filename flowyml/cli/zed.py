"""Install the matching FlowyML Studio release into a Zed profile."""

import os
import shutil
import sys
import tempfile
from pathlib import Path
from urllib.request import urlopen
from zipfile import BadZipFile, ZipFile

import click
import toml
from filelock import FileLock

EXTENSION_FILES = ("extension.toml", "extension.wasm", "snippets/python.json", "README.md", "LICENSE")


def default_data_dir():
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/Zed"
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / "Zed"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "zed"


@click.group("zed")
def zed_cli():
    """Manage FlowyML Studio for Zed."""


@zed_cli.command("install")
@click.option(
    "--archive",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Use a local flowyml-zed.zip.",
)
@click.option("--data-dir", type=click.Path(file_okay=False, path_type=Path), help="Choose the Zed profile directory.")
@click.option(
    "--project",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    help="Add tasks and a Python debug profile to this project.",
)
def install(archive, data_dir, project):
    """Install the prebuilt extension, matching language server and snippets."""
    from flowyml import __version__

    root = (data_dir or default_data_dir()) / "extensions"
    root.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=root) as temporary:
        temp = Path(temporary)
        try:
            if archive is None:
                url = f"https://github.com/UnicoLab/FlowyML/releases/download/v{__version__}/flowyml-zed.zip"
                archive = temp / "release.zip"
                with urlopen(url, timeout=30) as response, archive.open("wb") as target:  # noqa: S310
                    shutil.copyfileobj(response, target)
            with ZipFile(archive) as release:
                manifest = toml.loads(release.read("extension.toml").decode())
                if (manifest.get("id"), manifest.get("version")) != ("flowyml-studio", __version__):
                    raise click.ClickException(f"Expected FlowyML Studio {__version__} for Zed.")
                package = temp / "extension"
                for name in EXTENSION_FILES:
                    target = package / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(release.read(name))
                server = temp / "server.pyz"
                server.write_bytes(release.read("flowyml-studio.pyz"))
                templates = {
                    name: release.read("project/" + name) for name in ("tasks.json", "debug.json", "flowyml_debug.py")
                }
            with FileLock(str(root / ".flowyml-install.lock")):
                cache = root / "work/flowyml-studio"
                cache.mkdir(parents=True, exist_ok=True)
                server.replace(cache / f"flowyml-studio-{__version__}.pyz")
                dest = root / "installed/flowyml-studio"
                dest.parent.mkdir(parents=True, exist_ok=True)
                backup = temp / "previous"
                if dest.exists() or dest.is_symlink():
                    if dest.is_symlink():
                        raise click.ClickException(
                            "A linked development extension is installed. Remove it in Zed before installing a release.",
                        )
                    dest.rename(backup)
                try:
                    package.rename(dest)
                except OSError:
                    if backup.exists():
                        backup.rename(dest)
                    raise
            if project:
                folder = project / ".zed"
                folder.mkdir(exist_ok=True)
                for name, content in templates.items():
                    target = folder / name
                    try:
                        with target.open("xb") as sink:
                            sink.write(content)
                    except FileExistsError:
                        click.echo(
                            f"Kept {target}. The release archive contains the FlowyML entries under project/{name}.",
                        )
        except (OSError, KeyError, BadZipFile, ValueError) as exc:
            raise click.ClickException(f"Could not install FlowyML Studio for Zed: {exc}") from exc
    click.echo(f"Installed FlowyML Studio {__version__}. Restart Zed and open a Python pipeline in a trusted project.")
