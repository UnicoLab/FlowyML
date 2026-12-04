"""Install the FlowyML Studio extension into VS Code."""

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

import click


def code_command():
    found = shutil.which("code")
    if found:
        return found
    if sys.platform == "darwin":
        for base in (Path("/Applications"), Path.home() / "Applications"):
            path = base / "Visual Studio Code.app/Contents/Resources/app/bin/code"
            if path.is_file():
                return str(path)
    raise click.ClickException("VS Code's 'code' command was not found. Supply --code with its executable path.")


@click.group("vscode")
def vscode_cli():
    """Manage the FlowyML Studio extension for VS Code."""


@vscode_cli.command("install")
@click.option(
    "--vsix",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Install a local VSIX package.",
)
@click.option("--code", "executable", type=click.Path(exists=True, dir_okay=False), help="Path to the VS Code CLI.")
def install(vsix, executable):
    """Install a local VSIX or download the asset from this SDK version's GitHub release."""
    from flowyml import __version__

    code = executable or code_command()
    with tempfile.TemporaryDirectory() as temporary:
        if vsix is None:
            url = f"https://github.com/UnicoLab/FlowyML/releases/download/v{__version__}/flowyml-studio.vsix"
            vsix = Path(temporary) / "flowyml-studio.vsix"
            try:
                with urlopen(url, timeout=30) as response, vsix.open("wb") as target:  # noqa: S310 - fixed HTTPS release URL
                    shutil.copyfileobj(response, target)
            except (OSError, URLError) as exc:
                raise click.ClickException(
                    f"Could not download FlowyML Studio from release v{__version__}: {exc}. "
                    "Use --vsix PATH to install a local build.",
                ) from exc
        try:
            subprocess.run([code, "--install-extension", str(vsix.resolve())], check=True)
        except (OSError, subprocess.CalledProcessError) as exc:
            raise click.ClickException(f"VS Code could not install the extension: {exc}") from exc
    click.echo("FlowyML Studio installed.")
