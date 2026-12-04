from io import BytesIO
from pathlib import Path
from subprocess import CalledProcessError
from urllib.error import URLError

from click import unstyle
from click.testing import CliRunner

from flowyml import __version__
from flowyml.cli import vscode
from flowyml.cli.main import cli


def test_local_vsix_from_main_cli(tmp_path, monkeypatch):
    extension = tmp_path / "extension with spaces.vsix"
    extension.write_bytes(b"local")
    executable = tmp_path / "VS Code"
    executable.touch()

    def install(args, check):
        assert check is True
        assert args == [str(executable), "--install-extension", str(extension.resolve())]

    monkeypatch.setattr(vscode.subprocess, "run", install)
    result = CliRunner().invoke(cli, ["vscode", "install", "--code", str(executable), "--vsix", str(extension)])
    assert result.exit_code == 0, result.output
    assert "installed" in unstyle(result.output)


def test_matching_release_download_and_cleanup(monkeypatch):
    installed = []

    def fetch(url, timeout):
        assert url == f"https://github.com/UnicoLab/FlowyML/releases/download/v{__version__}/flowyml-studio.vsix"
        assert timeout > 0
        return BytesIO(b"release vsix")

    def install(args, check):
        assert check and args[:2] == ["code", "--install-extension"]
        file = Path(args[2])
        assert file.read_bytes() == b"release vsix"
        installed.append(file)

    monkeypatch.setattr(vscode, "code_command", lambda: "code")
    monkeypatch.setattr(vscode, "urlopen", fetch)
    monkeypatch.setattr(vscode.subprocess, "run", install)
    result = CliRunner().invoke(cli, ["vscode", "install"])
    assert result.exit_code == 0, result.output
    assert len(installed) == 1 and not installed[0].exists()


def test_download_failure_explains_local_install(monkeypatch):
    def offline(*args, **kwargs):
        raise URLError("unavailable")

    monkeypatch.setattr(vscode, "code_command", lambda: "code")
    monkeypatch.setattr(vscode, "urlopen", offline)
    result = CliRunner().invoke(cli, ["vscode", "install"])
    assert result.exit_code != 0
    assert "--vsix PATH" in unstyle(result.output)


def test_editor_install_failure_is_reported(tmp_path, monkeypatch):
    def fail(args, check):
        raise CalledProcessError(1, args)

    file = tmp_path / "test.vsix"
    file.touch()
    monkeypatch.setattr(vscode, "code_command", lambda: "code")
    monkeypatch.setattr(vscode.subprocess, "run", fail)
    result = CliRunner().invoke(cli, ["vscode", "install", "--vsix", str(file)])
    assert result.exit_code != 0
    assert "could not install" in unstyle(result.output)
